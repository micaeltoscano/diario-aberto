"""Preenche em lotes os embeddings dos trechos que ainda não foram indexados.

Pode ser interrompido e retomado: cada lote é salvo em sua própria transação e
trechos já indexados com o modelo atual na dimensão escolhida são ignorados.

Uso:
    python -m app.busca.indexar
    python -m app.busca.indexar --lote 16 --dimensoes 256
"""

from __future__ import annotations

import argparse
import inspect
import sys
import time
from collections.abc import Callable

import psycopg

from app.busca import embeddings
from app.config import carregar_configuracoes
from app.db import obter_conexao

_COLUNAS_EMBEDDING: dict[int, tuple[str, str]] = {
    768: ("embedding", "vector"),
    256: ("embedding_256", "halfvec(256)"),
}


def _formatar_vetor(vetor: list[float]) -> str:
    return "[" + ",".join(str(float(valor)) for valor in vetor) + "]"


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


def _chamar_gerar_documentos(
    funcao: Callable[..., list[list[float]]],
    textos: list[str],
    dimensoes: int,
) -> list[list[float]]:
    assinatura = inspect.signature(funcao)
    if "dimensoes" in assinatura.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in assinatura.parameters.values()
    ):
        return funcao(textos, dimensoes=dimensoes)
    return funcao(textos)


def _preencher_256_de_768(conn: psycopg.Connection, nome_modelo: str) -> int:
    """Reaproveita vetores 768d já gravados do mesmo modelo para preencher halfvec(256).

    Para o EmbeddingGemma 300M (Matryoshka), truncar em 256 e renormalizar em L2
    equivale a encode_document(truncate_dim=256, normalize_embeddings=True).
    """
    with conn.transaction():
        cursor = conn.execute(
            """
            UPDATE trechos
            SET embedding_256 = l2_normalize(subvector(embedding, 1, 256))::halfvec(256)
            WHERE embedding_256 IS NULL
              AND embedding IS NOT NULL
              AND modelo_embedding = %s
            """,
            (nome_modelo,),
        )
        atualizados = int(cursor.rowcount or 0)
    conn.commit()
    return atualizados


def indexar_pendentes(
    conn: psycopg.Connection,
    *,
    tamanho_lote: int = 32,
    modelo: str | None = None,
    gerar_documentos: Callable[..., list[list[float]]] | None = None,
    ao_concluir_lote: Callable[[int, int], None] | None = None,
    dimensoes: int | None = None,
    parar_em: float | None = None,
) -> int:
    """Gera e grava embeddings em lotes para trechos sem vetor ou de outro modelo.

    Usa a coluna `embedding` (vector(768)) quando `dimensoes=768` e
    `embedding_256` (halfvec(256)) quando `dimensoes=256` (gravando só ela para
    trechos novos e reaproveitando vetores 768d do mesmo modelo quando existirem).
    `parar_em` (relógio de `time.monotonic`) encerra entre um lote e outro; o que faltar fica
    sem vetor. Retorna o total de trechos atualizados nesta execução.
    """
    if tamanho_lote <= 0:
        raise ValueError("O tamanho do lote deve ser maior que zero.")

    dimensoes_alvo = _resolver_dimensoes(dimensoes)
    coluna, tipo_sql = _coluna_e_tipo(dimensoes_alvo)
    nome_modelo = modelo or embeddings.MODELO
    funcao_embeddings = gerar_documentos or embeddings.gerar_documentos
    total_atualizados = 0

    if dimensoes_alvo == 256:
        aproveitados = _preencher_256_de_768(conn, nome_modelo)
        if aproveitados > 0:
            total_atualizados += aproveitados
            if ao_concluir_lote is not None:
                ao_concluir_lote(aproveitados, total_atualizados)

    consulta_select = f"""
        SELECT id, texto
        FROM trechos
        WHERE {coluna} IS NULL
           OR modelo_embedding IS DISTINCT FROM %s
        ORDER BY id
        LIMIT %s
    """
    consulta_update = f"""
        UPDATE trechos
        SET {coluna} = %s::{tipo_sql},
            modelo_embedding = %s
        WHERE id = %s
    """

    while parar_em is None or time.monotonic() < parar_em:
        lote = conn.execute(consulta_select, (nome_modelo, tamanho_lote)).fetchall()

        if not lote:
            break

        ids = [int(linha[0]) for linha in lote]
        textos = [str(linha[1]) for linha in lote]
        vetores = _chamar_gerar_documentos(funcao_embeddings, textos, dimensoes_alvo)

        if len(vetores) != len(ids):
            raise ValueError(
                f"Quantidade de embeddings ({len(vetores)}) diferente do tamanho do lote ({len(ids)})."
            )

        for vetor in vetores:
            if len(vetor) != dimensoes_alvo:
                raise ValueError(
                    f"Embedding retornado com {len(vetor)} dimensões; o esperado é {dimensoes_alvo}."
                )

        with conn.transaction():
            with conn.cursor() as cursor:
                cursor.executemany(
                    consulta_update,
                    [
                        (_formatar_vetor(vetor), nome_modelo, trecho_id)
                        for trecho_id, vetor in zip(ids, vetores, strict=True)
                    ],
                )

        # Confirma cada lote para permitir retomar do ponto onde parou.
        conn.commit()
        total_atualizados += len(ids)

        if ao_concluir_lote is not None:
            ao_concluir_lote(len(ids), total_atualizados)

    return total_atualizados


def _ler_argumentos(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Gera embeddings em lotes para os trechos ainda não indexados."
    )
    parser.add_argument(
        "--lote",
        type=int,
        default=32,
        help="Quantidade de trechos processados por lote (padrão: 32).",
    )
    parser.add_argument(
        "--dimensoes",
        type=int,
        choices=embeddings.DIMENSOES_SUPORTADAS,
        default=None,
        help="Dimensão do embedding a preencher: 768 ou 256 (padrão: EMBEDDING_DIMENSOES).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _ler_argumentos(argv)
    if args.lote <= 0:
        print("Erro: --lote deve ser maior que zero.", file=sys.stderr)
        return 1

    dimensoes_alvo = _resolver_dimensoes(args.dimensoes)
    try:
        with obter_conexao() as conn:
            total = indexar_pendentes(
                conn,
                tamanho_lote=args.lote,
                dimensoes=dimensoes_alvo,
                ao_concluir_lote=lambda qtd, acumulado: print(
                    f"Lote concluído: {qtd} trechos (total: {acumulado})."
                ),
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

    if total == 0:
        print(
            f"Nenhum trecho pendente para o modelo '{embeddings.MODELO}' ({dimensoes_alvo}d)."
        )
    else:
        print(
            f"Indexação concluída: {total} trecho(s) atualizado(s) com "
            f"'{embeddings.MODELO}' ({dimensoes_alvo}d)."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
