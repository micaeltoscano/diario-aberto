"""Testes sem rede do coletor de João Pessoa (DOE-JP)."""

from datetime import date
from pathlib import Path

import httpx
import pytest

from app.coleta.fontes.joao_pessoa import (
    NOME_FONTE,
    NOME_MUNICIPIO,
    TERRITORIO_ID,
    UF,
    URL_BASE_JP,
    ClienteJoaoPessoa,
    ErroJoaoPessoa,
    coletar_joao_pessoa,
    extrair_edicoes_html,
)
from app.coleta.pdf import PaginaExtraida
from app.db import obter_conexao
from app.migrar import aplicar_migracoes

DADOS_DIR = Path(__file__).parent / "dados"


def test_extrair_edicoes_html_extrai_datas_edicoes_suplementos_e_proxima() -> None:
    html_p1 = (DADOS_DIR / "jp_doe_pagina1.html").read_text(encoding="utf-8")
    edicoes, proxima = extrair_edicoes_html(html_p1)

    assert len(edicoes) == 3
    assert edicoes[0].data == date(2026, 12, 30)
    assert edicoes[0].edicao == "1164/2026"
    assert edicoes[0].extra is True
    assert edicoes[0].url_pdf.endswith("/2026_Diario_1164_SUPLEMENTO.pdf")

    assert edicoes[1].data == date(2026, 12, 30)
    assert edicoes[1].edicao == "1164/2026"
    assert edicoes[1].extra is False
    assert edicoes[1].url_pdf.endswith("/2026_Diario_1164_30-12.pdf")

    # URL relativa é convertida para absoluta; card sem data é ignorado.
    assert edicoes[2].data == date(2026, 12, 29)
    assert edicoes[2].edicao == "1163/2026"
    assert edicoes[2].url_pdf == (
        f"{URL_BASE_JP}/wp-content/uploads/2026/12/2026_Diario_1163_29-12.pdf"
    )

    # Fragmento '#' é removido do link de próxima página.
    assert proxima == f"{URL_BASE_JP}/doe-jp/page/2/"


def test_cliente_pagina_respeita_robots_ritmo_e_para_antes_da_data_inicio() -> None:
    html_p1 = (DADOS_DIR / "jp_doe_pagina1.html").read_text(encoding="utf-8")
    html_p2 = (DADOS_DIR / "jp_doe_pagina2.html").read_text(encoding="utf-8")
    robots = (DADOS_DIR / "jp_robots.txt").read_text(encoding="utf-8")

    requisicoes: list[str] = []
    esperas: list[float] = []
    agora = 0.0

    def relogio() -> float:
        return agora

    def dormir(segundos: float) -> None:
        nonlocal agora
        esperas.append(segundos)
        agora += segundos

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requisicoes.append(url)
        assert "diario-aberto" in request.headers.get("User-Agent", "")
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text=robots)
        if url == f"{URL_BASE_JP}/doe-jp/":
            return httpx.Response(200, text=html_p1)
        if url == f"{URL_BASE_JP}/doe-jp/page/2/":
            return httpx.Response(200, text=html_p2)
        if url.endswith(".pdf"):
            return httpx.Response(200, content=b"%PDF-1.4 ficticio")
        return httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    with ClienteJoaoPessoa(
        intervalo_minimo_segundos=1.0,
        cliente_http=http,
        dormir=dormir,
        relogio=relogio,
    ) as cliente:
        edicoes = cliente.listar_edicoes(date(2026, 12, 1), date(2026, 12, 31))
        assert [e.data for e in edicoes] == [
            date(2026, 12, 1),
            date(2026, 12, 29),
            date(2026, 12, 30),
            date(2026, 12, 30),
        ]
    assert requisicoes == [
        f"{URL_BASE_JP}/robots.txt",
        f"{URL_BASE_JP}/doe-jp/",
        f"{URL_BASE_JP}/doe-jp/page/2/",
    ]
    assert esperas == [1.0, 1.0]


def test_cliente_para_na_pagina_com_todas_as_datas_anteriores() -> None:
    html_p1 = (DADOS_DIR / "jp_doe_pagina1.html").read_text(encoding="utf-8")
    html_p2 = (DADOS_DIR / "jp_doe_pagina2.html").read_text(encoding="utf-8")
    robots = (DADOS_DIR / "jp_robots.txt").read_text(encoding="utf-8")
    requisicoes: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requisicoes.append(url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text=robots)
        if url == f"{URL_BASE_JP}/doe-jp/":
            return httpx.Response(200, text=html_p1)
        if url == f"{URL_BASE_JP}/doe-jp/page/2/":
            return httpx.Response(200, text=html_p2)
        raise AssertionError(f"Não deveria acessar {url}")

    http = httpx.Client(transport=httpx.MockTransport(handler))
    with ClienteJoaoPessoa(
        intervalo_minimo_segundos=0.0,
        cliente_http=http,
    ) as cliente:
        edicoes = cliente.listar_edicoes(date(2026, 12, 2), date(2026, 12, 31))

    assert len(edicoes) == 3
    assert requisicoes == [
        f"{URL_BASE_JP}/robots.txt",
        f"{URL_BASE_JP}/doe-jp/",
        f"{URL_BASE_JP}/doe-jp/page/2/",
    ]


def test_cliente_respeita_bloqueio_robots_txt() -> None:
    robots_bloqueado = "User-agent: *\nDisallow: /doe-jp/\n"

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("/robots.txt"):
            return httpx.Response(200, text=robots_bloqueado)
        raise AssertionError("Não deveria requisitar página bloqueada pelo robots.txt")

    http = httpx.Client(transport=httpx.MockTransport(handler))
    with ClienteJoaoPessoa(intervalo_minimo_segundos=0.0, cliente_http=http) as cliente:
        with pytest.raises(ErroJoaoPessoa, match="robots.txt"):
            cliente.listar_edicoes(date(2026, 12, 1), date(2026, 12, 31))


def test_coleta_grava_so_tema_mantem_pagina_real_e_pula_ja_gravados(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    html_p1 = (DADOS_DIR / "jp_doe_pagina1.html").read_text(encoding="utf-8")
    html_p2 = (DADOS_DIR / "jp_doe_pagina2.html").read_text(encoding="utf-8")
    robots = (DADOS_DIR / "jp_robots.txt").read_text(encoding="utf-8")
    pdfs_baixados: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text=robots)
        if url == f"{URL_BASE_JP}/doe-jp/":
            return httpx.Response(200, text=html_p1)
        if url == f"{URL_BASE_JP}/doe-jp/page/2/":
            return httpx.Response(200, text=html_p2)
        if url.endswith(".pdf"):
            pdfs_baixados.append(url)
            if "1163" in url:
                return httpx.Response(500)
            return httpx.Response(200, content=f"%PDF-1.4 {url}".encode("utf-8"))
        return httpx.Response(404)

    def extrair_falso(conteudo: bytes) -> list[PaginaExtraida]:
        if b"SUPLEMENTO" in conteudo:
            return [
                PaginaExtraida(numero=1, texto="Sumário administrativo sem relação."),
                PaginaExtraida(
                    numero=2,
                    texto="Edital de abertura de concurso público para técnicos.",
                ),
            ]
        return [
            PaginaExtraida(numero=1, texto="Portaria de rotina de compras."),
            PaginaExtraida(numero=2, texto="Extrato de contrato de limpeza."),
            PaginaExtraida(
                numero=3,
                texto="Convocação de candidatos do processo seletivo simplificado.",
            ),
        ]

    # Simulação não baixa PDF nem grava nada no banco.
    http_sim = httpx.Client(transport=httpx.MockTransport(handler))
    with ClienteJoaoPessoa(intervalo_minimo_segundos=0.0, cliente_http=http_sim) as cli:
        rel_sim = coletar_joao_pessoa(
            date(2026, 12, 30),
            date(2026, 12, 30),
            simular=True,
            database_url=url_banco_teste,
            cliente=cli,
            extrair_paginas_fn=extrair_falso,
        )
    assert rel_sim.edicoes_encontradas == 2
    assert rel_sim.diarios_novos == 0
    assert pdfs_baixados == []

    # Primeira coleta real (inclui uma edição 29/12 que retorna HTTP 500 e não para as demais).
    http_1 = httpx.Client(transport=httpx.MockTransport(handler))
    with ClienteJoaoPessoa(
        intervalo_minimo_segundos=0.0,
        espera_base_segundos=0.0,
        max_tentativas=1,
        cliente_http=http_1,
    ) as cli:
        rel_1 = coletar_joao_pessoa(
            date(2026, 12, 29),
            date(2026, 12, 30),
            database_url=url_banco_teste,
            cliente=cli,
            extrair_paginas_fn=extrair_falso,
        )

    assert rel_1.edicoes_encontradas == 3
    assert rel_1.edicoes_processadas == 2
    assert rel_1.edicoes_falhas == 1
    assert rel_1.diarios_novos == 2
    assert rel_1.paginas_gravadas == 2
    assert len(pdfs_baixados) == 3

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        mun = conn.execute(
            "SELECT codigo_ibge, nome, uf, fonte FROM municipios WHERE codigo_ibge = %s",
            (TERRITORIO_ID,),
        ).fetchone()
        assert mun == (TERRITORIO_ID, NOME_MUNICIPIO, UF, NOME_FONTE)

        diarios = conn.execute(
            """
            SELECT d.data, d.edicao, d.extra, d.fonte, d.uf, p.numero
            FROM diarios d
            JOIN paginas p ON p.diario_id = d.id
            WHERE d.territorio_id = %s
            ORDER BY d.extra, p.numero
            """,
            (TERRITORIO_ID,),
        ).fetchall()
        assert diarios == [
            (date(2026, 12, 30), "1164/2026", False, NOME_FONTE, UF, 3),
            (date(2026, 12, 30), "1164/2026", True, NOME_FONTE, UF, 2),
        ]

    # Segunda coleta do mesmo período: pula as 2 edições já gravadas ANTES de baixar PDF.
    pdfs_baixados.clear()
    http_2 = httpx.Client(transport=httpx.MockTransport(handler))
    with ClienteJoaoPessoa(
        intervalo_minimo_segundos=0.0,
        espera_base_segundos=0.0,
        max_tentativas=1,
        cliente_http=http_2,
    ) as cli:
        rel_2 = coletar_joao_pessoa(
            date(2026, 12, 30),
            date(2026, 12, 30),
            database_url=url_banco_teste,
            cliente=cli,
            extrair_paginas_fn=extrair_falso,
        )

    assert rel_2.edicoes_encontradas == 2
    assert rel_2.edicoes_puladas == 2
    assert rel_2.edicoes_processadas == 0
    assert pdfs_baixados == []
