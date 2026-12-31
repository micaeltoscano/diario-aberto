"""Testes de limite por IP, janela móvel, concorrência, X-Forwarded-For e teto diário."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.agente as modulo_agente
from app.agente.datas import FUSO_FORTALEZA
from app.agente.responder import MENSAGEM_NAO_ENCONTREI, ResultadoPergunta
from app.api.limites import gerar_hash_ip, verificar_limite_ip
from app.api.main import app, obter_llm
from app.db import obter_conexao
from app.llm import LLMFalso
from app.llm.base import SemIA
from app.migrar import aplicar_migracoes


def _instalar_responder_simples(
    monkeypatch: pytest.MonkeyPatch,
    contador: list[int] | None = None,
) -> None:
    def _responder(
        _conexao: Any,
        _pergunta: str,
        *,
        llm: Any,
        limiar_similaridade: float = 0.5,
        modo: str = "grafo",
    ) -> ResultadoPergunta:
        if contador is not None:
            contador.append(1)
        return ResultadoPergunta(
            encontrou=False,
            resposta=MENSAGEM_NAO_ENCONTREI,
            fontes=[],
        )

    monkeypatch.setattr(modulo_agente, "responder", _responder, raising=False)


def test_limite_por_ip_retorna_429_com_retry_after_e_nao_salva_ip_puro(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("LIMITE_PERGUNTAS_POR_IP_HORA", "2")
    monkeypatch.setenv("SAL_IP", "sal-fixo-teste-429")
    monkeypatch.setenv("CONFIAR_PROXY", "true")

    chamadas: list[int] = []
    _instalar_responder_simples(monkeypatch, chamadas)
    app.dependency_overrides[obter_llm] = lambda: LLMFalso()

    ip_cliente = "203.0.113.10"
    try:
        cliente = TestClient(app)
        r1 = cliente.post(
            "/perguntas",
            json={"pergunta": "Pergunta 1"},
            headers={"X-Forwarded-For": ip_cliente},
        )
        r2 = cliente.post(
            "/perguntas",
            json={"pergunta": "Pergunta 2"},
            headers={"X-Forwarded-For": ip_cliente},
        )
        r3 = cliente.post(
            "/perguntas",
            json={"pergunta": "Pergunta 3"},
            headers={"X-Forwarded-For": ip_cliente},
        )
    finally:
        app.dependency_overrides.clear()

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r3.status_code == 429
    assert "Retry-After" in r3.headers
    retry_after = int(r3.headers["Retry-After"])
    assert 1 <= retry_after <= 3600
    assert r3.json()["erro"] == "limite_perguntas_excedido"
    # A 3ª pergunta não deve chegar ao agente/LLM.
    assert len(chamadas) == 2

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        hashes = [
            linha[0]
            for linha in conexao.execute("SELECT ip_hash FROM uso_limite_ip").fetchall()
        ]
    assert len(hashes) == 2
    assert all(ip_cliente not in h for h in hashes)
    assert all(h == gerar_hash_ip(ip_cliente, "sal-fixo-teste-429") for h in hashes)


def test_janela_expira_e_remove_registros_antigos(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("LIMITE_PERGUNTAS_POR_IP_HORA", "1")
    monkeypatch.setenv("SAL_IP", "sal-janela")
    monkeypatch.setenv("CONFIAR_PROXY", "true")

    _instalar_responder_simples(monkeypatch)
    app.dependency_overrides[obter_llm] = lambda: LLMFalso()

    try:
        cliente = TestClient(app)
        primeira = cliente.post(
            "/perguntas",
            json={"pergunta": "Primeira"},
            headers={"X-Forwarded-For": "198.51.100.5"},
        )
        bloqueada = cliente.post(
            "/perguntas",
            json={"pergunta": "Bloqueada"},
            headers={"X-Forwarded-For": "198.51.100.5"},
        )

        assert primeira.status_code == 200
        assert bloqueada.status_code == 429

        # Simula expiração da janela de 1 hora no banco.
        with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
            conexao.execute(
                "UPDATE uso_limite_ip SET criado_em = NOW() - INTERVAL '61 minutes'"
            )
            conexao.execute(
                "INSERT INTO uso_limite_ip (ip_hash, criado_em) VALUES ('hash_antigo', NOW() - INTERVAL '2 hours')"
            )
            conexao.commit()

        liberada = cliente.post(
            "/perguntas",
            json={"pergunta": "Depois de 1h"},
            headers={"X-Forwarded-For": "198.51.100.5"},
        )
    finally:
        app.dependency_overrides.clear()

    assert liberada.status_code == 200

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        hashes_restantes = [
            linha[0]
            for linha in conexao.execute("SELECT ip_hash FROM uso_limite_ip").fetchall()
        ]
    assert "hash_antigo" not in hashes_restantes
    assert len(hashes_restantes) == 1


def test_limite_ip_seguro_com_requisicoes_simultaneas(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    ip_hash = gerar_hash_ip("203.0.113.77", "sal-concorrencia")
    limite = 5
    total_requisicoes = 16

    def _tentar(_: int) -> tuple[bool, int]:
        with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
            return verificar_limite_ip(
                conexao,
                ip_hash,
                limite_por_hora=limite,
            )

    with ThreadPoolExecutor(max_workers=8) as executor:
        resultados = list(executor.map(_tentar, range(total_requisicoes)))

    permitidas = [r for r in resultados if r[0]]
    bloqueadas = [r for r in resultados if not r[0]]

    assert len(permitidas) == limite
    assert len(bloqueadas) == total_requisicoes - limite
    assert all(retry >= 1 for _, retry in bloqueadas)

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        contagem = conexao.execute("SELECT COUNT(*) FROM uso_limite_ip").fetchone()[0]
    assert contagem == limite


def test_x_forwarded_for_forjado_ignorado_quando_confiar_proxy_falso(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("LIMITE_PERGUNTAS_POR_IP_HORA", "1")
    monkeypatch.setenv("SAL_IP", "sal-xff-falso")
    monkeypatch.setenv("CONFIAR_PROXY", "false")

    _instalar_responder_simples(monkeypatch)
    app.dependency_overrides[obter_llm] = lambda: LLMFalso()

    try:
        cliente = TestClient(app)
        # Cliente tenta burlar trocando X-Forwarded-For, mas CONFIAR_PROXY=false.
        r1 = cliente.post(
            "/perguntas",
            json={"pergunta": "Primeira"},
            headers={"X-Forwarded-For": "1.1.1.1"},
        )
        r2 = cliente.post(
            "/perguntas",
            json={"pergunta": "Segunda"},
            headers={"X-Forwarded-For": "2.2.2.2"},
        )
    finally:
        app.dependency_overrides.clear()

    assert r1.status_code == 200
    assert r2.status_code == 429


def test_x_forwarded_for_forjado_usa_ultimo_ip_posto_pelo_proxy(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("LIMITE_PERGUNTAS_POR_IP_HORA", "1")
    monkeypatch.setenv("SAL_IP", "sal-xff-proxy")
    monkeypatch.setenv("CONFIAR_PROXY", "true")

    _instalar_responder_simples(monkeypatch)
    app.dependency_overrides[obter_llm] = lambda: LLMFalso()

    ip_real = "198.51.100.42"
    try:
        cliente = TestClient(app)
        # Cliente forja valores diferentes à esquerda; o proxy sempre anexa ip_real à direita.
        r1 = cliente.post(
            "/perguntas",
            json={"pergunta": "Primeira"},
            headers={"X-Forwarded-For": f"10.0.0.1, {ip_real}"},
        )
        r2 = cliente.post(
            "/perguntas",
            json={"pergunta": "Segunda"},
            headers={"X-Forwarded-For": f"10.0.0.2, {ip_real}"},
        )
        # Outro cliente real atrás do mesmo proxy ainda tem cota própria.
        r3 = cliente.post(
            "/perguntas",
            json={"pergunta": "Outro IP"},
            headers={"X-Forwarded-For": "10.0.0.2, 198.51.100.99"},
        )
    finally:
        app.dependency_overrides.clear()

    assert r1.status_code == 200
    assert r2.status_code == 429
    assert r3.status_code == 200


def test_teto_diario_bloqueia_com_503_antes_de_chamar_llm(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("TETO_DIARIO_LLM_USD", "0.50")
    monkeypatch.setenv("LIMITE_PERGUNTAS_POR_IP_HORA", "10")
    monkeypatch.setenv("SAL_IP", "sal-teto")
    monkeypatch.setenv("AGENTE_MODO", "grafo")

    agora_fortaleza = datetime.now(FUSO_FORTALEZA)
    ontem_fortaleza = agora_fortaleza - timedelta(days=1)

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        # Gasto de ontem não entra na conta de hoje.
        conexao.execute(
            """
            INSERT INTO consultas (pergunta, resposta, encontrou, modelo, custo, tempo_ms, criado_em)
            VALUES ('ontem', 'resp', TRUE, 'modelo-teste', 1.00, 100, %s)
            """,
            (ontem_fortaleza,),
        )
        # Gasto de hoje atinge exatamente o teto de US$ 0,50.
        conexao.execute(
            """
            INSERT INTO consultas (pergunta, resposta, encontrou, modelo, custo, tempo_ms, criado_em)
            VALUES ('hoje1', 'resp', TRUE, 'modelo-teste', 0.30, 100, %s),
                   ('hoje2', 'resp', TRUE, 'modelo-teste', 0.20, 100, %s)
            """,
            (agora_fortaleza, agora_fortaleza),
        )
        conexao.commit()

    chamadas_agente: list[int] = []
    _instalar_responder_simples(monkeypatch, chamadas_agente)

    llm_chamado = False

    def _falhar_se_chamar(_s: str, _u: str, _e: Any) -> dict[str, Any]:
        nonlocal llm_chamado
        llm_chamado = True
        raise AssertionError("O LLM não deve ser chamado quando o teto diário foi atingido.")

    app.dependency_overrides[obter_llm] = lambda: LLMFalso(responder=_falhar_se_chamar)

    try:
        cliente = TestClient(app)
        resposta = cliente.post("/perguntas", json={"pergunta": "Ainda pode?"})
    finally:
        app.dependency_overrides.clear()

    assert resposta.status_code == 503
    assert resposta.json()["erro"] == "teto_diario_atingido"
    assert chamadas_agente == []
    assert llm_chamado is False

    # Não deve ter consumido cota de IP ao recusar pelo teto diário.
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        usos_ip = conexao.execute("SELECT COUNT(*) FROM uso_limite_ip").fetchone()[0]
    assert usos_ip == 0


def test_teto_diario_no_modo_assistido_segue_sem_chamar_o_llm_pago(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("TETO_DIARIO_LLM_USD", "0.00")
    monkeypatch.setenv("LIMITE_PERGUNTAS_POR_IP_HORA", "1")
    monkeypatch.setenv("SAL_IP", "sal-sem-ia")
    monkeypatch.setenv("AGENTE_MODO", "assistido")
    recebidos: list[Any] = []

    def _responder(_c: Any, _p: str, *, llm: Any, **_k: Any) -> ResultadoPergunta:
        recebidos.append(llm)
        return ResultadoPergunta(encontrou=False, resposta=MENSAGEM_NAO_ENCONTREI, fontes=[])

    monkeypatch.setattr(modulo_agente, "responder", _responder)
    app.dependency_overrides[obter_llm] = lambda: LLMFalso(responder=lambda *_a: {})
    try:
        cliente = TestClient(app)
        primeira = cliente.post("/perguntas", json={"pergunta": "concurso em maceio"})
        segunda = cliente.post("/perguntas", json={"pergunta": "concurso em maceio"})
    finally:
        app.dependency_overrides.clear()

    assert primeira.status_code == 200
    assert [type(m) for m in recebidos] == [SemIA]
    assert segunda.status_code == 429  # O limite por IP continua valendo.


def test_teto_diario_permite_quando_gasto_e_apenas_de_ontem(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("TETO_DIARIO_LLM_USD", "0.50")
    monkeypatch.setenv("SAL_IP", "sal-teto-ontem")

    ontem = datetime.now(FUSO_FORTALEZA) - timedelta(days=1)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        conexao.execute(
            """
            INSERT INTO consultas (pergunta, resposta, encontrou, modelo, custo, tempo_ms, criado_em)
            VALUES ('ontem', 'resp', TRUE, 'modelo-teste', 5.00, 100, %s)
            """,
            (ontem,),
        )
        conexao.commit()

    chamadas: list[int] = []
    _instalar_responder_simples(monkeypatch, chamadas)
    app.dependency_overrides[obter_llm] = lambda: LLMFalso()

    try:
        cliente = TestClient(app)
        resposta = cliente.post("/perguntas", json={"pergunta": "Novo dia"})
    finally:
        app.dependency_overrides.clear()

    assert resposta.status_code == 200
    assert len(chamadas) == 1


def test_lambda_function_url_prioriza_source_ip_sobre_x_forwarded_for(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("LIMITE_PERGUNTAS_POR_IP_HORA", "1")
    monkeypatch.setenv("SAL_IP", "sal-lambda-source-ip")
    monkeypatch.setenv("CONFIAR_PROXY", "true")

    _instalar_responder_simples(monkeypatch)
    app.dependency_overrides[obter_llm] = lambda: LLMFalso()

    contexto_cliente_a = '{"http": {"sourceIp": "203.0.113.50"}}'
    contexto_cliente_b = '{"http": {"sourceIp": "203.0.113.51"}}'
    try:
        cliente = TestClient(app)
        # Mesmo tentando trocar X-Forwarded-For, vale http.sourceIp injetado pelo Lambda Web Adapter.
        r1 = cliente.post(
            "/perguntas",
            json={"pergunta": "Primeira"},
            headers={
                "x-amzn-request-context": contexto_cliente_a,
                "X-Forwarded-For": "10.0.0.1",
            },
        )
        r2 = cliente.post(
            "/perguntas",
            json={"pergunta": "Segunda"},
            headers={
                "x-amzn-request-context": contexto_cliente_a,
                "X-Forwarded-For": "10.0.0.2",
            },
        )
        r3 = cliente.post(
            "/perguntas",
            json={"pergunta": "Outro cliente"},
            headers={
                "x-amzn-request-context": contexto_cliente_b,
                "X-Forwarded-For": "10.0.0.2",
            },
        )
    finally:
        app.dependency_overrides.clear()

    assert r1.status_code == 200
    assert r2.status_code == 429
    assert r3.status_code == 200


def test_lambda_source_ip_ignorado_quando_confiar_proxy_falso(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("LIMITE_PERGUNTAS_POR_IP_HORA", "1")
    monkeypatch.setenv("SAL_IP", "sal-lambda-falso")
    monkeypatch.setenv("CONFIAR_PROXY", "false")

    _instalar_responder_simples(monkeypatch)
    app.dependency_overrides[obter_llm] = lambda: LLMFalso()

    try:
        cliente = TestClient(app)
        r1 = cliente.post(
            "/perguntas",
            json={"pergunta": "Primeira"},
            headers={"x-amzn-request-context": '{"http": {"sourceIp": "198.51.100.1"}}'},
        )
        r2 = cliente.post(
            "/perguntas",
            json={"pergunta": "Segunda"},
            headers={"x-amzn-request-context": '{"http": {"sourceIp": "198.51.100.2"}}'},
        )
    finally:
        app.dependency_overrides.clear()

    assert r1.status_code == 200
    assert r2.status_code == 429


def test_options_preflight_nao_consome_limite_nem_teto_diario(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("LIMITE_PERGUNTAS_POR_IP_HORA", "1")
    monkeypatch.setenv("TETO_DIARIO_LLM_USD", "0.01")
    monkeypatch.setenv("SAL_IP", "sal-preflight")

    # Teto diário já atingido no banco.
    agora_fortaleza = datetime.now(FUSO_FORTALEZA)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        conexao.execute(
            """
            INSERT INTO consultas (pergunta, resposta, encontrou, modelo, custo, tempo_ms, criado_em)
            VALUES ('hoje', 'resp', TRUE, 'modelo-teste', 0.50, 100, %s)
            """,
            (agora_fortaleza,),
        )
        conexao.commit()

    cliente = TestClient(app)
    for _ in range(3):
        preflight = cliente.options(
            "/perguntas",
            headers={
                "Origin": "https://micaeltoscano.github.io",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert preflight.status_code == 204
        assert (
            preflight.headers.get("access-control-allow-origin")
            == "https://micaeltoscano.github.io"
        )

    # Nenhum uso de limite foi gravado.
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        total = conexao.execute("SELECT COUNT(*) FROM uso_limite_ip").fetchone()[0]
    assert total == 0

    # E quando o teto permite, o usuário ainda tem a cota inteira (1 pergunta).
    monkeypatch.setenv("TETO_DIARIO_LLM_USD", "1.00")
    _instalar_responder_simples(monkeypatch)
    app.dependency_overrides[obter_llm] = lambda: LLMFalso()
    try:
        r_ok = cliente.post(
            "/perguntas",
            json={"pergunta": "Primeira pergunta real"},
            headers={"Origin": "https://micaeltoscano.github.io"},
        )
        r_429 = cliente.post(
            "/perguntas",
            json={"pergunta": "Segunda pergunta real"},
            headers={"Origin": "https://micaeltoscano.github.io"},
        )
    finally:
        app.dependency_overrides.clear()

    assert r_ok.status_code == 200
    assert r_429.status_code == 429
    assert r_429.headers.get("access-control-expose-headers") == "Retry-After"
