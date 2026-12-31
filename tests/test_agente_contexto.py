"""Testes do contexto com vizinhos: sem duplicar, com teto de caracteres e vizinhos citáveis."""

import re
from dataclasses import dataclass
from datetime import date

from app.agente import responder
from app.agente.responder import responder_pergunta
from app.agente.vizinhos import TrechoVizinho, buscar_vizinhos, montar_contexto
from app.db import obter_conexao
from app.llm import LLMFalso
from app.migrar import aplicar_migracoes

URL = "https://oficial.exemplo.gov.br/diario-47.pdf"
TEXTOS = {
    0: "Atos da prefeitura publicados nesta edição.",
    1: "Fica aberto processo seletivo para enfermagem com 12 vagas.",
    2: "A inscrição é assegurada a pessoas com deficiência.",
    3: "Outro assunto da mesma página, sem relação com a pergunta.",
}


@dataclass
class _TrechoFalso:
    id: int
    texto: str
    similaridade: float
    municipio: str
    data: date
    pagina: int
    link: str


def _criar_pagina(conexao) -> dict[int, int]:
    """Cria um diário com uma página e quatro trechos (ordem 0 a 3). Devolve ordem -> id."""
    diario_id = conexao.execute(
        """
        INSERT INTO diarios (territorio_id, municipio, data, url, hash)
        VALUES ('2704302', 'Maceió', %s, %s, 'hash-teste')
        RETURNING id
        """,
        (date(2026, 1, 15), URL),
    ).fetchone()[0]
    pagina_id = conexao.execute(
        "INSERT INTO paginas (diario_id, numero) VALUES (%s, 47) RETURNING id",
        (diario_id,),
    ).fetchone()[0]
    ids: dict[int, int] = {}
    for ordem, texto in TEXTOS.items():
        ids[ordem] = conexao.execute(
            "INSERT INTO trechos (pagina_id, ordem, texto) VALUES (%s, %s, %s) RETURNING id",
            (pagina_id, ordem, texto),
        ).fetchone()[0]
    conexao.commit()
    return ids


def _falso(trecho_id: int, texto: str, similaridade: float = 0.9) -> _TrechoFalso:
    return _TrechoFalso(
        id=trecho_id,
        texto=texto,
        similaridade=similaridade,
        municipio="Maceió",
        data=date(2026, 1, 15),
        pagina=47,
        link=URL,
    )


def _ids_no_prompt(usuario: str) -> list[int]:
    return [int(numero) for numero in re.findall(r"\[id=(\d+)", usuario)]


def _vizinho(trecho_id: int, texto: str) -> TrechoVizinho:
    return TrechoVizinho(
        id=trecho_id,
        texto=texto,
        municipio="Maceió",
        data=date(2026, 1, 15),
        pagina=47,
        link=URL,
    )


def test_buscar_vizinhos_traz_ordem_anterior_e_posterior(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste) as conexao:
        ids = _criar_pagina(conexao)
        vizinhos = buscar_vizinhos(conexao, [ids[1], ids[3]])

    assert [v.id for v in vizinhos[ids[1]]] == [ids[0], ids[2]]
    # Trecho 3 é o último da página: só tem vizinho anterior (2).
    assert [v.id for v in vizinhos[ids[3]]] == [ids[2]]


def test_buscar_vizinhos_sem_ids_nao_consulta(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste) as conexao:
        assert buscar_vizinhos(conexao, []) == {}


def test_montar_contexto_anexa_vizinhos_sem_duplicar() -> None:
    a = _vizinho(1, "A")
    b = _vizinho(2, "B")
    vizinhos = {
        1: [_vizinho(0, "Z"), b],  # B já é escolhido: não pode repetir
        2: [a, _vizinho(3, "C")],  # A já é escolhido: não pode repetir
    }

    contexto = montar_contexto([a, b], vizinhos)

    assert [t.id for t in contexto] == [1, 2, 0, 3]


def test_teto_de_contexto_corta_os_de_menor_prioridade() -> None:
    escolhido_1 = _vizinho(1, "x" * 5000)
    escolhido_2 = _vizinho(2, "y" * 5000)
    vizinho = _vizinho(3, "z" * 3000)
    vizinhos = {1: [vizinho]}

    # 5000 + 5000 + 3000 = 13000 > 12000: o vizinho (menor prioridade) sai.
    contexto = montar_contexto([escolhido_1, escolhido_2], vizinhos, teto=12_000)
    assert [t.id for t in contexto] == [1, 2]
    assert sum(len(t.texto) for t in contexto) <= 12_000

    # Com teto menor, corta também o escolhido de menor posição (o do fim da lista).
    contexto_pequeno = montar_contexto([escolhido_1, escolhido_2], vizinhos, teto=9_000)
    assert [t.id for t in contexto_pequeno] == [1]


def test_primeiro_trecho_entra_mesmo_se_passar_do_teto() -> None:
    grande = _vizinho(1, "x" * 5000)
    contexto = montar_contexto([grande], {}, teto=100)
    assert [t.id for t in contexto] == [1]


def test_modo_simples_manda_vizinhos_ao_llm_e_cita_um_deles(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste) as conexao:
        ids = _criar_pagina(conexao)
        llm = LLMFalso(
            responder=lambda _s, _u, _e: {
                "afirmacoes": [
                    {
                        "texto": "A inscrição é assegurada a pessoas com deficiência.",
                        "trecho_id": ids[2],
                        "citacao": "A inscrição é assegurada a pessoas com deficiência",
                    }
                ]
            }
        )
        resultado = responder_pergunta(
            conexao,
            "Pessoas com deficiência podem se inscrever?",
            llm=llm,
            funcao_busca=lambda *args, **kwargs: [_falso(ids[1], TEXTOS[1])],
        )

    usuario = llm.chamadas[0][1]
    # Trecho escolhido (1) + vizinhos (0 e 2). O trecho 3 não é vizinho e fica de fora.
    assert _ids_no_prompt(usuario) == [ids[1], ids[0], ids[2]]
    assert TEXTOS[3] not in usuario

    # O vizinho citado entra como fonte; o escolhido, que não foi citado, não.
    assert resultado.encontrou is True
    assert len(resultado.fontes) == 1
    assert resultado.fontes[0].trecho == TEXTOS[2]


def test_grafo_manda_vizinhos_ao_llm(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste) as conexao:
        ids = _criar_pagina(conexao)
        llm = LLMFalso(
            responder=lambda _s, _u, _e: {
                "afirmacoes": [
                    {
                        "texto": "Há 12 vagas para enfermagem.",
                        "trecho_id": ids[1],
                        "citacao": "com 12 vagas",
                    }
                ]
            }
        )
        resultado = responder(
            conexao,
            "Há vagas para enfermagem?",
            llm=llm,
            funcao_busca=lambda *args, **kwargs: [_falso(ids[1], TEXTOS[1])],
        )
        passos = conexao.execute("SELECT passos FROM consultas").fetchone()[0]

    usuario = llm.chamadas[0][1]
    assert _ids_no_prompt(usuario) == [ids[1], ids[0], ids[2]]
    assert resultado.encontrou is True
    assert [f.trecho for f in resultado.fontes] == [TEXTOS[1]]
    responder_passo = next(p for p in passos if p["passo"] == "responder")
    assert responder_passo["detalhe"] == "resposta gerada com 3 trecho(s)"


def test_limite_de_trechos_vem_da_configuracao(monkeypatch) -> None:
    from app.agente.responder import _limite_trechos

    monkeypatch.delenv("TRECHOS_PARA_LLM", raising=False)
    assert _limite_trechos() == 8
    monkeypatch.setenv("TRECHOS_PARA_LLM", "3")
    assert _limite_trechos() == 3
