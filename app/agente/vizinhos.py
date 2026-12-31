"""Monta o contexto enviado ao LLM: os trechos escolhidos e seus vizinhos na mesma página.

Vizinho é o trecho da mesma página com `ordem` uma posição antes ou depois.
"""

from dataclasses import dataclass
from datetime import date
from typing import Any

import psycopg

# Teto de caracteres somados nos textos dos trechos enviados ao LLM.
TETO_CONTEXTO_CARACTERES = 12_000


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
            p.numero AS pagina,
            d.url AS link
        FROM trechos AS v
        JOIN trechos AS t
            ON t.pagina_id = v.pagina_id
            AND t.id <> v.id
            AND t.ordem BETWEEN v.ordem - 1 AND v.ordem + 1
        JOIN paginas AS p ON p.id = t.pagina_id
        JOIN diarios AS d ON d.id = p.diario_id
        WHERE v.id = ANY(%s)
        ORDER BY v.id, t.ordem
        """,
        (ids_escolhidos,),
    ).fetchall()

    vizinhos: dict[int, list[TrechoVizinho]] = {}
    for origem_id, trecho_id, texto, municipio, data, pagina, link in linhas:
        vizinho = TrechoVizinho(
            id=trecho_id,
            texto=texto,
            municipio=municipio,
            data=data,
            pagina=pagina,
            link=link,
        )
        vizinhos.setdefault(origem_id, []).append(vizinho)
    return vizinhos


def montar_contexto(
    escolhidos: list[Any],
    vizinhos_por_id: dict[int, list[TrechoVizinho]],
    teto: int = TETO_CONTEXTO_CARACTERES,
) -> list[Any]:
    """Junta trechos escolhidos e vizinhos, sem repetir, respeitando o teto de caracteres.

    Prioridade: primeiro todos os escolhidos (na ordem de similaridade); depois os vizinhos
    de cada escolhido. Quando o teto estoura, corta os de menor prioridade, do fim da lista.
    O primeiro trecho entra sempre, mesmo que passe do teto sozinho.
    """
    candidatos: list[Any] = []
    vistos: set[int] = set()
    for trecho in escolhidos:
        if trecho.id not in vistos:
            vistos.add(trecho.id)
            candidatos.append(trecho)
    for trecho in escolhidos:
        for vizinho in vizinhos_por_id.get(trecho.id, []):
            if vizinho.id not in vistos:
                vistos.add(vizinho.id)
                candidatos.append(vizinho)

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
