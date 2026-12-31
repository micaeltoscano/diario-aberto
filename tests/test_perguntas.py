"""Testes de integração da rota POST /perguntas usando app.agente.responder substituído."""

import logging
from dataclasses import dataclass
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.agente as modulo_agente
from app.agente.responder import (
    AVISO_NAO_SUBSTITUI,
    MENSAGEM_NAO_ENCONTREI,
    ErroLLMComTrechos,
    Fonte,
    ResultadoPergunta,
    responder_pergunta,
)
from app.api.main import app, obter_funcao_busca, obter_llm
from app.db import obter_conexao
from app.llm import ErroLLM, LLMFalso
from app.migrar import aplicar_migracoes


@dataclass
class _TrechoFalso:
    id: int
    texto: str
    similaridade: float
    municipio: str
    data: date
    pagina: int
    link: str


def _instalar_overrides(llm: LLMFalso, trechos: list[_TrechoFalso]) -> None:
    app.dependency_overrides[obter_llm] = lambda: llm
    app.dependency_overrides[obter_funcao_busca] = lambda: (
        lambda *args, **kwargs: trechos
    )


def _instalar_responder_delegado(
    monkeypatch: pytest.MonkeyPatch,
    chamadas: list[dict[str, Any]] | None = None,
) -> None:
    def _responder_falso(
        conexao: Any,
        pergunta: str,
        *,
        llm: Any,
        limiar_similaridade: float = 0.5,
        modo: str = "grafo",
        funcao_busca: Any = None,
    ) -> ResultadoPergunta:
        if chamadas is not None:
            chamadas.append(
                {
                    "pergunta": pergunta,
                    "limiar_similaridade": limiar_similaridade,
                    "modo": modo,
                }
            )
        return responder_pergunta(
            conexao,
            pergunta,
            llm=llm,
            limiar_similaridade=limiar_similaridade,
            funcao_busca=funcao_busca,
        )

    monkeypatch.setattr(modulo_agente, "responder", _responder_falso, raising=False)


def test_post_perguntas_retorna_fontes_verificadas_aviso_e_usa_modo_padrao_grafo(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("SAL_IP", "sal-de-teste-perguntas")
    monkeypatch.delenv("AGENTE_MODO", raising=False)

    chamadas: list[dict[str, Any]] = []
    _instalar_responder_delegado(monkeypatch, chamadas)

    trecho = _TrechoFalso(
        id=5,
        texto="Fica aberto o processo seletivo para enfermagem, CPF 123.456.789-00.",
        similaridade=0.9,
        municipio="Maceió",
        data=date(2026, 1, 15),
        pagina=47,
        link="https://exemplo.org/diario-47.pdf",
    )
    llm = LLMFalso(
        responder=lambda _s, _u, _e: {
            "afirmacoes": [
                {
                    "texto": "Saiu processo seletivo de enfermagem (CPF 123.456.789-00).",
                    "trecho_id": 5,
                    "citacao": "Fica aberto o processo seletivo para enfermagem",
                },
                # Id que não existe no contexto: a afirmação deve ser descartada.
                {
                    "texto": "Afirmação com trecho inexistente.",
                    "trecho_id": 999,
                    "citacao": "Fica aberto",
                },
            ],
        }
    )
    _instalar_overrides(llm, [trecho])

    caplog.set_level(logging.INFO, logger="app.api.main")
    pergunta_secreta = "Teve seleção para enfermagem? CPF 999.888.777-66"

    try:
        cliente = TestClient(app)
        resposta = cliente.post("/perguntas", json={"pergunta": pergunta_secreta})
    finally:
        app.dependency_overrides.clear()

    assert resposta.status_code == 200
    assert len(chamadas) == 1
    assert chamadas[0]["modo"] == "grafo"

    dados = resposta.json()
    assert dados["encontrou"] is True
    assert dados["aviso"] == AVISO_NAO_SUBSTITUI
    assert "não substitui" in dados["aviso"]
    assert "123.456.789-00" not in dados["resposta"]
    assert len(dados["fontes"]) == 1
    assert dados["fontes"][0]["municipio"] == "Maceió"
    assert dados["fontes"][0]["data"] == "2026-01-15"
    assert dados["fontes"][0]["pagina"] == 47
    assert dados["fontes"][0]["link"] == "https://exemplo.org/diario-47.pdf"
    assert "123.456.789-00" not in dados["fontes"][0]["trecho"]

    # Logs não podem conter o texto da pergunta nem CPFs.
    assert "enfermagem" not in caplog.text.lower()
    assert "999.888.777-66" not in caplog.text
    assert "123.456.789-00" not in caplog.text
    assert "modo=grafo" in caplog.text

    with obter_conexao(url_banco_teste) as conexao:
        registro = conexao.execute(
            "SELECT pergunta, resposta, encontrou FROM consultas"
        ).fetchone()
    assert "999.888.777-66" not in registro[0]
    assert "123.456.789-00" not in registro[1]
    assert registro[2] is True


def test_post_perguntas_respeita_agente_modo_simples(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("AGENTE_MODO", "simples")
    monkeypatch.setenv("SAL_IP", "sal-de-teste-modo")

    chamadas: list[dict[str, Any]] = []
    _instalar_responder_delegado(monkeypatch, chamadas)
    llm = LLMFalso()
    _instalar_overrides(llm, [])

    try:
        cliente = TestClient(app)
        resposta = cliente.post("/perguntas", json={"pergunta": "Houve edital?"})
    finally:
        app.dependency_overrides.clear()

    assert resposta.status_code == 200
    assert len(chamadas) == 1
    assert chamadas[0]["modo"] == "simples"


def test_post_perguntas_sem_id_valido_retorna_nao_encontrei(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("SAL_IP", "sal-de-teste-nao-encontrei")
    _instalar_responder_delegado(monkeypatch)

    trecho = _TrechoFalso(
        id=1,
        texto="Aviso de licitação.",
        similaridade=0.8,
        municipio="Maceió",
        data=date(2026, 1, 15),
        pagina=12,
        link="https://exemplo.org/diario-12.pdf",
    )
    llm = LLMFalso(
        responder=lambda _s, _u, _e: {
            "afirmacoes": [
                {
                    "texto": "Sim, existe concurso.",
                    "trecho_id": 12345,
                    "citacao": "Aviso de licitação",
                }
            ],
        }
    )
    _instalar_overrides(llm, [trecho])

    try:
        cliente = TestClient(app)
        resposta = cliente.post("/perguntas", json={"pergunta": "Existe concurso?"})
    finally:
        app.dependency_overrides.clear()

    assert resposta.status_code == 200
    dados = resposta.json()
    assert dados["encontrou"] is False
    assert dados["resposta"] == MENSAGEM_NAO_ENCONTREI
    assert dados["fontes"] == []


def test_post_perguntas_llm_fora_do_ar_retorna_503_com_trechos(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("SAL_IP", "sal-de-teste-llm-fora")
    _instalar_responder_delegado(monkeypatch)

    trecho = _TrechoFalso(
        id=2,
        texto="Resultado preliminar com CPF 111.222.333-44.",
        similaridade=0.88,
        municipio="Maceió",
        data=date(2026, 1, 16),
        pagina=3,
        link="https://exemplo.org/diario-3.pdf",
    )
    llm = LLMFalso(erro=ErroLLM("Falha de rede"))
    _instalar_overrides(llm, [trecho])

    try:
        cliente = TestClient(app)
        resposta = cliente.post("/perguntas", json={"pergunta": "Saiu resultado?"})
    finally:
        app.dependency_overrides.clear()

    assert resposta.status_code == 503
    dados = resposta.json()
    assert dados["erro"] == "llm_indisponivel"
    assert len(dados["trechos"]) == 1
    assert dados["trechos"][0]["link"] == "https://exemplo.org/diario-3.pdf"
    assert "111.222.333-44" not in dados["trechos"][0]["trecho"]
    assert dados["aviso"] == AVISO_NAO_SUBSTITUI


def test_post_perguntas_erro_llm_direto_do_responder_nao_loga_pergunta(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("SAL_IP", "sal-de-teste-erro-direto")

    def _responder_erro(*_args: Any, **_kwargs: Any) -> ResultadoPergunta:
        raise ErroLLMComTrechos(
            "Falha sensível 555.444.333-22",
            [
                Fonte(
                    municipio="Maceió",
                    data=date(2026, 1, 16),
                    pagina=4,
                    link="https://exemplo.org/d.pdf",
                    trecho="Trecho limpo",
                )
            ],
        )

    monkeypatch.setattr(modulo_agente, "responder", _responder_erro, raising=False)
    app.dependency_overrides[obter_llm] = lambda: LLMFalso()
    caplog.set_level(logging.WARNING, logger="app.api.main")

    try:
        cliente = TestClient(app)
        resposta = cliente.post(
            "/perguntas",
            json={"pergunta": "Pergunta confidencial CPF 555.444.333-22"},
        )
    finally:
        app.dependency_overrides.clear()

    assert resposta.status_code == 503
    assert "confidencial" not in caplog.text.lower()
    assert "555.444.333-22" not in caplog.text


def test_post_perguntas_valida_pergunta_vazia_e_tamanho_maximo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TAMANHO_MAX_PERGUNTA", "20")
    cliente = TestClient(app)

    vazia = cliente.post("/perguntas", json={"pergunta": "   "})
    assert vazia.status_code == 422

    grande = cliente.post("/perguntas", json={"pergunta": "a" * 21})
    assert grande.status_code == 422
    assert "20" in grande.json()["detail"]


def test_post_perguntas_provedor_invalido_retorna_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LLM_PROVEDOR", "inexistente")
    cliente = TestClient(app)

    resposta = cliente.post("/perguntas", json={"pergunta": "Qual o edital?"})

    assert resposta.status_code == 503
    assert resposta.json()["erro"] == "llm_mal_configurado"
