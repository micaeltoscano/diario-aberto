"""Testes sem rede do coletor nacional pelo Querido Diário."""

from collections.abc import Iterator
from datetime import date
import json
from pathlib import Path

import httpx
import pytest

from app.coleta.fonte import (
    ClienteQueridoDiario,
    DiarioEncontrado,
    ErroFonte,
    USER_AGENT_PADRAO,
)
from app.coleta.fontes import querido_diario_nacional as modulo_nacional
from app.coleta.fontes.querido_diario_nacional import coletar_nacional
from app.coleta.pdf import ErroPDF, PaginaExtraida
from app.coleta.tema import consulta_querido_diario
from app.db import obter_conexao
from app.migrar import aplicar_migracoes

PASTA_DADOS = Path(__file__).parent / "dados"


class FonteNacionalFalsa:
    """Fonte em memória para testar o coletor nacional sem acessar a rede."""

    def __init__(
        self,
        diarios: list[DiarioEncontrado],
        *,
        erro_apos: int | None = None,
    ) -> None:
        self.diarios = diarios
        self.erro_apos = erro_apos
        self.chamadas: list[tuple[date, date, str | None, int]] = []

    def iterar_diarios_nacionais(
        self,
        data_inicio: date,
        data_fim: date,
        *,
        busca: str | None = None,
        tamanho_pagina: int = 100,
    ) -> Iterator[DiarioEncontrado]:
        self.chamadas.append((data_inicio, data_fim, busca, tamanho_pagina))
        for indice, diario in enumerate(self.diarios):
            if self.erro_apos is not None and indice == self.erro_apos:
                raise ErroFonte("Timeout simulado na página seguinte")
            yield diario


def _diario(
    territorio_id: str,
    municipio: str,
    uf: str,
    dia: str,
    url: str,
    *,
    edicao: str | None = "1",
    extra: bool = False,
) -> DiarioEncontrado:
    return DiarioEncontrado(
        territorio_id=territorio_id,
        municipio=municipio,
        uf=uf,
        data=date.fromisoformat(dia),
        edicao=edicao,
        extra=extra,
        url=url,
    )


def test_cliente_nacional_pagina_sem_territory_ids_e_extrai_uf() -> None:
    pagina_1 = json.loads((PASTA_DADOS / "qd_pagina_1.json").read_text(encoding="utf-8"))
    pagina_2 = json.loads((PASTA_DADOS / "qd_pagina_2.json").read_text(encoding="utf-8"))
    chamadas: list[httpx.URL] = []
    esperas: list[float] = []
    agora = 0.0

    def dormir(segundos: float) -> None:
        nonlocal agora
        esperas.append(segundos)
        agora += segundos

    def handler(request: httpx.Request) -> httpx.Response:
        chamadas.append(request.url)
        offset = int(request.url.params["offset"])
        return httpx.Response(200, json=pagina_1 if offset == 0 else pagina_2)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        cliente = ClienteQueridoDiario(
            max_requisicoes_por_minuto=30,
            cliente_http=http,
            dormir=dormir,
            relogio=lambda: agora,
        )
        resultados = list(
            cliente.iterar_diarios_nacionais(
                date(2026, 12, 23),
                date(2026, 12, 30),
                busca=consulta_querido_diario(),
                tamanho_pagina=2,
            )
        )
    finally:
        http.close()

    assert len(resultados) == 3
    assert [d.uf for d in resultados] == ["SP", "RJ", "PR"]
    assert [d.territorio_id for d in resultados] == ["3550308", "3304557", "4106902"]
    assert [d.extra for d in resultados] == [False, True, False]
    assert len(chamadas) == 2
    assert "territory_ids" not in chamadas[0].params
    assert chamadas[0].params["querystring"] == consulta_querido_diario()
    assert chamadas[0].params["excerpt_size"] == "50"
    assert chamadas[0].params["offset"] == "0"
    assert chamadas[1].params["offset"] == "2"
    assert esperas == [pytest.approx(2.0)]


def test_cliente_retenta_500_e_timeout_na_busca_nacional() -> None:
    pagina_2 = json.loads((PASTA_DADOS / "qd_pagina_2.json").read_text(encoding="utf-8"))
    payload_unico = {**pagina_2, "total_gazettes": 1}
    tentativas = 0
    esperas: list[float] = []
    agora = 0.0

    def dormir(segundos: float) -> None:
        nonlocal agora
        esperas.append(segundos)
        agora += segundos

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal tentativas
        tentativas += 1
        if tentativas == 1:
            raise httpx.ReadTimeout("timeout simulado", request=request)
        if tentativas == 2:
            return httpx.Response(500, text="erro interno")
        return httpx.Response(200, json=payload_unico)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        cliente = ClienteQueridoDiario(
            max_requisicoes_por_minuto=60,
            max_tentativas=3,
            espera_base_segundos=1.0,
            cliente_http=http,
            dormir=dormir,
            relogio=lambda: agora,
        )
        resultados = cliente.buscar_diarios_nacionais(
            date(2026, 12, 23),
            date(2026, 12, 30),
            busca="concurso público",
        )
    finally:
        http.close()

    assert len(resultados) == 1
    assert resultados[0].uf == "PR"
    assert tentativas == 3
    assert esperas == [1.0, 2.0]


def test_cliente_define_user_agent_padrao_quando_cria_http() -> None:
    with ClienteQueridoDiario() as cliente:
        assert cliente._cliente.headers.get("user-agent") == USER_AGENT_PADRAO


def test_coleta_nacional_grava_filtra_tema_registra_municipio_e_pula_antes_de_baixar(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    d_sp = _diario("3550308", "São Paulo", "SP", "2026-12-29", "https://exemplo.org/sp.pdf")
    d_pr = _diario("4106902", "Curitiba", "PR", "2026-12-28", "https://exemplo.org/pr.pdf")
    d_sp_mesmo_hash = _diario(
        "3550308",
        "São Paulo",
        "SP",
        "2026-12-29",
        "https://exemplo.org/sp-espelho.pdf",
    )

    fonte = FonteNacionalFalsa([d_sp, d_pr, d_sp_mesmo_hash])
    downloads: list[str] = []

    pdfs = {
        d_sp.url: b"pdf-sp",
        d_sp_mesmo_hash.url: b"pdf-sp",  # mesmo hash de d_sp
        d_pr.url: b"pdf-pr",
    }
    paginas_por_pdf = {
        b"pdf-sp": [
            PaginaExtraida(numero=1, texto="Aviso de manutenção de iluminação pública."),
            PaginaExtraida(
                numero=2,
                texto="EDITAL DE ABERTURA DE CONCURSO PÚBLICO Nº 01/2026. Vagas administrativas.",
            ),
            PaginaExtraida(numero=3, texto="Extrato de contrato de limpeza urbana."),
        ],
        b"pdf-pr": [
            PaginaExtraida(numero=1, texto="Homologação do processo seletivo simplificado."),
        ],
    }

    def baixar(url: str) -> bytes:
        downloads.append(url)
        return pdfs[url]

    rel1 = coletar_nacional(
        date(2026, 12, 23),
        date(2026, 12, 30),
        database_url=url_banco_teste,
        fonte=fonte,
        baixar_pdf_fn=baixar,
        extrair_paginas_fn=paginas_por_pdf.__getitem__,
    )

    assert fonte.chamadas[0][2] == consulta_querido_diario()
    assert rel1.vistos == 3
    assert rel1.novos == 2
    assert rel1.pulados == 1
    assert rel1.sem_texto == 0
    assert rel1.falhas == 0
    assert rel1.paginas_gravadas == 2
    assert rel1.trechos_gravados >= 2
    assert rel1.por_uf["SP"].vistos == 2
    assert rel1.por_uf["SP"].novos == 1
    assert rel1.por_uf["SP"].pulados == 1
    assert rel1.por_uf["PR"].novos == 1

    # Na segunda execução, deve pular d_sp e d_pr ANTES de baixar o PDF.
    downloads.clear()
    rel2 = coletar_nacional(
        date(2026, 12, 23),
        date(2026, 12, 30),
        database_url=url_banco_teste,
        fonte=FonteNacionalFalsa([d_sp, d_pr]),
        baixar_pdf_fn=baixar,
        extrair_paginas_fn=paginas_por_pdf.__getitem__,
    )
    assert downloads == []
    assert rel2.vistos == 2
    assert rel2.novos == 0
    assert rel2.pulados == 2
    assert rel2.falhas == 0

    with obter_conexao(url_banco_teste) as conexao:
        diarios = conexao.execute(
            "SELECT territorio_id, uf, fonte FROM diarios ORDER BY uf"
        ).fetchall()
        municipios = conexao.execute(
            "SELECT codigo_ibge, nome, uf, fonte FROM municipios ORDER BY uf"
        ).fetchall()
        paginas_sp = [
            linha[0]
            for linha in conexao.execute(
                """
                SELECT p.numero
                FROM paginas p
                JOIN diarios d ON d.id = p.diario_id
                WHERE d.territorio_id = '3550308'
                ORDER BY p.numero
                """
            ).fetchall()
        ]
        com_embedding = conexao.execute(
            "SELECT COUNT(*) FROM trechos WHERE embedding_256 IS NOT NULL"
        ).fetchone()[0]

    assert diarios == [
        ("4106902", "PR", "querido_diario"),
        ("3550308", "SP", "querido_diario"),
    ]
    assert municipios == [
        ("4106902", "Curitiba", "PR", "querido_diario"),
        ("3550308", "São Paulo", "SP", "querido_diario"),
    ]
    # Somente a página 2 de SP fala do tema; o número real foi preservado.
    assert paginas_sp == [2]
    assert com_embedding == 0


def test_coleta_nacional_registra_sem_texto_e_tolera_falhas(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    d_ok = _diario("3550308", "São Paulo", "SP", "2026-12-29", "https://exemplo.org/ok.pdf")
    d_erro = _diario("3304557", "Rio de Janeiro", "RJ", "2026-12-28", "https://exemplo.org/erro.pdf")
    d_vazio = _diario("2611606", "Recife", "PE", "2026-12-27", "https://exemplo.org/vazio.pdf")

    fonte = FonteNacionalFalsa([d_ok, d_erro, d_vazio])

    def baixar(url: str) -> bytes:
        if url == d_erro.url:
            raise ErroPDF("timeout ao baixar")
        return url.encode("utf-8")

    def extrair(conteudo: bytes) -> list[PaginaExtraida]:
        if conteudo == d_vazio.url.encode("utf-8"):
            return [PaginaExtraida(numero=1, texto=""), PaginaExtraida(numero=2, texto="   ")]
        return [PaginaExtraida(numero=1, texto="Convocação de concurso público.")]

    rel = coletar_nacional(
        date(2026, 12, 23),
        date(2026, 12, 30),
        database_url=url_banco_teste,
        fonte=fonte,
        baixar_pdf_fn=baixar,
        extrair_paginas_fn=extrair,
    )

    assert rel.vistos == 3
    assert rel.novos == 1
    assert rel.sem_texto == 1
    assert rel.falhas == 1
    assert rel.por_uf["SP"].novos == 1
    assert rel.por_uf["RJ"].falhas == 1
    assert rel.por_uf["PE"].sem_texto == 1
    texto_relatorio = rel.formatar()
    assert "SP:" in texto_relatorio
    assert "RJ:" in texto_relatorio
    assert "PE:" in texto_relatorio

    with obter_conexao(url_banco_teste) as conexao:
        situacoes = dict(
            conexao.execute("SELECT uf, situacao FROM diarios").fetchall()
        )
    assert situacoes == {"SP": "processado", "PE": "sem_texto"}


def test_coleta_nacional_erro_api_meio_paginacao_mantem_ja_gravados(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    d1 = _diario("3550308", "São Paulo", "SP", "2026-12-29", "https://exemplo.org/d1.pdf")
    d2 = _diario("4106902", "Curitiba", "PR", "2026-12-28", "https://exemplo.org/d2.pdf")
    fonte = FonteNacionalFalsa([d1, d2], erro_apos=1)

    rel = coletar_nacional(
        date(2026, 12, 23),
        date(2026, 12, 30),
        database_url=url_banco_teste,
        fonte=fonte,
        baixar_pdf_fn=lambda _url: b"pdf-d1",
        extrair_paginas_fn=lambda _b: [PaginaExtraida(numero=1, texto="Edital de abertura.")],
    )

    assert rel.vistos == 1
    assert rel.novos == 1
    assert rel.falhas == 1
    assert "interrompida" in rel.erros[0]


def test_coleta_nacional_filtra_uf_respeita_limite_e_simular() -> None:
    diarios = [
        _diario("3304557", "Rio de Janeiro", "RJ", "2026-12-29", "https://exemplo.org/rj1.pdf"),
        _diario("3550308", "São Paulo", "SP", "2026-12-29", "https://exemplo.org/sp1.pdf"),
        _diario("3509502", "Campinas", "SP", "2026-12-28", "https://exemplo.org/sp2.pdf"),
        _diario("3548708", "São Bernardo do Campo", "SP", "2026-12-27", "https://exemplo.org/sp3.pdf"),
    ]
    fonte = FonteNacionalFalsa(diarios)

    rel = coletar_nacional(
        date(2026, 12, 23),
        date(2026, 12, 30),
        uf="sp",
        limite_diarios=2,
        simular=True,
        fonte=fonte,
    )

    assert rel.simulado is True
    assert rel.vistos == 2
    assert rel.novos == 0
    assert rel.por_uf["SP"].vistos == 2
    assert "RJ" not in rel.por_uf
    assert "SIMULAÇÃO" in rel.formatar()


def test_coleta_nacional_fallback_uf_pelo_ibge() -> None:
    diario_sem_uf = _diario("2507507", "João Pessoa", "", "2026-12-29", "https://exemplo.org/jp.pdf")
    assert modulo_nacional._resolver_uf(diario_sem_uf) == "PB"


def test_cli_repassa_argumentos(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    capturado: dict[str, object] = {}

    def falso_coletar(data_inicio: date, data_fim: date, **kwargs: object) -> modulo_nacional.RelatorioColetaNacional:
        capturado["desde"] = data_inicio
        capturado["ate"] = data_fim
        capturado.update(kwargs)
        return modulo_nacional.RelatorioColetaNacional(vistos=1, simulado=True)

    monkeypatch.setattr(modulo_nacional, "coletar_nacional", falso_coletar)

    codigo = modulo_nacional.main(
        ["--desde", "2026-12-23", "--ate", "2026-12-30", "--uf", "SP", "--limite-diarios", "5", "--simular"]
    )
    saida = capsys.readouterr().out

    assert codigo == 0
    assert capturado == {
        "desde": date(2026, 12, 23),
        "ate": date(2026, 12, 30),
        "uf": "SP",
        "limite_diarios": 5,
        "simular": True,
    }
    assert "vistos: 1" in saida
