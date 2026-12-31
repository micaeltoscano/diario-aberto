"""Testes automatizados (sem rede) do coletor SIGPub."""

from __future__ import annotations

from datetime import date
import inspect
import json
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest

from app.coleta.fontes.sigpub import (
    PORTAIS_SIGPUB,
    ClienteSigpub,
    ErroSigpub,
    IndiceMunicipios,
    _criar_parser,
    coletar_portal_sigpub,
    extrair_token_csrf,
    normalizar_texto_municipio,
    separar_paginas_por_municipio,
)
from app.coleta.municipios import Municipio, carregar_municipios_ibge
from app.coleta.pdf import PaginaExtraida, extrair_paginas
from app.db import obter_conexao
from app.migrar import aplicar_migracoes

DADOS_DIR = Path(__file__).parent / "dados"

MUNICIPIOS_PB_AMOSTRA = [
    Municipio("2503001", "Caaporã", "PB"),
    Municipio("2503100", "Cabaceiras", "PB"),
    Municipio("2507002", "Itaporanga", "PB"),
    Municipio("2512804", "Salgado de São Félix", "PB"),
    Municipio("2514008", "São José de Caiana", "PB"),
    Municipio("2515302", "Sapé", "PB"),
    Municipio("2516904", "Uiraúna", "PB"),
    Municipio("2704302", "Maceió", "AL"),
]


class _RelogioFalso:
    def __init__(self) -> None:
        self.agora = 0.0
        self.pausas: list[float] = []

    def relogio(self) -> float:
        return self.agora

    def dormir(self, segundos: float) -> None:
        self.pausas.append(segundos)
        self.agora += segundos


def _paginas_edicao_ficticia() -> list[PaginaExtraida]:
    return [
        # Página 1: apenas entidade supramunicipal (deve ser pulada mesmo tendo "convocação").
        PaginaExtraida(
            numero=1,
            texto=(
                "Paraíba, 30 de Dezembro de 2026 • Diário Oficial dos Municípios do Estado da Paraíba • ANO XVIII | Nº 4280\n"
                "ESTADO DA PARAÍBA\n"
                "FEDERAÇÃO DAS ASSOCIAÇÕES DE MUNICÍPIOS DA\n"
                "PARAÍBA - FAMUP\n"
                "EDITAL DE CONVOCAÇÃO PARA ASSEMBLEIA GERAL.\n"
                "www.diariomunicipal.com.br/famup 1"
            ),
        ),
        # Página 2: Caaporã começa sem tema; no meio, Cabaceiras começa COM tema.
        PaginaExtraida(
            numero=2,
            texto=(
                "ESTADO DA PARAÍBA\n"
                "MUNICÍPIO DE CAAPORÃ\n"
                "EXTRATO DE CONTRATO DE MATERIAL DE ESCRITÓRIO.\n"
                "ESTADO DA PARAÍBA\n"
                "MUNICÍPIO DE CABACEIRAS\n"
                "EDITAL DE ABERTURA DE CONCURSO PÚBLICO Nº 001/2026.\n"
                "CONVOCAÇÃO PARA PROVAS OBJETIVAS.\n"
                "www.diariomunicipal.com.br/famup 2"
            ),
        ),
        # Página 3: continuação de Cabaceiras (sem novo cabeçalho), sem tema.
        PaginaExtraida(
            numero=3,
            texto=(
                "Art. 2º Este decreto entra em vigor na data de sua publicação.\n"
                "CONSELHO MUNICIPAL DE EDUCAÇÃO - CME\n"
                "ESTADO DA PARAÍBA\n"
                "CONSELHO MUNICIPAL DE EDUCAÇÃO - CME\n"
                "EXTRATO DE ADITIVO DE TRANSPORTE ESCOLAR.\n"
            ),
        ),
        # Página 4: Uiraúna (sem acento no PDF) + nome quebrado em 2 linhas + Salgado sem "de".
        PaginaExtraida(
            numero=4,
            texto=(
                "ESTADO DA PARAÍBA\n"
                "PREFEITURA MUNICIPAL DE UIRAUNA\n"
                "HOMOLOGAÇÃO DO RESULTADO DO PROCESSO SELETIVO Nº 02/2026.\n"
                "ESTADO DA PARAÍBA\n"
                "PREFEITURA MUNICIPAL DE SÃO JOSÉ DE\n"
                "CAIANA\n"
                "DECRETO DE LUTO OFICIAL.\n"
                "ESTADO DA PARAÍBA\n"
                "PREFEITURA MUNICIPAL SALGADO DE SÃO FÉLIX\n"
                "NOMEAÇÃO DE APROVADOS EM CONCURSO PÚBLICO.\n"
            ),
        ),
        # Página 5: fundo municipal de Sapé (associado ao município Sapé) com estágio.
        PaginaExtraida(
            numero=5,
            texto=(
                "ESTADO DA PARAÍBA\n"
                "FUNDO MUNICIPAL DE SAÚDE DE SAPÉ\n"
                "SELEÇÃO SIMPLIFICADA PARA ESTÁGIO NA REDE DE SAÚDE.\n"
            ),
        ),
    ]


def test_normalizar_texto_municipio() -> None:
    assert normalizar_texto_municipio("Uiraúna", "PB") == "uirauna"
    assert normalizar_texto_municipio("Prefeitura Municipal de Caaporã/PB", "PB") == (
        "prefeitura municipal de caapora"
    )
    assert normalizar_texto_municipio("Salgado de São Félix - PB", "PB") == (
        "salgado de sao felix"
    )


def test_resolver_cabecalho_prefeituras_orgaos_e_nao_municipais() -> None:
    indice = IndiceMunicipios(MUNICIPIOS_PB_AMOSTRA, "PB")

    # Prefeitura sem "de"
    tipo, mun, _ = indice.resolver_cabecalho(
        ["PREFEITURA MUNICIPAL SALGADO DE SÃO FÉLIX"], 0
    )
    assert tipo == "municipio"
    assert mun is not None and mun.codigo_ibge == "2512804"

    # Nome quebrado em 2 linhas
    tipo, mun, _ = indice.resolver_cabecalho(
        ["PREFEITURA MUNICIPAL DE SÃO JOSÉ DE", "CAIANA"], 0
    )
    assert tipo == "municipio"
    assert mun is not None and mun.codigo_ibge == "2514008"

    # Sem acento
    tipo, mun, _ = indice.resolver_cabecalho(["PREFEITURA MUNICIPAL DE UIRAUNA"], 0)
    assert tipo == "municipio"
    assert mun is not None and mun.codigo_ibge == "2516904"

    # Câmara municipal e fundo municipal associados ao município
    tipo, mun, _ = indice.resolver_cabecalho(["CÂMARA MUNICIPAL DE CABACEIRAS"], 0)
    assert tipo == "municipio"
    assert mun is not None and mun.codigo_ibge == "2503100"

    tipo, mun, _ = indice.resolver_cabecalho(["FUNDO MUNICIPAL DE SAÚDE DE SAPÉ"], 0)
    assert tipo == "municipio"
    assert mun is not None and mun.codigo_ibge == "2515302"

    # Município de outra UF não pode casar no índice da PB
    tipo, mun, _ = indice.resolver_cabecalho(["PREFEITURA MUNICIPAL DE MACEIÓ"], 0)
    assert tipo == "ignorar"
    assert mun is None

    # Entidades supramunicipais são puladas
    for linha in (
        ["FEDERAÇÃO DAS ASSOCIAÇÕES DE MUNICÍPIOS DA", "PARAÍBA - FAMUP"],
        ["CONSORCIO PUBLICO INTERMUNICIPAL DE SEGURANCA - UNISEG"],
        ["ASSOCIAÇÃO DOS MUNICÍPIOS DO CARIRI"],
    ):
        tipo, mun, _ = indice.resolver_cabecalho(linha, 0)
        assert tipo == "nao_municipal"
        assert mun is None


def test_separar_paginas_preserva_pagina_real_e_evita_vazamento_entre_municipios() -> None:
    indice = IndiceMunicipios(MUNICIPIOS_PB_AMOSTRA, "PB")
    resultado = separar_paginas_por_municipio(
        _paginas_edicao_ficticia(),
        indice,
        "PARAÍBA",
        filtrar_tema=True,
    )

    assert resultado.total_paginas == 5
    # Página 1 foi pulada porque é FAMUP (entidade_nao_municipal)
    assert len(resultado.paginas_sem_municipio) == 1
    assert resultado.paginas_sem_municipio[0].numero == 1
    assert resultado.paginas_sem_municipio[0].motivo == "entidade_nao_municipal"
    assert resultado.entidades_puladas

    # Caaporã estava na página 2 (sem tema), então não entrou no filtro; Cabaceiras entrou com p. 2.
    assert "2503001" not in resultado.paginas_por_municipio
    assert [p.numero for p in resultado.paginas_por_municipio["2503100"]] == [2]
    assert "CAAPORÃ" not in resultado.paginas_por_municipio["2503100"][0].texto
    assert "CONCURSO PÚBLICO" in resultado.paginas_por_municipio["2503100"][0].texto

    # Uiraúna e Salgado compartilharam a página 4 (São José de Caiana sem tema foi filtrado).
    assert [p.numero for p in resultado.paginas_por_municipio["2516904"]] == [4]
    assert [p.numero for p in resultado.paginas_por_municipio["2512804"]] == [4]
    assert "2514008" not in resultado.paginas_por_municipio

    # Fundo Municipal de Saúde de Sapé foi associado a Sapé na página 5.
    assert [p.numero for p in resultado.paginas_por_municipio["2515302"]] == [5]


def test_pagina_antes_de_qualquer_cabecalho_fica_sem_municipio() -> None:
    indice = IndiceMunicipios(MUNICIPIOS_PB_AMOSTRA, "PB")
    paginas = [PaginaExtraida(numero=1, texto="Capa institucional sem cabeçalho estadual.")]
    resultado = separar_paginas_por_municipio(paginas, indice, "PARAÍBA", filtrar_tema=False)
    assert len(resultado.paginas_sem_municipio) == 1
    assert resultado.paginas_sem_municipio[0].motivo == "sem_cabecalho"


def test_extrair_token_csrf() -> None:
    html = (DADOS_DIR / "sigpub_home.html").read_text(encoding="utf-8")
    assert extrair_token_csrf(html) == "token-csrf-ficticio-123"
    with pytest.raises(ErroSigpub):
        extrair_token_csrf("<html><body>sem token</body></html>")


def _criar_transporte_mock(
    *,
    robots_texto: str | None = None,
    falhas_antes_pdf: int = 0,
    chamadas: list[tuple[str, str, dict[str, list[str]]]] | None = None,
) -> httpx.MockTransport:
    robots = (
        robots_texto
        if robots_texto is not None
        else (DADOS_DIR / "sigpub_robots.txt").read_text(encoding="utf-8")
    )
    home = (DADOS_DIR / "sigpub_home.html").read_text(encoding="utf-8")
    calendario = (DADOS_DIR / "sigpub_calendario.json").read_text(encoding="utf-8")
    tentativas_pdf = {"qtd": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        corpo_form = (
            parse_qs(request.content.decode("utf-8"))
            if request.method == "POST"
            else {}
        )
        if chamadas is not None:
            chamadas.append((request.method, str(request.url), corpo_form))

        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text=robots)
        if url.endswith("/famup/"):
            return httpx.Response(200, text=home)
        if url.endswith("/famup/materia/calendario"):
            dia = (corpo_form.get("calendar[day]") or [""])[0]
            if dia == "30":
                return httpx.Response(
                    200,
                    text=calendario,
                    headers={"content-type": "application/json"},
                )
            return httpx.Response(200, text=json.dumps({"error": "Data inválida."}))
        if url.endswith("/famup/materia/calendario/extra"):
            return httpx.Response(200, text=json.dumps({"error": "Data inválida."}))
        if "sigpub.publicacao" in url:
            if tentativas_pdf["qtd"] < falhas_antes_pdf:
                tentativas_pdf["qtd"] += 1
                return httpx.Response(503, text="indisponivel")
            return httpx.Response(200, content=b"%PDF-1.4-ficticio")
        return httpx.Response(404)

    return httpx.MockTransport(handler)


def test_cliente_sigpub_respeita_robots_e_limite_de_ritmo() -> None:
    chamadas: list[tuple[str, str, dict[str, list[str]]]] = []
    relogio = _RelogioFalso()
    cliente_http = httpx.Client(transport=_criar_transporte_mock(chamadas=chamadas))
    with ClienteSigpub(
        PORTAIS_SIGPUB["famup"],
        cliente_http=cliente_http,
        dormir=relogio.dormir,
        relogio=relogio.relogio,
        intervalo_minimo_segundos=1.0,
    ) as cliente:
        edicoes = cliente.buscar_edicoes(date(2026, 12, 30), date(2026, 12, 30))
        assert len(edicoes) == 1
        assert edicoes[0].numero_edicao == "4280"
        assert edicoes[0].extra is False
        assert edicoes[0].url_pdf.endswith("publicado_99001_2026-12-29_v1p1.pdf")
        pdf = cliente.baixar_pdf(edicoes[0].url_pdf)
        assert pdf == b"%PDF-1.4-ficticio"

    # Garante CSRF enviado no POST e pausas de 1.0 s entre requisições.
    posts = [c for c in chamadas if c[0] == "POST"]
    assert len(posts) == 2
    assert posts[0][2]["calendar[_token]"] == ["token-csrf-ficticio-123"]
    assert all(pausa >= 1.0 for pausa in relogio.pausas)
    assert len(relogio.pausas) == len(chamadas) - 1


def test_cliente_sigpub_bloqueia_quando_robots_nega() -> None:
    relogio = _RelogioFalso()
    cliente_http = httpx.Client(
        transport=_criar_transporte_mock(robots_texto="User-agent: *\nDisallow: /famup/\n")
    )
    with ClienteSigpub(
        PORTAIS_SIGPUB["famup"],
        cliente_http=cliente_http,
        dormir=relogio.dormir,
        relogio=relogio.relogio,
    ) as cliente:
        with pytest.raises(ErroSigpub, match="robots.txt"):
            cliente.buscar_edicoes(date(2026, 12, 30), date(2026, 12, 30))


def test_cliente_sigpub_retenta_em_503() -> None:
    relogio = _RelogioFalso()
    cliente_http = httpx.Client(transport=_criar_transporte_mock(falhas_antes_pdf=1))
    with ClienteSigpub(
        PORTAIS_SIGPUB["famup"],
        cliente_http=cliente_http,
        dormir=relogio.dormir,
        relogio=relogio.relogio,
        espera_base_segundos=0.5,
    ) as cliente:
        pdf = cliente.baixar_pdf(
            "https://www-storage.exemplo.test/?m=sigpub.publicacao&f=334&i=x.pdf"
        )
        assert pdf == b"%PDF-1.4-ficticio"


def test_coleta_sigpub_simular_gravar_e_idempotencia(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        carregar_municipios_ibge(conn, municipios=MUNICIPIOS_PB_AMOSTRA)
        conn.commit()

    def _novo_cliente() -> ClienteSigpub:
        relogio = _RelogioFalso()
        return ClienteSigpub(
            PORTAIS_SIGPUB["famup"],
            cliente_http=httpx.Client(transport=_criar_transporte_mock()),
            dormir=relogio.dormir,
            relogio=relogio.relogio,
            intervalo_minimo_segundos=0.0,
        )

    paginas_fake = _paginas_edicao_ficticia()

    # 1. Simulação: não grava nada no banco.
    with _novo_cliente() as cliente:
        rel_sim = coletar_portal_sigpub(
            "famup",
            date(2026, 12, 30),
            date(2026, 12, 30),
            simular=True,
            database_url=url_banco_teste,
            cliente=cliente,
            extrair_paginas_fn=lambda _bytes: paginas_fake,
        )
    assert rel_sim.simulado is True
    assert rel_sim.diarios_novos == 4
    assert rel_sim.paginas_gravadas == 4
    assert rel_sim.paginas_sem_municipio == 1
    assert rel_sim.paginas_entidade_pulada == 1
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        assert conn.execute("SELECT COUNT(*) FROM diarios").fetchone()[0] == 0

    # 2. Execução real no banco de teste: cria 1 linha em diarios por município com tema.
    with _novo_cliente() as cliente:
        rel_1 = coletar_portal_sigpub(
            "famup",
            date(2026, 12, 30),
            date(2026, 12, 30),
            database_url=url_banco_teste,
            cliente=cliente,
            extrair_paginas_fn=lambda _bytes: paginas_fake,
        )
    assert rel_1.edicoes_processadas == 1
    assert rel_1.diarios_novos == 4
    assert rel_1.diarios_repetidos == 0
    assert rel_1.paginas_gravadas == 4
    assert rel_1.trechos_gravados >= 4

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        linhas = conn.execute(
            """
            SELECT d.territorio_id, d.municipio, d.uf, d.fonte, d.hash, p.numero
            FROM diarios AS d
            JOIN paginas AS p ON p.diario_id = d.id
            ORDER BY d.territorio_id, p.numero
            """
        ).fetchall()
    assert len(linhas) == 4
    assert {linha[2] for linha in linhas} == {"PB"}
    assert {linha[3] for linha in linhas} == {"sigpub"}
    # Mesmo hash/edição compartilhado pelos 4 municípios.
    assert len({linha[4] for linha in linhas}) == 1
    # Números reais de página preservados.
    assert [(linha[0], linha[5]) for linha in linhas] == [
        ("2503100", 2),
        ("2512804", 4),
        ("2515302", 5),
        ("2516904", 4),
    ]

    # 3. Segunda execução: idempotente (não duplica nada).
    with _novo_cliente() as cliente:
        rel_2 = coletar_portal_sigpub(
            "famup",
            date(2026, 12, 30),
            date(2026, 12, 30),
            database_url=url_banco_teste,
            cliente=cliente,
            extrair_paginas_fn=lambda _bytes: paginas_fake,
        )
    assert rel_2.diarios_novos == 0
    assert rel_2.diarios_repetidos == 4
    assert rel_2.paginas_gravadas == 0
    assert rel_2.trechos_gravados == 0


def test_cli_parser_aceita_argumentos() -> None:
    args = _criar_parser().parse_args(
        ["--portal", "famup", "--desde", "2026-12-29", "--ate", "2026-12-30", "--simular"]
    )
    assert args.portal == "famup"
    assert args.desde == date(2026, 12, 29)
    assert args.ate == date(2026, 12, 30)
    assert args.simular is True


def test_sigpub_usa_extrator_comum_de_pdf() -> None:
    param = inspect.signature(coletar_portal_sigpub).parameters["extrair_paginas_fn"]
    assert param.default is extrair_paginas
