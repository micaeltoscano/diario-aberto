"""Cadastro, listagem, desativação e embeddings dos temas de alerta."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

import psycopg
from psycopg import errors as pg_errors

from app.busca import embeddings

_PADRAO_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass(frozen=True)
class Tema:
    id: int
    email: str
    descricao: str
    ativo: bool
    modelo_embedding: str | None
    criado_em: datetime
    desativado_em: datetime | None


def _formatar_vetor(vetor: list[float]) -> str:
    return "[" + ",".join(str(float(valor)) for valor in vetor) + "]"


def _normalizar_email(email: str) -> str:
    limpo = email.strip().lower()
    if not _PADRAO_EMAIL.match(limpo):
        raise ValueError(f"E-mail inválido: {email!r}.")
    return limpo


def _normalizar_descricao(descricao: str) -> str:
    limpa = " ".join(descricao.split())
    if not limpa:
        raise ValueError("A descrição do tema não pode ficar vazia.")
    return limpa


def _linha_para_tema(linha: tuple) -> Tema:
    return Tema(
        id=int(linha[0]),
        email=str(linha[1]),
        descricao=str(linha[2]),
        ativo=bool(linha[3]),
        modelo_embedding=str(linha[4]) if linha[4] is not None else None,
        criado_em=linha[5],
        desativado_em=linha[6],
    )


def cadastrar_tema(
    conn: psycopg.Connection,
    email: str,
    descricao: str,
    *,
    modelo: str | None = None,
    gerar_embedding: Callable[[str], list[float]] | None = None,
    calcular_embedding: bool = True,
) -> Tema:
    """Cadastra um novo tema ativo e, por padrão, já calcula seu embedding de consulta.

    Usa encode_query (embeddings.gerar_pergunta) porque o tema é comparado contra
    trechos indexados com encode_document.
    """
    email_limpo = _normalizar_email(email)
    descricao_limpa = _normalizar_descricao(descricao)

    vetor_sql: str | None = None
    nome_modelo: str | None = None

    if calcular_embedding:
        nome_modelo = modelo or embeddings.MODELO
        funcao = gerar_embedding or embeddings.gerar_pergunta
        vetor_sql = _formatar_vetor(funcao(descricao_limpa))

    try:
        with conn.transaction():
            linha = conn.execute(
                """
                INSERT INTO temas (email, descricao, embedding, modelo_embedding, ativo)
                VALUES (%s, %s, %s::halfvec(256), %s, TRUE)
                RETURNING id, email, descricao, ativo, modelo_embedding, criado_em, desativado_em
                """,
                (email_limpo, descricao_limpa, vetor_sql, nome_modelo),
            ).fetchone()
    except pg_errors.UniqueViolation as erro:
        raise ValueError("Já existe um tema ativo com esse e-mail e descrição.") from erro

    conn.commit()
    return _linha_para_tema(linha)


def listar_temas(
    conn: psycopg.Connection,
    *,
    apenas_ativos: bool = True,
) -> list[Tema]:
    """Lista os temas cadastrados, ordenados por id."""
    if apenas_ativos:
        linhas = conn.execute(
            """
            SELECT id, email, descricao, ativo, modelo_embedding, criado_em, desativado_em
            FROM temas
            WHERE ativo = TRUE
            ORDER BY id
            """
        ).fetchall()
    else:
        linhas = conn.execute(
            """
            SELECT id, email, descricao, ativo, modelo_embedding, criado_em, desativado_em
            FROM temas
            ORDER BY id
            """
        ).fetchall()

    return [_linha_para_tema(linha) for linha in linhas]


def desativar_tema(conn: psycopg.Connection, tema_id: int) -> bool:
    """Desativa um tema existente (idempotente). Retorna False se o id não existir."""
    with conn.transaction():
        linha = conn.execute(
            """
            UPDATE temas
            SET ativo = FALSE,
                desativado_em = COALESCE(desativado_em, NOW())
            WHERE id = %s
            RETURNING id
            """,
            (tema_id,),
        ).fetchone()

    conn.commit()
    return linha is not None


def garantir_embeddings_temas(
    conn: psycopg.Connection,
    *,
    modelo: str | None = None,
    gerar_embedding: Callable[[str], list[float]] | None = None,
) -> int:
    """Preenche embeddings de temas ativos sem vetor ou indexados com outro modelo."""
    nome_modelo = modelo or embeddings.MODELO
    funcao = gerar_embedding or embeddings.gerar_pergunta

    pendentes = conn.execute(
        """
        SELECT id, descricao
        FROM temas
        WHERE ativo = TRUE
          AND (embedding IS NULL OR modelo_embedding IS DISTINCT FROM %s)
        ORDER BY id
        """,
        (nome_modelo,),
    ).fetchall()

    if not pendentes:
        return 0

    atualizados = 0
    for tema_id, descricao in pendentes:
        vetor_sql = _formatar_vetor(funcao(str(descricao)))
        with conn.transaction():
            conn.execute(
                """
                UPDATE temas
                SET embedding = %s::halfvec(256),
                    modelo_embedding = %s
                WHERE id = %s
                """,
                (vetor_sql, nome_modelo, int(tema_id)),
            )
        conn.commit()
        atualizados += 1

    return atualizados
