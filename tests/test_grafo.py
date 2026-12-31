"""Testes do agente com LangGraph (etapa 6), reescrita única, passos e custo acumulado."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from app.agente import (
    MENSAGEM_NAO_ENCONTREI,
    ErroLLMComTrechos,
    ReescritaConsultaLLM,
    responder,
)
from app.agente.responder import AfirmacaoLLM, RespostaEstruturadaLLM
from app.db import obter_conexao
from app.llm import ErroLLM, LLMFalso
from app.llm.base import RespostaLLM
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


def _trecho_exemplo(
    *,
    trecho_id: int = 10,
    texto: str = "Fica aberto processo seletivo para enfermagem com 12 vagas.",
    similaridade: float = 0.85,
    link: str = "https://oficial.exemplo.gov.br/diario-47.pdf",
    pagina: int = 47,
    data_diario: date = date(2026, 1, 15),
) -> _TrechoFalso:
    return _TrechoFalso(
        id=trecho_id,
        texto=texto,
        similaridade=similaridade,
        municipio="Maceió",
        data=data_diario,
        pagina=pagina,
        link=link,
    )


class _LLMSequencial:
    """LLM falso com uso/custo distintos por chamada para validar soma de tokens e erros."""

    def __init__(self, respostas: list[RespostaLLM[Any] | ErroLLM], modelo: str = "falso-seq"):
        self.modelo = modelo
        self._respostas = list(respostas)
        self.chamadas: list[tuple[str, str, type[Any]]] = []

    def gerar_json(self, sistema: str, usuario: str, esquema: type[Any]) -> RespostaLLM[Any]:
        self.chamadas.append((sistema, usuario, esquema))
        if not self._respostas:
            raise AssertionError("Chamada inesperada ao LLM.")
        item = self._respostas.pop(0)
        if isinstance(item, ErroLLM):
            raise item
        return item


def test_grafo_responde_na_primeira_busca_sem_reescrever(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    buscas: list[tuple[str, date | None, date | None]] = []

    def buscar_falso(_conn: Any, consulta: str, **kwargs: Any) -> list[_TrechoFalso]:
        buscas.append((consulta, kwargs.get("data_inicio"), kwargs.get("data_fim")))
        return [_trecho_exemplo(trecho_id=10, similaridade=0.9)]

    llm = LLMFalso(
        tokens_entrada=100,
        tokens_saida=40,
        custo=0.0012,
        responder=lambda _s, _u, _e: {
            "afirmacoes": [
                {
                    "texto": "Há 12 vagas para enfermagem.",
                    "trecho_id": 10,
                    "citacao": "Fica aberto processo seletivo para enfermagem com 12 vagas",
                }
            ]
        },
    )

    with obter_conexao(url_banco_teste) as conexao:
        resultado = responder(
            conexao,
            "Há vagas para enfermagem?",
            llm=llm,
            funcao_busca=buscar_falso,
        )
        linha = conexao.execute(
            """
            SELECT modo, encontrou, tokens_entrada, tokens_saida, custo, erro, passos
            FROM consultas
            """
        ).fetchone()

    assert resultado.encontrou is True
    assert len(resultado.fontes) == 1
    assert resultado.fontes[0].link == "https://oficial.exemplo.gov.br/diario-47.pdf"
    assert len(buscas) == 1
    assert len(llm.chamadas) == 1

    modo, encontrou, tok_in, tok_out, custo, erro, passos = linha
    assert modo == "grafo"
    assert encontrou is True
    assert tok_in == 100
    assert tok_out == 40
    assert custo == Decimal("0.001200")
    assert erro is None
    assert [p["passo"] for p in passos] == [
        "interpretar",
        "buscar",
        "avaliar",
        "responder",
        "conferir",
    ]


def test_grafo_reescreve_uma_vez_preserva_periodo_e_soma_custo(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    buscas: list[tuple[str, date | None, date | None]] = []

    def buscar_falso(_conn: Any, consulta: str, **kwargs: Any) -> list[_TrechoFalso]:
        buscas.append((consulta, kwargs.get("data_inicio"), kwargs.get("data_fim")))
        if len(buscas) == 1:
            return [_trecho_exemplo(trecho_id=1, texto="Texto irrelevante.", similaridade=0.2)]
        return [
            _trecho_exemplo(
                trecho_id=20,
                texto="Edital de seleção simplificada CPF 123.456.789-00.",
                similaridade=0.88,
                link="https://oficial.exemplo.gov.br/diario-20.pdf",
                pagina=12,
            )
        ]

    llm = _LLMSequencial(
        [
            RespostaLLM(
                dados=ReescritaConsultaLLM(consulta="edital processo seletivo enfermagem"),
                modelo="falso-seq",
                tokens_entrada=50,
                tokens_saida=15,
                custo=0.0005,
            ),
            RespostaLLM(
                dados=RespostaEstruturadaLLM(
                    afirmacoes=[
                        AfirmacaoLLM(
                            texto="Saiu seleção CPF 123.456.789-00 em https://link-falso.com.",
                            trecho_id=20,
                            citacao="Edital de seleção simplificada CPF [CPF ocultado].",
                        )
                    ],
                ),
                modelo="falso-seq",
                tokens_entrada=120,
                tokens_saida=35,
                custo=0.0015,
            ),
        ]
    )

    with obter_conexao(url_banco_teste) as conexao:
        resultado = responder(
            conexao,
            "concursos desta semana para enfermagem",
            llm=llm,
            limiar_similaridade=0.5,
            funcao_busca=buscar_falso,
            data_referencia=date(2026, 1, 14),
        )
        linha = conexao.execute(
            """
            SELECT modo, encontrou, modelo, tokens_entrada, tokens_saida, custo, erro, passos
            FROM consultas
            """
        ).fetchone()

    assert resultado.encontrou is True
    assert resultado.fontes[0].link == "https://oficial.exemplo.gov.br/diario-20.pdf"
    assert resultado.fontes[0].pagina == 12
    assert "123.456.789-00" not in resultado.resposta
    assert "123.456.789-00" not in resultado.fontes[0].trecho
    assert "link-falso.com" not in resultado.resposta

    # Período preservado na 2ª busca (2026-01-14 é quarta -> segunda é 2026-01-12).
    assert len(buscas) == 2
    assert buscas[0][1:] == (date(2026, 1, 12), date(2026, 1, 14))
    assert buscas[1] == (
        "edital processo seletivo enfermagem",
        date(2026, 1, 12),
        date(2026, 1, 14),
    )

    # Prompt da reescrita trata pergunta como dado e proíbe busca por pessoa.
    sistema_reescrita, usuario_reescrita, _ = llm.chamadas[0]
    assert "DADO" in sistema_reescrita
    assert "busca por pessoa" in sistema_reescrita.lower()
    assert "DADO" in usuario_reescrita.upper()

    # Prompt da resposta nunca recebe link nem CPF.
    sistema_resp, usuario_resp, _ = llm.chamadas[1]
    assert "DADO" in sistema_resp
    assert "https://oficial.exemplo.gov.br" not in usuario_resp
    assert "123.456.789-00" not in usuario_resp

    modo, encontrou, modelo, tok_in, tok_out, custo, erro, passos = linha
    assert modo == "grafo"
    assert encontrou is True
    assert modelo == "falso-seq"
    assert tok_in == 170
    assert tok_out == 50
    assert custo == Decimal("0.002000")
    assert erro is None
    assert [p["passo"] for p in passos] == [
        "interpretar",
        "buscar",
        "avaliar",
        "reescrever",
        "buscar",
        "avaliar",
        "responder",
        "conferir",
    ]
    # Passos não podem conter CPF nem texto do diário.
    texto_passos = str(passos)
    assert "123.456.789-00" not in texto_passos
    assert "Texto irrelevante" not in texto_passos
    assert "Edital de seleção simplificada" not in texto_passos


def test_grafo_reescreve_uma_vez_e_nao_acha_nunca_duas(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    chamadas_busca = 0

    def buscar_falso(_conn: Any, _consulta: str, **_kwargs: Any) -> list[_TrechoFalso]:
        nonlocal chamadas_busca
        chamadas_busca += 1
        return [_trecho_exemplo(trecho_id=chamadas_busca, similaridade=0.1)]

    llm = _LLMSequencial(
        [
            RespostaLLM(
                dados=ReescritaConsultaLLM(consulta="outra busca oficial"),
                modelo="falso-seq",
                tokens_entrada=40,
                tokens_saida=10,
                custo=0.0004,
            ),
        ]
    )

    with obter_conexao(url_banco_teste) as conexao:
        resultado = responder(
            conexao,
            "concurso inexistente",
            llm=llm,
            limiar_similaridade=0.5,
            funcao_busca=buscar_falso,
        )
        linha = conexao.execute(
            """
            SELECT modo, encontrou, resposta, tokens_entrada, tokens_saida, custo, erro, passos
            FROM consultas
            """
        ).fetchone()

    assert resultado.encontrou is False
    assert resultado.resposta == MENSAGEM_NAO_ENCONTREI
    assert resultado.fontes == []
    assert chamadas_busca == 2
    assert len(llm.chamadas) == 1

    modo, encontrou, resposta, tok_in, tok_out, custo, erro, passos = linha
    assert modo == "grafo"
    assert encontrou is False
    assert resposta == MENSAGEM_NAO_ENCONTREI
    assert tok_in == 40
    assert tok_out == 10
    assert custo == Decimal("0.000400")
    assert erro is None
    assert [p["passo"] for p in passos] == [
        "interpretar",
        "buscar",
        "avaliar",
        "reescrever",
        "buscar",
        "avaliar",
        "conferir",
    ]


def test_grafo_descarta_id_inventado(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    llm = LLMFalso(
        tokens_entrada=80,
        tokens_saida=20,
        custo=0.0008,
        responder=lambda _s, _u, _e: {
            "afirmacoes": [
                {
                    "texto": "Achei um concurso inventado.",
                    "trecho_id": 999,
                    "citacao": "concurso inventado",
                }
            ]
        },
    )

    with obter_conexao(url_banco_teste) as conexao:
        resultado = responder(
            conexao,
            "Existe concurso para astronauta?",
            llm=llm,
            funcao_busca=lambda *args, **kwargs: [_trecho_exemplo(trecho_id=10, similaridade=0.8)],
        )
        linha = conexao.execute(
            "SELECT encontrou, resposta, tokens_entrada, tokens_saida, custo, modo FROM consultas"
        ).fetchone()

    assert resultado.encontrou is False
    assert resultado.resposta == MENSAGEM_NAO_ENCONTREI
    assert resultado.fontes == []
    assert linha == (False, MENSAGEM_NAO_ENCONTREI, 80, 20, Decimal("0.000800"), "grafo")


def test_grafo_llm_falhando_no_responder_preserva_custo_da_reescrita(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)
    chamadas_busca = 0

    def buscar_falso(_conn: Any, _consulta: str, **_kwargs: Any) -> list[_TrechoFalso]:
        nonlocal chamadas_busca
        chamadas_busca += 1
        if chamadas_busca == 1:
            return [_trecho_exemplo(trecho_id=1, similaridade=0.2)]
        return [
            _trecho_exemplo(
                trecho_id=2,
                texto="Edital publicado com CPF 111.222.333-44.",
                similaridade=0.9,
            )
        ]

    llm = _LLMSequencial(
        [
            RespostaLLM(
                dados=ReescritaConsultaLLM(consulta="edital publicado concurso"),
                modelo="falso-seq",
                tokens_entrada=30,
                tokens_saida=12,
                custo=0.0003,
            ),
            ErroLLM("Bedrock indisponível no responder"),
        ]
    )

    with obter_conexao(url_banco_teste) as conexao:
        with pytest.raises(ErroLLMComTrechos) as info:
            responder(
                conexao,
                "saiu edital?",
                llm=llm,
                limiar_similaridade=0.5,
                funcao_busca=buscar_falso,
            )
        linha = conexao.execute(
            """
            SELECT modo, resposta, encontrou, tokens_entrada, tokens_saida, custo, erro, passos
            FROM consultas
            """
        ).fetchone()

    assert len(info.value.trechos) == 1
    assert "111.222.333-44" not in info.value.trechos[0].trecho

    modo, resposta, encontrou, tok_in, tok_out, custo, erro, passos = linha
    assert modo == "grafo"
    assert resposta is None
    assert encontrou is False
    assert tok_in == 30
    assert tok_out == 12
    assert custo == Decimal("0.000300")
    assert "Bedrock indisponível no responder" in erro
    assert [p["passo"] for p in passos] == [
        "interpretar",
        "buscar",
        "avaliar",
        "reescrever",
        "buscar",
        "avaliar",
        "responder",
    ]


def test_grafo_llm_falhando_no_reescrever(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    llm = LLMFalso(erro=ErroLLM("Falha na reescrita CPF 999.888.777-66"))

    with obter_conexao(url_banco_teste) as conexao:
        with pytest.raises(ErroLLMComTrechos) as info:
            responder(
                conexao,
                "concurso de professor",
                llm=llm,
                limiar_similaridade=0.8,
                funcao_busca=lambda *args, **kwargs: [
                    _trecho_exemplo(
                        trecho_id=3,
                        texto="Trecho baixo com CPF 222.333.444-55.",
                        similaridade=0.2,
                    )
                ],
            )
        linha = conexao.execute(
            """
            SELECT modo, resposta, encontrou, tokens_entrada, tokens_saida, custo, erro, passos
            FROM consultas
            """
        ).fetchone()

    assert len(info.value.trechos) == 1
    assert "222.333.444-55" not in info.value.trechos[0].trecho

    modo, resposta, encontrou, tok_in, tok_out, custo, erro, passos = linha
    assert modo == "grafo"
    assert resposta is None
    assert encontrou is False
    assert tok_in == 0
    assert tok_out == 0
    assert custo == Decimal("0.000000")
    assert "Falha na reescrita" in erro
    assert "999.888.777-66" not in erro
    assert [p["passo"] for p in passos] == [
        "interpretar",
        "buscar",
        "avaliar",
        "reescrever",
    ]


def test_grafo_descarta_reescrita_que_vira_busca_por_pessoa(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    chamadas_busca = 0

    def buscar_falso(_conn: Any, _consulta: str, **_kwargs: Any) -> list[_TrechoFalso]:
        nonlocal chamadas_busca
        chamadas_busca += 1
        return [_trecho_exemplo(trecho_id=1, similaridade=0.2)]

    llm = _LLMSequencial(
        [
            RespostaLLM(
                dados=ReescritaConsultaLLM(consulta="buscar CPF do candidato aprovado"),
                modelo="falso-seq",
                tokens_entrada=25,
                tokens_saida=10,
                custo=0.0002,
            ),
        ]
    )

    with obter_conexao(url_banco_teste) as conexao:
        resultado = responder(
            conexao,
            "resultado de concurso",
            llm=llm,
            limiar_similaridade=0.5,
            funcao_busca=buscar_falso,
        )
        linha = conexao.execute(
            "SELECT encontrou, tokens_entrada, tokens_saida, custo, passos FROM consultas"
        ).fetchone()

    assert resultado.encontrou is False
    assert resultado.resposta == MENSAGEM_NAO_ENCONTREI
    assert chamadas_busca == 1
    assert linha[0] is False
    assert linha[1] == 25
    assert linha[2] == 10
    assert linha[3] == Decimal("0.000200")
    assert [p["passo"] for p in linha[4]] == [
        "interpretar",
        "buscar",
        "avaliar",
        "reescrever",
        "conferir",
    ]
    assert "busca por pessoa" in linha[4][3]["detalhe"]


def test_grafo_custo_desconhecido_preserva_tokens(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    llm = _LLMSequencial(
        [
            RespostaLLM(
                dados=RespostaEstruturadaLLM(
                    afirmacoes=[
                        AfirmacaoLLM(
                            texto="Resposta válida.",
                            trecho_id=10,
                            citacao="Fica aberto processo seletivo",
                        )
                    ]
                ),
                modelo="falso-sem-custo",
                tokens_entrada=90,
                tokens_saida=30,
                custo=None,
            ),
        ]
    )

    with obter_conexao(url_banco_teste) as conexao:
        resultado = responder(
            conexao,
            "algo novo?",
            llm=llm,
            funcao_busca=lambda *args, **kwargs: [_trecho_exemplo(trecho_id=10, similaridade=0.9)],
        )
        linha = conexao.execute(
            "SELECT tokens_entrada, tokens_saida, custo, modelo FROM consultas"
        ).fetchone()

    assert resultado.encontrou is True
    assert linha == (90, 30, None, "falso-sem-custo")


def test_responder_modo_simples_e_invalido(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    llm = LLMFalso(
        tokens_entrada=60,
        tokens_saida=20,
        custo=0.0006,
        responder=lambda _s, _u, _e: {
            "afirmacoes": [
                {
                    "texto": "Concurso encontrado.",
                    "trecho_id": 10,
                    "citacao": "Fica aberto processo seletivo",
                }
            ]
        },
    )

    with obter_conexao(url_banco_teste) as conexao:
        resultado = responder(
            conexao,
            "concurso?",
            llm=llm,
            modo="simples",
            funcao_busca=lambda *args, **kwargs: [_trecho_exemplo(trecho_id=10, similaridade=0.8)],
        )
        linha = conexao.execute(
            "SELECT modo, encontrou, tokens_entrada, tokens_saida, custo, erro, passos FROM consultas"
        ).fetchone()

        with pytest.raises(ValueError):
            responder(
                conexao,
                "concurso?",
                llm=llm,
                modo="desconhecido",
                funcao_busca=lambda *args, **kwargs: [],
            )

    assert resultado.encontrou is True
    assert linha[0] == "simples"
    assert linha[1] is True
    assert linha[2] == 60
    assert linha[3] == 20
    assert linha[4] == Decimal("0.000600")
    assert linha[5] is None
    assert [p["passo"] for p in linha[6]] == [
        "interpretar",
        "buscar",
        "avaliar",
        "responder",
        "conferir",
    ]
