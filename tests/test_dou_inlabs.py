"""Testes sem rede do coletor do DOU pelo INLABS."""

from datetime import date
import io
from pathlib import Path
import zipfile

import httpx
import pytest

from app.coleta.fontes.dou_inlabs import (
    COOKIE_SESSAO,
    HEADER_ORIGEM_INLABS,
    NOME_FONTE,
    NOME_MUNICIPIO,
    TERRITORIO_ID,
    UF,
    URL_DOWNLOAD_INLABS,
    URL_LOGIN_INLABS,
    ClienteInlabs,
    ErroBloqueioWAF,
    ErroCredenciaisInlabs,
    coletar_dou_inlabs,
    html_para_texto,
    ler_pacote_zip_dou,
    normalizar_url_pagina,
    parsear_xml_materia,
)
from app.config import Configuracoes
from app.db import obter_conexao
from app.migrar import aplicar_migracoes

DADOS_DIR = Path(__file__).parent / "dados"


def _montar_zip(entradas: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for nome, conteudo in entradas.items():
            zf.writestr(nome, conteudo)
    return buffer.getvalue()


def test_config_carrega_inlabs_como_secret_str(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INLABS_EMAIL", "usuario@exemplo.invalid")
    monkeypatch.setenv("INLABS_SENHA", "segredo-ficticio")

    config = Configuracoes(_env_file=None)
    assert config.inlabs_email is not None
    assert config.inlabs_senha is not None
    assert config.inlabs_email.get_secret_value() == "usuario@exemplo.invalid"
    assert config.inlabs_senha.get_secret_value() == "segredo-ficticio"
    assert "segredo-ficticio" not in repr(config)
    assert "usuario@exemplo.invalid" not in repr(config)

    monkeypatch.setenv("INLABS_EMAIL", "   ")
    monkeypatch.setenv("INLABS_SENHA", "")
    config_vazio = Configuracoes(_env_file=None)
    assert config_vazio.inlabs_email is None
    assert config_vazio.inlabs_senha is None


def test_html_para_texto_limpa_tags_entidades_e_nulos() -> None:
    bruto = (
        "<p>EDITAL N&ordm; 10\x00</p>"
        "<script>alert('x')</script>"
        "<table><tr><td>Analista</td><td>4 vagas</td></tr></table>"
        "<p>Linha 1<br/>Linha 2</p>"
        "<img src='logo.jpg' />"
    )
    resultado = html_para_texto(bruto)
    assert "EDITAL Nº 10" in resultado
    assert "alert" not in resultado
    assert "logo.jpg" not in resultado
    assert "\x00" not in resultado
    assert "Analista 4 vagas" in resultado
    assert "Linha 1\nLinha 2" in resultado


def test_normalizar_url_pagina_promove_https_e_ajusta_pagina() -> None:
    url = (
        "http://pesquisa.in.gov.br/imprensa/jsp/visualiza/index.jsp"
        "?data=28/12/2026&jornal=530&pagina=45"
    )
    assert normalizar_url_pagina(url) == (
        "https://pesquisa.in.gov.br/imprensa/jsp/visualiza/index.jsp"
        "?data=28%2F12%2F2026&jornal=530&pagina=45"
    )
    assert normalizar_url_pagina(url, pagina=1).endswith("jornal=530&pagina=1")
    assert normalizar_url_pagina("javascript:alert(1)") == ""
    assert normalizar_url_pagina("") == ""


def test_parsear_xml_materia_le_metadados_e_rejeita_entidade_ou_sem_pagina() -> None:
    xml_bytes = (DADOS_DIR / "dou_do3_concurso.xml").read_bytes()
    materia = parsear_xml_materia(
        xml_bytes,
        secao_esperada="DO3",
        data_esperada=date(2026, 12, 28),
        nome_arquivo="530_20261228_20000001.xml",
    )
    assert materia is not None
    assert materia.id_materia == "20000001"
    assert materia.secao == "DO3"
    assert materia.data == date(2026, 12, 28)
    assert materia.edicao == "243"
    assert materia.numero_pagina == 45
    assert materia.url_pagina.startswith("https://pesquisa.in.gov.br/")
    assert "Universidade Federal Exemplo" in materia.orgao
    assert "CONCURSO PÚBLICO" in materia.titulo
    assert "Analista de TI" in materia.texto

    sem_pagina = b'<xml><article pubName="DO3"><body><Texto>Oi</Texto></body></article></xml>'
    assert (
        parsear_xml_materia(
            sem_pagina,
            secao_esperada="DO3",
            data_esperada=date(2026, 12, 28),
        )
        is None
    )

    with pytest.raises(Exception):
        parsear_xml_materia(
            b'<!DOCTYPE foo [<!ENTITY xxe "x">]><xml/>',
            secao_esperada="DO3",
            data_esperada=date(2026, 12, 28),
        )


def test_ler_pacote_zip_dou_filtra_por_materia_e_agrupa_mesma_pagina() -> None:
    zip_bytes = _montar_zip(
        {
            "3_LOGO_28_001.jpg": b"\xff\xd8\xff\xe0falso",
            "530_20261228_20000001.xml": (DADOS_DIR / "dou_do3_concurso.xml").read_bytes(),
            "530_20261228_20000002.xml": (
                DADOS_DIR / "dou_do3_concurso_mesma_pagina.xml"
            ).read_bytes(),
            "530_20261228_20000003.xml": (DADOS_DIR / "dou_do3_licitacao.xml").read_bytes(),
            "530_20261228_quebrado.xml": b"<xml><incompleto>",
        }
    )

    secao = ler_pacote_zip_dou(zip_bytes, data=date(2026, 12, 28), secao="DO3")
    assert secao.data == date(2026, 12, 28)
    assert secao.secao == "DO3"
    assert secao.edicao == "243 (DO3)"
    assert secao.extra is False
    assert secao.materias_total == 3
    assert secao.materias_tema == 2
    assert secao.erros_xml == 1
    assert secao.url_edicao.startswith("https://pesquisa.in.gov.br/")
    assert secao.url_edicao.endswith("pagina=1")
    assert len(secao.paginas_tema) == 1
    assert secao.paginas_tema[0].numero == 45
    assert "Analista de TI" in secao.paginas_tema[0].texto
    assert "enfermeiros e médicos" in secao.paginas_tema[0].texto
    assert "material de escritório" not in secao.paginas_tema[0].texto

    secao_extra = ler_pacote_zip_dou(zip_bytes, data=date(2026, 12, 28), secao="DO3E")
    assert secao_extra.extra is True
    assert secao_extra.edicao == "243 (DO3E)"


def test_cliente_inlabs_login_download_ritmo_e_404() -> None:
    zip_do3 = _montar_zip(
        {"530_20261228_20000001.xml": (DADOS_DIR / "dou_do3_concurso.xml").read_bytes()}
    )
    chamadas: list[tuple[str, str]] = []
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
        chamadas.append((request.method, url))
        if url == URL_LOGIN_INLABS:
            return httpx.Response(
                200,
                text="ok",
                headers={"Set-Cookie": f"{COOKIE_SESSAO}=sessao-ficticia; Path=/"},
            )
        if url.startswith(URL_DOWNLOAD_INLABS) and "DO3.zip" in url:
            assert request.headers.get("origem") == HEADER_ORIGEM_INLABS
            return httpx.Response(200, content=zip_do3)
        if url.startswith(URL_DOWNLOAD_INLABS) and "DO3E.zip" in url:
            return httpx.Response(404, text="not found")
        return httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    with ClienteInlabs(
        "usuario@exemplo.invalid",
        "senha-ficticia",
        intervalo_minimo_segundos=1.0,
        cliente_http=http,
        dormir=dormir,
        relogio=relogio,
    ) as cliente:
        assert cliente.baixar_pacote_xml(date(2026, 12, 28), "DO3") == zip_do3
        assert cliente.baixar_pacote_xml(date(2026, 12, 28), "DO3E") is None

    assert len(chamadas) == 3
    assert chamadas[0] == ("POST", URL_LOGIN_INLABS)
    assert esperas == [1.0, 1.0]


def test_cliente_inlabs_para_no_waf_e_nao_vaza_credenciais() -> None:
    chamadas_waf = 0

    def handler_waf(request: httpx.Request) -> httpx.Response:
        nonlocal chamadas_waf
        chamadas_waf += 1
        return httpx.Response(
            200,
            text="<html><title>Request Rejected</title><body>WAF</body></html>",
            headers={"content-type": "text/html"},
        )

    http_waf = httpx.Client(transport=httpx.MockTransport(handler_waf))
    with ClienteInlabs(
        "usuario@exemplo.invalid",
        "senha-super-secreta",
        cliente_http=http_waf,
        intervalo_minimo_segundos=0.0,
    ) as cliente:
        with pytest.raises(ErroBloqueioWAF):
            cliente.baixar_pacote_xml(date(2026, 12, 28), "DO3")
    assert chamadas_waf == 1

    def handler_sem_cookie(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text="Falha para usuario@exemplo.invalid com senha-super-secreta",
            headers={"content-type": "text/html"},
        )

    http_erro = httpx.Client(transport=httpx.MockTransport(handler_sem_cookie))
    with ClienteInlabs(
        "usuario@exemplo.invalid",
        "senha-super-secreta",
        cliente_http=http_erro,
        intervalo_minimo_segundos=0.0,
    ) as cliente:
        with pytest.raises(ErroCredenciaisInlabs) as exc:
            cliente.login()
    assert "senha-super-secreta" not in str(exc.value)
    assert "usuario@exemplo.invalid" not in str(exc.value)


def test_coletar_dou_inlabs_grava_idempotente_simula_e_para_em_waf(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    zip_do2 = _montar_zip(
        {"529_20261228_20000004.xml": (DADOS_DIR / "dou_do2_nomeacao.xml").read_bytes()}
    )
    zip_do3 = _montar_zip(
        {
            "530_20261228_20000001.xml": (DADOS_DIR / "dou_do3_concurso.xml").read_bytes(),
            "530_20261228_20000002.xml": (
                DADOS_DIR / "dou_do3_concurso_mesma_pagina.xml"
            ).read_bytes(),
            "530_20261228_20000003.xml": (DADOS_DIR / "dou_do3_licitacao.xml").read_bytes(),
        }
    )
    # Adiciona arquivo neutro só para garantir hash diferente da edição ordinária.
    zip_do3_extra = _montar_zip(
        {
            "530_20261228_20000001.xml": (DADOS_DIR / "dou_do3_concurso.xml").read_bytes(),
            "nota.txt": b"extra",
        }
    )

    downloads: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == URL_LOGIN_INLABS:
            return httpx.Response(
                200,
                text="ok",
                headers={"Set-Cookie": f"{COOKIE_SESSAO}=sessao-teste; Path=/"},
            )
        downloads.append(url)
        if "2026-12-28-DO2.zip" in url:
            return httpx.Response(200, content=zip_do2)
        if "2026-12-28-DO3.zip" in url:
            return httpx.Response(200, content=zip_do3)
        if "2026-12-28-DO3E.zip" in url:
            return httpx.Response(200, content=zip_do3_extra)
        if "2026-12-29-DO2.zip" in url:
            return httpx.Response(403, text="Forbidden")
        return httpx.Response(404)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    with ClienteInlabs(
        "usuario@exemplo.invalid",
        "senha-ficticia",
        cliente_http=http,
        intervalo_minimo_segundos=0.0,
    ) as cliente:
        # 1. Simulação não grava nada.
        rel_sim = coletar_dou_inlabs(
            date(2026, 12, 28),
            date(2026, 12, 28),
            secoes=("DO2", "DO3"),
            cliente=cliente,
            simular=True,
        )
        assert rel_sim.simulado is True
        assert rel_sim.materias_do_tema == 3
        assert rel_sim.paginas_gravadas == 2

        with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
            assert conn.execute("SELECT COUNT(*) FROM diarios").fetchone()[0] == 0

            # 2. Coleta real grava DO2 e DO3 (ordinário) e DO3E (extra).
            downloads.clear()
            rel = coletar_dou_inlabs(
                date(2026, 12, 28),
                date(2026, 12, 28),
                secoes=("DO2", "DO3", "DO3E"),
                cliente=cliente,
                conexao=conn,
            )
            assert rel.diarios_novos == 3
            assert rel.paginas_gravadas == 3
            assert rel.trechos_gravados >= 3
            assert rel.bloqueio_waf is False

            linhas = conn.execute(
                """
                SELECT d.fonte, d.territorio_id, d.municipio, d.uf, d.edicao, d.extra,
                       d.url, p.numero
                FROM diarios AS d
                JOIN paginas AS p ON p.diario_id = d.id
                ORDER BY d.edicao, p.numero
                """
            ).fetchall()
            assert len(linhas) == 3
            assert linhas[0][:6] == (NOME_FONTE, TERRITORIO_ID, NOME_MUNICIPIO, UF, "243 (DO2)", False)
            assert linhas[0][7] == 18
            assert linhas[1][:6] == (NOME_FONTE, TERRITORIO_ID, NOME_MUNICIPIO, UF, "243 (DO3)", False)
            assert linhas[1][7] == 45
            assert linhas[2][:6] == (NOME_FONTE, TERRITORIO_ID, NOME_MUNICIPIO, UF, "243 (DO3E)", True)
            assert linhas[2][7] == 45
            assert all(linha[6].startswith("https://pesquisa.in.gov.br/") for linha in linhas)

            # 3. Reexecução é idempotente e pula seções já gravadas sem baixar novamente.
            downloads.clear()
            rel_rep = coletar_dou_inlabs(
                date(2026, 12, 28),
                date(2026, 12, 28),
                secoes=("DO2", "DO3", "DO3E"),
                cliente=cliente,
                conexao=conn,
            )
            assert rel_rep.secoes_puladas == 3
            assert rel_rep.secoes_consultadas == 0
            assert downloads == []

            # 4. Bloqueio WAF interrompe imediatamente sem consultar a próxima seção.
            downloads.clear()
            rel_waf = coletar_dou_inlabs(
                date(2026, 12, 29),
                date(2026, 12, 29),
                secoes=("DO2", "DO3"),
                cliente=cliente,
                conexao=conn,
            )
            assert rel_waf.bloqueio_waf is True
            assert rel_waf.secoes_consultadas == 1
            assert len(downloads) == 1
