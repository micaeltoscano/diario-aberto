"""Busca híbrida padrão (vetorial exata + textual PostgreSQL via RRF) nos trechos indexados.

Não cria nem exige índice HNSW: no tamanho inicial do projeto, a busca vetorial
exata no pgvector é simples e precisa. O modo híbrido padrão (`BUSCA_MODO=hibrida`)
combina a ordem vetorial com a busca textual do PostgreSQL na coluna gerada
`texto_tsv` (índice GIN de `migracoes/007_tsvector_trechos.sql`) usando
Reciprocal Rank Fusion (RRF). O modo `vetorial` continua disponível por configuração.

Suporta vetores de 768 dimensões (`embedding vector(768)`) e 256 dimensões
(`embedding_256 halfvec(256)`), selecionados por `EMBEDDING_DIMENSOES` ou pelo
parâmetro `dimensoes`. Também aceita filtros por `territorio_ids` e `uf`.

Uso:
    python -m app.busca.buscar "edital de enfermagem"
    python -m app.busca.buscar "processo seletivo" --uf AL --data-inicio 2026-01-01 --limite 5
"""

from __future__ import annotations

import argparse
import inspect
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

import psycopg

from app.busca import embeddings
from app.config import carregar_configuracoes
from app.db import obter_conexao

MODO_VETORIAL = "vetorial"
MODO_HIBRIDA = "hibrida"
MODOS_VALIDOS = (MODO_VETORIAL, MODO_HIBRIDA)
# Constante padrão do Reciprocal Rank Fusion (Cormack et al., 2009).
RRF_K = 60

_COLUNAS_EMBEDDING: dict[int, tuple[str, str]] = {
    768: ("embedding", "vector"),
    256: ("embedding_256", "halfvec(256)"),
}


@dataclass(frozen=True)
class Trecho:
    id: int
    texto: str
    similaridade: float
    municipio: str
    data: date
    pagina: int
    link: str
    uf: str = ""


def _formatar_vetor(vetor: list[float]) -> str:
    return "[" + ",".join(str(float(valor)) for valor in vetor) + "]"


def _resolver_modo(modo: str | None) -> str:
    escolhido = modo if modo is not None else carregar_configuracoes().BUSCA_MODO
    normalizado = str(escolhido).strip().lower()
    if normalizado not in MODOS_VALIDOS:
        raise ValueError(
            f"Modo de busca inválido '{escolhido}'. Use 'vetorial' ou 'hibrida'."
        )
    return normalizado


def _resolver_dimensoes(dimensoes: int | None) -> int:
    escolhido = (
        dimensoes
        if dimensoes is not None
        else carregar_configuracoes().EMBEDDING_DIMENSOES
    )
    return embeddings.validar_dimensoes(int(escolhido))


def _coluna_e_tipo(dimensoes: int) -> tuple[str, str]:
    embeddings.validar_dimensoes(dimensoes)
    return _COLUNAS_EMBEDDING[dimensoes]


def _chamar_gerar_pergunta(
    funcao: Callable[..., list[float]],
    pergunta: str,
    dimensoes: int,
) -> list[float]:
    assinatura = inspect.signature(funcao)
    if "dimensoes" in assinatura.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in assinatura.parameters.values()
    ):
        return funcao(pergunta, dimensoes=dimensoes)
    return funcao(pergunta)


def _montar_consulta_vetorial(where: str, coluna: str, tipo_sql: str) -> str:
    return f"""
        SELECT
            t.id,
            t.texto,
            1 - (t.{coluna} <=> %(vetor)s::{tipo_sql}) AS similaridade,
            d.municipio,
            d.data,
            p.numero AS pagina,
            d.url AS link,
            COALESCE(d.uf, '') AS uf
        FROM trechos AS t
        JOIN paginas AS p ON p.id = t.pagina_id
        JOIN diarios AS d ON d.id = p.diario_id
        WHERE {where}
        ORDER BY t.{coluna} <=> %(vetor)s::{tipo_sql} ASC, t.id ASC
        LIMIT %(limite)s
    """


def _montar_consulta_hibrida(where: str, coluna: str, tipo_sql: str) -> str:
    # Converte o AND padrão de plainto_tsquery em OR (|) porque perguntas em
    # linguagem natural raramente trazem todas as palavras exatas no mesmo trecho.
    # As CTEs vetorial e textual consultam `trechos` diretamente (sem CTE
    # materializada) para permitir o uso do índice GIN em `t.texto_tsv`
    # (coluna gerada armazenada, evitando recomputar to_tsvector em ts_rank).
    return f"""
        WITH consulta_textual AS (
            SELECT NULLIF(
                replace(plainto_tsquery('portuguese', %(pergunta)s)::text, ' & ', ' | '),
                ''
            )::tsquery AS q
        ),
        vetorial AS (
            SELECT
                t.id,
                ROW_NUMBER() OVER (
                    ORDER BY t.{coluna} <=> %(vetor)s::{tipo_sql} ASC, t.id ASC
                ) AS pos_vetorial
            FROM trechos AS t
            JOIN paginas AS p ON p.id = t.pagina_id
            JOIN diarios AS d ON d.id = p.diario_id
            WHERE {where}
            ORDER BY t.{coluna} <=> %(vetor)s::{tipo_sql} ASC, t.id ASC
            LIMIT %(candidatos)s
        ),
        textual AS (
            SELECT
                t.id,
                ROW_NUMBER() OVER (
                    ORDER BY ts_rank(t.texto_tsv, c.q) DESC,
                             t.{coluna} <=> %(vetor)s::{tipo_sql} ASC,
                             t.id ASC
                ) AS pos_textual
            FROM trechos AS t
            JOIN paginas AS p ON p.id = t.pagina_id
            JOIN diarios AS d ON d.id = p.diario_id
            CROSS JOIN consulta_textual AS c
            WHERE {where}
              AND c.q IS NOT NULL
              AND t.texto_tsv @@ c.q
            ORDER BY ts_rank(t.texto_tsv, c.q) DESC,
                     t.{coluna} <=> %(vetor)s::{tipo_sql} ASC,
                     t.id ASC
            LIMIT %(candidatos)s
        ),
        fundidos AS (
            SELECT
                COALESCE(v.id, l.id) AS id,
                COALESCE(1.0 / (%(rrf_k)s + v.pos_vetorial), 0.0)
                + COALESCE(1.0 / (%(rrf_k)s + l.pos_textual), 0.0) AS pontuacao_rrf
            FROM vetorial AS v
            FULL OUTER JOIN textual AS l ON l.id = v.id
        )
        SELECT
            t.id,
            t.texto,
            1 - (t.{coluna} <=> %(vetor)s::{tipo_sql}) AS similaridade,
            d.municipio,
            d.data,
            p.numero AS pagina,
            d.url AS link,
            COALESCE(d.uf, '') AS uf
        FROM fundidos AS r
        JOIN trechos AS t ON t.id = r.id
        JOIN paginas AS p ON p.id = t.pagina_id
        JOIN diarios AS d ON d.id = p.diario_id
        ORDER BY r.pontuacao_rrf DESC, t.{coluna} <=> %(vetor)s::{tipo_sql} ASC, t.id ASC
        LIMIT %(limite)s
    """


def editais_recentes(
    conexao: psycopg.Connection,
    *,
    territorio_ids: list[str] | None = None,
    uf: str | None = None,
    data_inicio: date | None = None,
    data_fim: date | None = None,
    assunto: str = "",
    similaridade: float = 0.5,
    limite: int = 12,
) -> list[Trecho]:
    """Aberturas de concurso mais novas do lugar, só pelo índice textual.

    A busca por significado não sabe o que é recente. `similaridade` é a nota dada a estes
    trechos, que não passam pela comparação de vetores.
    """
    linhas = conexao.execute(
        """
        WITH q AS (
            SELECT to_tsquery('portuguese',
                '((concurso & público) | (processo & seletivo)) & ('
                '(inscrições & (abertura | abertas | reabertas | prorrogadas))'
                ' | (torna & pública & (abertura | realização)))') AS base,
                NULLIF(replace(plainto_tsquery('portuguese', %(assunto)s)::text, ' & ', ' | '), '')::tsquery AS alvo
        )
        SELECT t.id, t.texto, d.municipio, d.data, p.numero, d.url, COALESCE(d.uf, '')
        FROM q, trechos t
        JOIN paginas p ON p.id = t.pagina_id
        JOIN diarios d ON d.id = p.diario_id
        WHERE t.texto_tsv @@ q.base
          AND (q.alvo IS NULL OR t.texto_tsv @@ q.alvo)
          AND (%(ids)s::text[] IS NULL OR d.territorio_id = ANY(%(ids)s::text[]))
          AND (%(uf)s::text IS NULL OR d.uf = %(uf)s::text)
          AND (%(ini)s::date IS NULL OR d.data >= %(ini)s::date)
          AND (%(fim)s::date IS NULL OR d.data <= %(fim)s::date)
        ORDER BY (t.texto ~* 'torna(m|r)?\\s+p[úu]blic[ao]s?\\s.{0,120}(abertura|realiza)|reabertas|prorrogad') DESC,
                 d.data DESC, t.id
        LIMIT %(limite)s
        """,
        {
            "assunto": assunto, "ids": territorio_ids, "uf": uf, "ini": data_inicio, "fim": data_fim,
            "limite": limite,
        },
    ).fetchall()
    return [Trecho(i, str(tx), similaridade, str(m), d, int(n), str(u), str(e)) for i, tx, m, d, n, u, e in linhas]


def buscar(
    conn: psycopg.Connection,
    pergunta: str,
    data_inicio: date | None = None,
    data_fim: date | None = None,
    limite: int = 5,
    territorio_ids: list[str] | None = None,
    uf: str | None = None,
    *,
    modelo: str | None = None,
    gerar_pergunta: Callable[..., list[float]] | None = None,
    modo: str | None = None,
    dimensoes: int | None = None,
) -> list[Trecho]:
    """Busca os trechos mais relevantes para a pergunta.

    Considera apenas trechos indexados com o modelo atual e aplica filtros
    opcionais de data (inclusive nas pontas), municípios (`territorio_ids`) e
    unidade federativa (`uf`).

    No modo 'hibrida' (padrão), combina a ordem vetorial com busca textual do
    PostgreSQL (coluna `texto_tsv` + termos de `plainto_tsquery` em OR, em
    português) via Reciprocal Rank Fusion (RRF). O campo `similaridade`
    continua sendo a similaridade vetorial para que o limiar siga funcionando
    da mesma forma. No modo 'vetorial', ordena apenas pela similaridade de
    cosseno exata.
    """
    if limite <= 0:
        raise ValueError("O limite deve ser maior que zero.")

    modo_busca = _resolver_modo(modo)
    dimensoes_alvo = _resolver_dimensoes(dimensoes)
    coluna, tipo_sql = _coluna_e_tipo(dimensoes_alvo)

    ids_filtrados: list[str] | None = None
    if territorio_ids is not None:
        ids_filtrados = [str(tid).strip() for tid in territorio_ids if str(tid).strip()]
        if not ids_filtrados:
            return []

    nome_modelo = modelo or embeddings.MODELO
    funcao_pergunta = gerar_pergunta or embeddings.gerar_pergunta
    vetor = _chamar_gerar_pergunta(funcao_pergunta, pergunta, dimensoes_alvo)
    if len(vetor) != dimensoes_alvo:
        raise ValueError(
            f"O embedding da pergunta tem {len(vetor)} dimensões; o esperado é {dimensoes_alvo}."
        )
    vetor_pergunta = _formatar_vetor(vetor)

    condicoes = [
        f"t.{coluna} IS NOT NULL",
        "t.modelo_embedding = %(modelo)s",
    ]
    parametros: dict[str, object] = {
        "vetor": vetor_pergunta,
        "modelo": nome_modelo,
        "limite": limite,
    }

    if data_inicio is not None:
        condicoes.append("d.data >= %(data_inicio)s")
        parametros["data_inicio"] = data_inicio

    if data_fim is not None:
        condicoes.append("d.data <= %(data_fim)s")
        parametros["data_fim"] = data_fim

    if ids_filtrados is not None:
        condicoes.append("d.territorio_id = ANY(%(territorio_ids)s)")
        parametros["territorio_ids"] = ids_filtrados

    if uf is not None:
        uf_limpa = uf.strip().upper()
        if uf_limpa:
            condicoes.append("d.uf = %(uf)s")
            parametros["uf"] = uf_limpa

    where = " AND ".join(condicoes)
    if modo_busca == MODO_HIBRIDA:
        parametros["pergunta"] = pergunta
        parametros["candidatos"] = max(limite * 10, 50)
        parametros["rrf_k"] = RRF_K
        consulta = _montar_consulta_hibrida(where, coluna, tipo_sql)
    else:
        consulta = _montar_consulta_vetorial(where, coluna, tipo_sql)

    linhas = conn.execute(consulta, parametros).fetchall()
    return [
        Trecho(
            id=int(linha[0]),
            texto=str(linha[1]),
            similaridade=float(linha[2]),
            municipio=str(linha[3]),
            data=linha[4],
            pagina=int(linha[5]),
            link=str(linha[6]),
            uf=str(linha[7]) if linha[7] is not None else "",
        )
        for linha in linhas
    ]


def _converter_data(texto: str) -> date:
    try:
        return date.fromisoformat(texto)
    except ValueError as erro:
        raise argparse.ArgumentTypeError(
            f"Data inválida '{texto}'. Use o formato AAAA-MM-DD."
        ) from erro


def _ler_argumentos(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Busca trechos de diários oficiais por similaridade de cosseno."
    )
    parser.add_argument("pergunta", help="Pergunta ou termos de busca.")
    parser.add_argument(
        "--data-inicio",
        type=_converter_data,
        default=None,
        help="Filtra diários a partir desta data (AAAA-MM-DD).",
    )
    parser.add_argument(
        "--data-fim",
        type=_converter_data,
        default=None,
        help="Filtra diários até esta data (AAAA-MM-DD).",
    )
    parser.add_argument(
        "--territorio-id",
        dest="territorio_ids",
        action="append",
        default=None,
        help="Filtra por código IBGE do município (pode repetir).",
    )
    parser.add_argument(
        "--uf",
        default=None,
        help="Filtra pela sigla da UF (ex.: AL, PB).",
    )
    parser.add_argument(
        "--dimensoes",
        type=int,
        choices=embeddings.DIMENSOES_SUPORTADAS,
        default=None,
        help="Dimensão do embedding: 768 ou 256 (padrão: EMBEDDING_DIMENSOES).",
    )
    parser.add_argument(
        "--limite",
        type=int,
        default=5,
        help="Quantidade máxima de trechos retornados (padrão: 5).",
    )
    return parser.parse_args(argv)


def _formatar_resultado(indice: int, trecho: Trecho) -> str:
    local = f"{trecho.municipio}/{trecho.uf}" if trecho.uf else trecho.municipio
    return (
        f"[{indice}] similaridade={trecho.similaridade:.4f} | "
        f"municipio={local} | "
        f"data={trecho.data.isoformat()} | página={trecho.pagina} | "
        f"link={trecho.link}\n"
        f"{trecho.texto}"
    )


def main(argv: list[str] | None = None) -> int:
    args = _ler_argumentos(argv)
    if args.limite <= 0:
        print("Erro: --limite deve ser maior que zero.", file=sys.stderr)
        return 1

    try:
        with obter_conexao() as conn:
            resultados = buscar(
                conn,
                args.pergunta,
                data_inicio=args.data_inicio,
                data_fim=args.data_fim,
                limite=args.limite,
                territorio_ids=args.territorio_ids,
                uf=args.uf,
                dimensoes=args.dimensoes,
            )
    except embeddings.ErroAcessoModelo as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1
    except ValueError as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1
    except (psycopg.Error, OSError) as erro:
        print(f"Erro ao acessar o banco de dados: {erro}", file=sys.stderr)
        return 1

    if not resultados:
        print("Nenhum trecho encontrado para essa busca.")
        return 0

    for indice, trecho in enumerate(resultados, start=1):
        if indice > 1:
            print()
        print(_formatar_resultado(indice, trecho))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
