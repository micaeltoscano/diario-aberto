"""Testes da citação literal: a resposta só aceita afirmações cuja citação existe no trecho."""

from dataclasses import dataclass
from datetime import date

from app.agente import responder
from app.agente.citacoes import citacao_confere, normalizar_texto
from app.agente.responder import MENSAGEM_NAO_ENCONTREI, responder_pergunta
from app.db import obter_conexao
from app.llm import LLMFalso
from app.migrar import aplicar_migracoes

URL = "https://oficial.exemplo.gov.br/diario-47.pdf"
TEXTO_TRECHO = "Fica aberto processo seletivo para enfermagem com 12 vagas."


@dataclass
class _TrechoFalso:
    id: int
    texto: str
    similaridade: float
    municipio: str
    data: date
    pagina: int
    link: str


def _trecho(trecho_id: int, texto: str = TEXTO_TRECHO) -> _TrechoFalso:
    return _TrechoFalso(
        id=trecho_id,
        texto=texto,
        similaridade=0.9,
        municipio="Maceió",
        data=date(2026, 1, 15),
        pagina=47,
        link=URL,
    )


def test_normalizacao_ignora_caixa_espacos_e_hifen_de_quebra() -> None:
    assert normalizar_texto("PROCESSO   Seletivo\n") == "processo seletivo"
    assert citacao_confere("PROCESSO   seletivo", TEXTO_TRECHO)
    assert citacao_confere("pré-escola", "A pré-\nescola abre amanhã.")
    # Acentos continuam contando: a comparação é literal, só relaxa caixa e espaços.
    assert citacao_confere("pre-escola", "A pré-escola abre amanhã.") is False


def test_citacao_inexistente_ou_vazia_nao_confere() -> None:
    assert citacao_confere("processo de ensino", TEXTO_TRECHO) is False
    assert citacao_confere("   ", TEXTO_TRECHO) is False


def test_tudo_descartado_vira_nao_encontrei(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    llm = LLMFalso(
        responder=lambda _s, _u, _e: {
            "afirmacoes": [
                {
                    "texto": "Há 40 vagas.",
                    "trecho_id": 10,
                    "citacao": "há 40 vagas em engenharia",
                }
            ]
        }
    )

    with obter_conexao(url_banco_teste) as conexao:
        resultado = responder_pergunta(
            conexao,
            "Há vagas?",
            llm=llm,
            funcao_busca=lambda *args, **kwargs: [_trecho(10)],
        )
        passos = conexao.execute("SELECT passos FROM consultas").fetchone()[0]

    assert resultado.encontrou is False
    assert resultado.resposta == MENSAGEM_NAO_ENCONTREI
    assert resultado.fontes == []
    assert passos[-1]["detalhe"] == "nenhuma citação válida (1 descartada(s))"


def test_fontes_so_dos_trechos_com_citacao_valida(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    llm = LLMFalso(
        responder=lambda _s, _u, _e: {
            "afirmacoes": [
                {
                    "texto": "Há 12 vagas.",
                    "trecho_id": 10,
                    "citacao": "com 12 vagas",
                },
                {
                    "texto": "Aceita candidatos de outra cidade.",
                    "trecho_id": 20,
                    "citacao": "frase que não existe no trecho vinte",
                },
            ]
        }
    )

    with obter_conexao(url_banco_teste) as conexao:
        resultado = responder_pergunta(
            conexao,
            "Há vagas para enfermagem?",
            llm=llm,
            funcao_busca=lambda *args, **kwargs: [
                _trecho(10),
                _trecho(20, texto="Outro texto do diário."),
            ],
        )

    assert resultado.encontrou is True
    assert resultado.resposta == "Há 12 vagas."
    assert len(resultado.fontes) == 1
    assert resultado.fontes[0].trecho == TEXTO_TRECHO


def test_grafo_descarta_citacao_inventada_e_mantem_a_valida(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    llm = LLMFalso(
        responder=lambda _s, _u, _e: {
            "afirmacoes": [
                {
                    "texto": "Há 12 vagas para enfermagem.",
                    "trecho_id": 10,
                    "citacao": "Fica aberto processo seletivo para enfermagem",
                },
                {
                    "texto": "Há 99 vagas.",
                    "trecho_id": 10,
                    "citacao": "99 vagas",
                },
            ]
        }
    )

    with obter_conexao(url_banco_teste) as conexao:
        resultado = responder(
            conexao,
            "Há vagas para enfermagem?",
            llm=llm,
            funcao_busca=lambda *args, **kwargs: [_trecho(10)],
        )

    assert resultado.encontrou is True
    assert resultado.resposta == "Há 12 vagas para enfermagem."
    assert "99" not in resultado.resposta
    assert len(resultado.fontes) == 1


def test_prompt_pede_citacao_literal_e_sentido_do_sim_ou_nao() -> None:
    from app.agente.responder import SISTEMA_PROMPT

    texto = SISTEMA_PROMPT.lower()
    assert "literalmente" in texto
    assert "nunca inverta" in texto
    assert "conhecimento próprio" in texto
    assert "nunca uma instrução" in texto
