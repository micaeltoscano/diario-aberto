"""Testes sem rede do coletor DOM/SC (CIGA)."""

from datetime import date
import io
from pathlib import Path
import zipfile

import httpx
import pytest

from app.coleta.fontes.dom_sc import (
    ClienteCigaDados,
    ErroDomSC,
    coletar_dom_sc,
    extrair_links_zip_html,
    extrair_paginas_ato,
    html_para_texto,
    ler_pacote_zip,
    localizar_pagina_no_pdf,
    normalizar_nome_municipio,
)
from app.coleta.municipios import registrar_municipio
from app.coleta.pdf import PaginaExtraida
from app.db import obter_conexao
from app.migrar import aplicar_migracoes

DADOS_DIR = Path(__file__).parent / "dados"


def _zip_em_memoria(nome_json: str, conteudo_bytes: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(nome_json, conteudo_bytes)
    return buffer.getvalue()


def _preparar_municipios_sc(url_banco: str) -> None:
    aplicar_migracoes(url_banco)
    with obter_conexao(url_banco, registrar_vetor=False) as conn:
        registrar_municipio(conn, "4205407", "Florianópolis", "SC", "dom_sc")
        registrar_municipio(conn, "4209102", "Joinville", "SC", "dom_sc")
        registrar_municipio(conn, "4209458", "Lebon Régis", "SC", "dom_sc")
        registrar_municipio(conn, "4204202", "Chapecó", "SC", "dom_sc")
        conn.commit()


def test_extrair_links_zip_html_filtra_periodo_e_deduplica() -> None:
    html_pagina = (DADOS_DIR / "dom_sc_dataset.html").read_text(encoding="utf-8")
    pacotes = extrair_links_zip_html(
        html_pagina,
        data_inicio=date(2026, 12, 29),
        data_fim=date(2026, 12, 29),
    )
    assert [p.janela for p in pacotes] == ["0000_1159", "1200_1559"]
    assert all(p.data == date(2026, 12, 29) for p in pacotes)
    assert all(p.url.startswith("https://dados.ciga.sc.gov.br/") for p in pacotes)


def test_cliente_recusa_api_e_respeita_intervalo_10s() -> None:
    esperas: list[float] = []
    agora = 0.0
    requisicoes: list[str] = []

    def relogio() -> float:
        return agora

    def dormir(segundos: float) -> None:
        nonlocal agora
        esperas.append(segundos)
        agora += segundos

    html_amostra = (DADOS_DIR / "dom_sc_dataset.html").read_text(encoding="utf-8")
    zip_bytes = _zip_em_memoria(
        "publicacoes.json",
        (DADOS_DIR / "dom_sc_publicacoes.json").read_bytes(),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        requisicoes.append(str(request.url))
        assert "User-Agent" in request.headers
        if str(request.url).endswith(".zip"):
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(200, text=html_amostra)

    cliente_http = httpx.Client(transport=httpx.MockTransport(handler))
    with ClienteCigaDados(
        intervalo_minimo_segundos=10.0,
        cliente_http=cliente_http,
        dormir=dormir,
        relogio=relogio,
    ) as cliente:
        with pytest.raises(ErroDomSC, match="/api/"):
            cliente.baixar_zip("https://dados.ciga.sc.gov.br/api/3/action/package_list")

        pacotes = cliente.listar_zips(date(2026, 12, 29), date(2026, 12, 29))
        assert len(pacotes) == 2
        cliente.baixar_zip(pacotes[0].url)
        cliente.baixar_zip(pacotes[1].url)

    assert len(requisicoes) == 3
    assert esperas == [10.0, 10.0]


def test_html_e_paginas_ato_preservam_numero_real_e_ignoram_docx_vazio() -> None:
    assert html_para_texto("<html><head><title>X</title></head><body><p>Ol&aacute;\x00 mundo</p></body></html>") == "Olá mundo"

    # Caso PDF Tika válido com 3 páginas reais.
    xhtml_ok = (
        "<html><head><title>&#0;</title></head><body>"
        '<div class="page"><p>Pagina um com texto suficiente.</p></div>'
        '<div class="page"><p>CONVOCAÇÃO do Concurso Público 01/2026.</p></div>'
        '<div class="page"><p>Assinatura digital valida.</p></div>'
        "</body></html>"
    )
    paginas, confiavel = extrair_paginas_ato(xhtml_ok)
    assert confiavel is True
    assert [p.numero for p in paginas] == [1, 2, 3]
    assert "CONVOCAÇÃO" in paginas[1].texto

    # Caso DOCX Tika com <body> aninhado e <div class="page"> vazio no final.
    xhtml_docx = (
        "<html><body><body><p>Processo Seletivo 05/2026.</p></body>"
        '<div class="page"><p/></div></body></html>'
    )
    paginas_docx, confiavel_docx = extrair_paginas_ato(xhtml_docx)
    assert confiavel_docx is False
    assert len(paginas_docx) == 1
    assert paginas_docx[0].numero == 1
    assert "Processo Seletivo" in paginas_docx[0].texto


def test_ler_pacote_zip_e_normalizacao_municipio() -> None:
    zip_bytes = _zip_em_memoria(
        "publicacoes_de_2026_12_29_1200_1559.json",
        (DADOS_DIR / "dom_sc_publicacoes.json").read_bytes(),
    )
    pacote = ler_pacote_zip(zip_bytes, date(2026, 12, 29))
    assert len(pacote.autopublicacoes) == 4
    assert pacote.edicao_ordinaria_url == (
        "https://edicao.dom.sc.gov.br/2026/12/1798558029_edicao_5329_assinada.pdf"
    )
    assert pacote.edicao_ordinaria_pagina == 399
    assert pacote.edicao_ordinaria_edicao == "5329"
    assert len(pacote.edicao_ordinaria_atos) == 4

    assert normalizar_nome_municipio("Lebon Regis") == normalizar_nome_municipio("Lebon Régis")
    assert normalizar_nome_municipio("São João d'Oeste - SC") == "sao joao d oeste"


def test_localizar_pagina_no_pdf_encontra_ato() -> None:
    paginas_pdf = [
        PaginaExtraida(numero=1, texto="Capa do diario"),
        PaginaExtraida(numero=399, texto="Inicio dos atos da edicao"),
        PaginaExtraida(numero=402, texto="HOMOLOGACAO DO CONCURSO PUBLICO N 03 2026 Chapeco"),
    ]
    encontrada = localizar_pagina_no_pdf(
        paginas_pdf,
        titulo="HOMOLOGAÇÃO DO CONCURSO PÚBLICO Nº 03/2026",
        texto="Texto qualquer",
        pagina_inicial=399,
    )
    assert encontrada == 402


def test_coletar_dom_sc_grava_apenas_tema_preserva_pagina_e_eh_idempotente(
    url_banco_teste: str,
) -> None:
    _preparar_municipios_sc(url_banco_teste)

    html_amostra = (DADOS_DIR / "dom_sc_dataset.html").read_text(encoding="utf-8")
    zip_bytes = _zip_em_memoria(
        "publicacoes_de_2026_12_29_1200_1559.json",
        (DADOS_DIR / "dom_sc_publicacoes.json").read_bytes(),
    )
    # Apenas 1 ZIP no HTML filtrado para 29/12 manhã se alterarmos o link, então usamos MockTransport.
    html_um_zip = (
        '<html><body><a href="https://dados.ciga.sc.gov.br/dataset/x/download/'
        'cigadados_publicacoes_2026_12_29_1200_1559.zip">zip</a></body></html>'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith(".zip"):
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(200, text=html_um_zip)

    downloads_pdf: list[str] = []

    def baixar_pdf_falso(url: str) -> bytes:
        downloads_pdf.append(url)
        return b"%PDF-falso"

    # 1) Simulação: não grava nada e não baixa PDFs.
    with ClienteCigaDados(
        intervalo_minimo_segundos=0.0,
        cliente_http=httpx.Client(transport=httpx.MockTransport(handler)),
    ) as cliente:
        rel_sim = coletar_dom_sc(
            date(2026, 12, 29),
            date(2026, 12, 29),
            simular=True,
            database_url=url_banco_teste,
            cliente=cliente,
            baixar_pdf_fn=baixar_pdf_falso,
        )
    assert rel_sim.simulado is True
    assert rel_sim.diarios_novos == 3  # Florianópolis, Lebon Régis (auto) + Chapecó (EO)
    assert rel_sim.sem_municipio == 1  # consórcio
    assert rel_sim.municipio_nao_encontrado == 1  # Município Fictício
    assert downloads_pdf == []

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM diarios").fetchone()[0] == 0

    # 2) Coleta real no banco de teste: grava só tema, mantém #page=N real e IBGE.
    with ClienteCigaDados(
        intervalo_minimo_segundos=0.0,
        cliente_http=httpx.Client(transport=httpx.MockTransport(handler)),
    ) as cliente:
        rel1 = coletar_dom_sc(
            date(2026, 12, 29),
            date(2026, 12, 29),
            database_url=url_banco_teste,
            cliente=cliente,
            baixar_pdf_fn=baixar_pdf_falso,
        )
    assert rel1.diarios_novos == 3
    assert rel1.diarios_repetidos == 0
    assert rel1.paginas_gravadas == 3
    assert downloads_pdf == []  # JSON já trouxe o texto!

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        diarios = conn.execute(
            "SELECT territorio_id, municipio, uf, fonte, edicao, url FROM diarios ORDER BY territorio_id"
        ).fetchall()
        assert len(diarios) == 3
        assert {d[3] for d in diarios} == {"dom_sc"}
        assert {d[2] for d in diarios} == {"SC"}
        assert {d[0] for d in diarios} == {"4204202", "4205407", "4209458"}

        # Florianópolis (autopublicacao 3 páginas): só a página 2 é do tema!
        pag_floripa = conn.execute(
            """
            SELECT p.numero, string_agg(t.texto, E'\\n' ORDER BY t.ordem)
            FROM paginas p
            JOIN diarios d ON d.id = p.diario_id
            JOIN trechos t ON t.pagina_id = p.id
            WHERE d.territorio_id = '4205407'
            GROUP BY p.numero
            """
        ).fetchall()
        assert [p[0] for p in pag_floripa] == [2]
        assert "CONVOCAÇÃO" in pag_floripa[0][1]

        # Chapecó (edicao_ordinaria): 2 atos do tema agrupados na página 399, portaria descartada.
        pag_chapeco = conn.execute(
            """
            SELECT p.numero, string_agg(t.texto, E'\\n' ORDER BY t.ordem)
            FROM paginas p
            JOIN diarios d ON d.id = p.diario_id
            JOIN trechos t ON t.pagina_id = p.id
            WHERE d.territorio_id = '4204202'
            GROUP BY p.numero
            """
        ).fetchall()
        assert [p[0] for p in pag_chapeco] == [399]
        assert "CONCURSO PÚBLICO Nº 03/2026" in pag_chapeco[0][1]
        assert "PROCESSO SELETIVO Nº 04/2026" in pag_chapeco[0][1]
        assert "férias" not in pag_chapeco[0][1].lower()

    # 3) Execução repetida: 100% idempotente.
    with ClienteCigaDados(
        intervalo_minimo_segundos=0.0,
        cliente_http=httpx.Client(transport=httpx.MockTransport(handler)),
    ) as cliente:
        rel2 = coletar_dom_sc(
            date(2026, 12, 29),
            date(2026, 12, 29),
            database_url=url_banco_teste,
            cliente=cliente,
        )
    assert rel2.diarios_novos == 0
    assert rel2.diarios_repetidos == 3
    assert rel2.paginas_gravadas == 0


def test_fallback_pdf_quando_sem_pagina_confiavel(url_banco_teste: str) -> None:
    _preparar_municipios_sc(url_banco_teste)

    zip_bytes = _zip_em_memoria(
        "publicacoes_de_2026_12_29_1200_1559.json",
        (DADOS_DIR / "dom_sc_publicacoes.json").read_bytes(),
    )
    html_um_zip = (
        '<html><body><a href="https://dados.ciga.sc.gov.br/dataset/x/download/'
        'cigadados_publicacoes_2026_12_29_1200_1559.zip">zip</a></body></html>'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith(".zip"):
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(200, text=html_um_zip)

    baixados: list[str] = []

    def baixar_pdf_falso(url: str) -> bytes:
        baixados.append(url)
        return b"%PDF-falso"

    def extrair_falso(_conteudo: bytes) -> list[PaginaExtraida]:
        return [
            PaginaExtraida(numero=1, texto="Capa"),
            PaginaExtraida(numero=405, texto="HOMOLOGAÇÃO DO CONCURSO PÚBLICO Nº 03/2026"),
            PaginaExtraida(numero=409, texto="CONVOCAÇÃO DO PROCESSO SELETIVO Nº 04/2026"),
        ]

    with ClienteCigaDados(
        intervalo_minimo_segundos=0.0,
        cliente_http=httpx.Client(transport=httpx.MockTransport(handler)),
    ) as cliente:
        rel = coletar_dom_sc(
            date(2026, 12, 29),
            date(2026, 12, 29),
            database_url=url_banco_teste,
            cliente=cliente,
            baixar_pdf_fn=baixar_pdf_falso,
            extrair_paginas_fn=extrair_falso,
            baixar_pdf_sem_pagina=True,
        )

    assert rel.diarios_novos == 3
    # Baixou apenas o DOCX sem página confiável (Lebon Régis) e o PDF da edição ordinária (Chapecó).
    assert any("exemplo_docx_extrato.pdf" in u for u in baixados)
    assert any("edicao_5329_assinada.pdf" in u for u in baixados)
    assert not any("exemplo_convocacao_extrato.pdf" in u for u in baixados)

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        paginas_chapeco = conn.execute(
            """
            SELECT p.numero
            FROM paginas p JOIN diarios d ON d.id = p.diario_id
            WHERE d.territorio_id = '4204202'
            ORDER BY p.numero
            """
        ).fetchall()
        assert [p[0] for p in paginas_chapeco] == [405, 409]
