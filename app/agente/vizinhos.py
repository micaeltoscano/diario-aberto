"""Monta o contexto enviado ao LLM: os trechos escolhidos e seus vizinhos.

Vizinho é o trecho logo antes ou logo depois no mesmo diário, mesmo que mude de página: a
resposta às vezes continua na página seguinte.
"""

from dataclasses import dataclass
from datetime import date
from typing import Any

import psycopg

# Teto de caracteres somados nos textos dos trechos enviados ao LLM.
TETO_CONTEXTO_CARACTERES = 20_000
# Os vizinhos dos melhores trechos valem mais que os últimos escolhidos.
TRECHOS_COM_PRIORIDADE = 3


@dataclass(frozen=True)
class TrechoVizinho:
    """Trecho anexado como contexto. Vizinhos não têm nota de busca, por isso similaridade é 0."""

    id: int
    texto: str
    municipio: str
    data: date
    pagina: int
    link: str
    similaridade: float = 0.0
    uf: str = ""


def buscar_vizinhos(
    conexao: psycopg.Connection,
    ids_escolhidos: list[int],
) -> dict[int, list[TrechoVizinho]]:
    """Devolve, para cada trecho escolhido, os trechos vizinhos (ordem anterior e posterior)."""
    if not ids_escolhidos:
        return {}

    linhas = conexao.execute(
        """
        SELECT
            v.id AS origem_id,
            t.id,
            t.texto,
            d.municipio,
            d.data,
            t.numero AS pagina,
            d.url AS link,
            COALESCE(d.uf, '')
        FROM trechos AS v
        JOIN paginas AS pv ON pv.id = v.pagina_id
        CROSS JOIN LATERAL (
            (SELECT t2.id, t2.texto, t2.ordem, p2.numero, p2.diario_id
             FROM trechos t2 JOIN paginas p2 ON p2.id = t2.pagina_id
             WHERE p2.diario_id = pv.diario_id AND p2.numero BETWEEN pv.numero AND pv.numero + 1
               AND (p2.numero, t2.ordem) > (pv.numero, v.ordem)
             ORDER BY p2.numero, t2.ordem LIMIT 1)
            UNION ALL
            (SELECT t2.id, t2.texto, t2.ordem, p2.numero, p2.diario_id
             FROM trechos t2 JOIN paginas p2 ON p2.id = t2.pagina_id
             WHERE p2.diario_id = pv.diario_id AND p2.numero BETWEEN pv.numero - 1 AND pv.numero
               AND (p2.numero, t2.ordem) < (pv.numero, v.ordem)
             ORDER BY p2.numero DESC, t2.ordem DESC LIMIT 1)
        ) AS t
        JOIN diarios AS d ON d.id = t.diario_id
        WHERE v.id = ANY(%s)
        ORDER BY v.id, t.numero DESC, t.ordem DESC
        """,
        (ids_escolhidos,),
    ).fetchall()

    vizinhos: dict[int, list[TrechoVizinho]] = {}
    for origem_id, trecho_id, texto, municipio, data, pagina, link, uf in linhas:
        vizinho = TrechoVizinho(
            id=trecho_id,
            texto=texto,
            municipio=municipio,
            data=data,
            pagina=pagina,
            link=link,
            uf=uf,
        )
        vizinhos.setdefault(origem_id, []).append(vizinho)
    return vizinhos


def montar_contexto(
    escolhidos: list[Any],
    vizinhos_por_id: dict[int, list[TrechoVizinho]],
    teto: int = TETO_CONTEXTO_CARACTERES,
) -> list[Any]:
    """Junta trechos escolhidos e vizinhos, sem repetir, respeitando o teto de caracteres.

    Prioridade: os três melhores e seus vizinhos; depois os outros escolhidos; por fim os
    vizinhos deles. Quando o teto estoura, corta os de menor prioridade, do fim da lista.
    O primeiro trecho entra sempre, mesmo que passe do teto sozinho.
    """
    candidatos: list[Any] = []
    vistos: set[int] = set()

    def incluir(trechos: list[Any]) -> None:
        for t in trechos:
            if t.id not in vistos:
                vistos.add(t.id)
                candidatos.append(t)

    melhores = escolhidos[:TRECHOS_COM_PRIORIDADE]
    incluir(melhores)
    for trecho in melhores:
        incluir(vizinhos_por_id.get(trecho.id, []))
    incluir(escolhidos)
    for trecho in escolhidos:
        incluir(vizinhos_por_id.get(trecho.id, []))

    contexto: list[Any] = []
    total = 0
    for item in candidatos:
        tamanho = len(item.texto)
        if contexto and total + tamanho > teto:
            break
        contexto.append(item)
        total += tamanho
    return contexto


def montar_contexto_com_vizinhos(
    conexao: psycopg.Connection,
    escolhidos: list[Any],
    teto: int = TETO_CONTEXTO_CARACTERES,
) -> list[Any]:
    """Busca os vizinhos no banco e devolve o contexto final para o LLM."""
    vizinhos = buscar_vizinhos(conexao, [t.id for t in escolhidos])
    return montar_contexto(escolhidos, vizinhos, teto)
