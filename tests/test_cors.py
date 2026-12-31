"""Testes da política de CORS da API pública e bloqueio nas rotas internas."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.agente as modulo_agente
from app.agente.responder import MENSAGEM_NAO_ENCONTREI, ResultadoPergunta
from app.api.main import app, obter_llm
from app.db import obter_conexao
from app.llm import LLMFalso
from app.migrar import aplicar_migracoes

ORIGEM_PAGES = "https://micaeltoscano.github.io"
ORIGEM_LOCAL_VITE = "http://localhost:5173"
ORIGEM_NAO_PERMITIDA = "https://site-estranho.example"


def _instalar_responder_simples(monkeypatch: pytest.MonkeyPatch) -> None:
    def _responder(
        _conexao: Any,
        _pergunta: str,
        *,
        llm: Any,
        limiar_similaridade: float = 0.5,
        modo: str = "grafo",
    ) -> ResultadoPergunta:
        return ResultadoPergunta(
            encontrou=False,
            resposta=MENSAGEM_NAO_ENCONTREI,
            fontes=[],
        )

    monkeypatch.setattr(modulo_agente, "responder", _responder, raising=False)


def _tem_cabecalho_cors(resposta: Any) -> bool:
    return any(chave.lower().startswith("access-control-") for chave in resposta.headers)


def test_saude_origem_permitida_recebe_cors_sem_credenciais(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.delenv("CORS_ORIGENS", raising=False)

    cliente = TestClient(app)
    resposta = cliente.get("/saude", headers={"Origin": ORIGEM_PAGES})

    assert resposta.status_code == 200
    assert resposta.headers.get("access-control-allow-origin") == ORIGEM_PAGES
    assert resposta.headers.get("access-control-expose-headers") == "Retry-After"
    assert "access-control-allow-credentials" not in resposta.headers
    assert "origin" in resposta.headers.get("vary", "").lower()


def test_perguntas_origem_permitida_expondo_retry_after_no_429(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("LIMITE_PERGUNTAS_POR_IP_HORA", "1")
    monkeypatch.setenv("SAL_IP", "sal-cors-429")
    monkeypatch.delenv("CORS_ORIGENS", raising=False)

    _instalar_responder_simples(monkeypatch)
    app.dependency_overrides[obter_llm] = lambda: LLMFalso()
    try:
        cliente = TestClient(app)
        r1 = cliente.post(
            "/perguntas",
            json={"pergunta": "Primeira pergunta"},
            headers={"Origin": ORIGEM_LOCAL_VITE},
        )
        r2 = cliente.post(
            "/perguntas",
            json={"pergunta": "Segunda pergunta"},
            headers={"Origin": ORIGEM_LOCAL_VITE},
        )
    finally:
        app.dependency_overrides.clear()

    assert r1.status_code == 200
    assert r1.headers.get("access-control-allow-origin") == ORIGEM_LOCAL_VITE
    assert r1.headers.get("access-control-expose-headers") == "Retry-After"
    assert "access-control-allow-credentials" not in r1.headers

    assert r2.status_code == 429
    assert "retry-after" in r2.headers
    assert r2.headers.get("access-control-allow-origin") == ORIGEM_LOCAL_VITE
    assert r2.headers.get("access-control-expose-headers") == "Retry-After"
    assert "access-control-allow-credentials" not in r2.headers


def test_origem_nao_permitida_nao_recebe_cabecalhos_cors(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("SAL_IP", "sal-cors-bloqueio")
    monkeypatch.delenv("CORS_ORIGENS", raising=False)

    _instalar_responder_simples(monkeypatch)
    app.dependency_overrides[obter_llm] = lambda: LLMFalso()
    try:
        cliente = TestClient(app)
        r_saude = cliente.get("/saude", headers={"Origin": ORIGEM_NAO_PERMITIDA})
        r_pergunta = cliente.post(
            "/perguntas",
            json={"pergunta": "Teste origem bloqueada"},
            headers={"Origin": ORIGEM_NAO_PERMITIDA},
        )
        r_preflight = cliente.options(
            "/perguntas",
            headers={
                "Origin": ORIGEM_NAO_PERMITIDA,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
    finally:
        app.dependency_overrides.clear()

    assert r_saude.status_code == 200
    assert not _tem_cabecalho_cors(r_saude)
    assert r_pergunta.status_code == 200
    assert not _tem_cabecalho_cors(r_pergunta)
    assert r_preflight.status_code == 403
    assert not _tem_cabecalho_cors(r_preflight)


def test_preflight_origem_permitida_aceita_content_type_e_recusa_cabecalho_extra(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CORS_ORIGENS", raising=False)
    cliente = TestClient(app)

    ok_perguntas = cliente.options(
        "/perguntas",
        headers={
            "Origin": ORIGEM_PAGES,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )
    ok_saude = cliente.options(
        "/saude",
        headers={
            "Origin": ORIGEM_PAGES,
            "Access-Control-Request-Method": "GET",
        },
    )
    metodo_errado = cliente.options(
        "/saude",
        headers={
            "Origin": ORIGEM_PAGES,
            "Access-Control-Request-Method": "POST",
        },
    )
    cabecalho_extra = cliente.options(
        "/perguntas",
        headers={
            "Origin": ORIGEM_PAGES,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type, Authorization",
        },
    )

    assert ok_perguntas.status_code == 204
    assert ok_perguntas.headers.get("access-control-allow-origin") == ORIGEM_PAGES
    assert ok_perguntas.headers.get("access-control-allow-methods") == "POST, OPTIONS"
    assert ok_perguntas.headers.get("access-control-allow-headers") == "Content-Type"
    assert ok_perguntas.headers.get("access-control-expose-headers") == "Retry-After"
    assert "access-control-allow-credentials" not in ok_perguntas.headers

    assert ok_saude.status_code == 204
    assert ok_saude.headers.get("access-control-allow-origin") == ORIGEM_PAGES
    assert ok_saude.headers.get("access-control-allow-methods") == "GET, OPTIONS"
    assert "access-control-allow-credentials" not in ok_saude.headers

    assert metodo_errado.status_code == 405
    assert not _tem_cabecalho_cors(metodo_errado)

    assert cabecalho_extra.status_code == 403
    assert not _tem_cabecalho_cors(cabecalho_extra)


def test_cors_origens_personalizada_com_espacos_e_barra_final(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("CORS_ORIGENS", " https://meu-site.example/ , https://outro.example ")

    cliente = TestClient(app)
    permitida = cliente.get("/saude", headers={"Origin": "https://meu-site.example"})
    antiga_padrao = cliente.get("/saude", headers={"Origin": ORIGEM_PAGES})

    assert permitida.status_code == 200
    assert permitida.headers.get("access-control-allow-origin") == "https://meu-site.example"
    assert antiga_padrao.status_code == 200
    assert not _tem_cabecalho_cors(antiga_padrao)


def test_rotas_interno_nao_tem_cors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TOKEN_INTERNO", "token-secreto-teste")
    monkeypatch.delenv("CORS_ORIGENS", raising=False)
    cliente = TestClient(app)

    preflight_coletas = cliente.options(
        "/interno/coletas",
        headers={
            "Origin": ORIGEM_PAGES,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )
    get_alertas = cliente.get(
        "/interno/alertas/pendentes",
        headers={"Origin": ORIGEM_PAGES},
    )
    post_coletas = cliente.post(
        "/interno/coletas",
        json={"dias": 1},
        headers={"Origin": ORIGEM_PAGES},
    )

    assert not _tem_cabecalho_cors(preflight_coletas)
    assert not _tem_cabecalho_cors(get_alertas)
    assert not _tem_cabecalho_cors(post_coletas)


def test_preflight_nao_consome_limite_ip_nem_consulta_banco(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("LIMITE_PERGUNTAS_POR_IP_HORA", "1")
    monkeypatch.setenv("TETO_DIARIO_LLM_USD", "0.00")
    monkeypatch.setenv("SAL_IP", "sal-preflight-cors")
    monkeypatch.delenv("CORS_ORIGENS", raising=False)

    cliente = TestClient(app)
    for _ in range(3):
        resposta = cliente.options(
            "/perguntas",
            headers={
                "Origin": ORIGEM_PAGES,
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
        )
        assert resposta.status_code == 204

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        total = conexao.execute("SELECT COUNT(*) FROM uso_limite_ip").fetchone()[0]
    assert total == 0
