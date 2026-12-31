"""Testes da rota GET /aquecer."""

import pytest
from fastapi.testclient import TestClient

import app.api.main as api
from app.migrar import aplicar_migracoes


def test_aquecer_carrega_modelo_sem_llm_nem_limite(url_banco_teste: str, monkeypatch: pytest.MonkeyPatch) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    chamadas: list[str] = []
    monkeypatch.setattr(api, "_aquecer_modelo_embeddings", lambda: chamadas.append("modelo"))

    def proibido(*args, **kwargs):
        raise AssertionError("o aquecimento não pode usar o LLM nem o limite por IP")

    monkeypatch.setattr(api, "criar_llm", proibido)
    monkeypatch.setattr(api, "obter_conexao", proibido)  # o Neon precisa poder dormir
    monkeypatch.setattr(api, "verificar_limite_ip", proibido)
    cliente = TestClient(api.app)

    for _ in range(15):  # acima do limite de 10 perguntas por hora
        resposta = cliente.get("/aquecer")
        assert resposta.status_code == 200

    corpo = resposta.json()
    assert corpo["status"] == "ok" and corpo["modelo"] == "carregado"
    assert chamadas == ["modelo"] * 15


def test_aquecer_503_se_modelo_falhar(url_banco_teste: str, monkeypatch: pytest.MonkeyPatch) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)

    def falha() -> None:
        raise RuntimeError("sem modelo")

    monkeypatch.setattr(api, "_aquecer_modelo_embeddings", falha)
    resposta = TestClient(api.app).get("/aquecer")
    assert resposta.status_code == 503
    assert resposta.json() == {"status": "erro", "modelo": "indisponivel"}


def test_aquecer_tem_cors_para_o_site(url_banco_teste: str, monkeypatch: pytest.MonkeyPatch) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("CORS_ORIGENS", "https://micaeltoscano.github.io")
    monkeypatch.setattr(api, "_aquecer_modelo_embeddings", lambda: None)
    resposta = TestClient(api.app).get("/aquecer", headers={"Origin": "https://micaeltoscano.github.io"})
    assert resposta.status_code == 200
    assert resposta.headers.get("access-control-allow-origin") == "https://micaeltoscano.github.io"
