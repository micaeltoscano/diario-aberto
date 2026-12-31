"""Conexão com o PostgreSQL usando psycopg 3 e suporte a vetores (pgvector)."""

import os
from urllib.parse import parse_qs, urlparse

import psycopg
from pgvector.psycopg import register_vector

from app.config import carregar_configuracoes


def eh_conexao_com_pool(database_url: str) -> bool:
    """Identifica URLs típicas de pool em modo transação (ex.: Neon com -pooler/SSL)."""
    partes = urlparse(database_url)
    host = (partes.hostname or "").lower()
    if "-pooler" in host:
        return True
    sslmode = (parse_qs(partes.query).get("sslmode") or [""])[0].lower()
    return sslmode in {"require", "verify-ca", "verify-full"}


def obter_url_banco_direta(database_url: str | None = None) -> str:
    """Retorna a URL direta (sem pool) para migrações/coleta, caindo em DATABASE_URL."""
    if database_url:
        return database_url
    url_direta = os.environ.get("DATABASE_URL_DIRETA", "").strip()
    if url_direta:
        return url_direta
    return carregar_configuracoes().DATABASE_URL


def obter_conexao(
    database_url: str | None = None,
    *,
    registrar_vetor: bool = True,
    timeout_segundos: int = 3,
) -> psycopg.Connection:
    """Abre uma conexão com o banco de dados e registra o tipo vector do pgvector.

    Desliga prepared statements automáticos (prepare_threshold=None) para funcionar
    atrás do PgBouncer em modo transação (Neon) sem depender de estado de sessão.
    Passe registrar_vetor=False apenas antes de a extensão vector existir (ex.: migrações).
    """
    url = database_url or carregar_configuracoes().DATABASE_URL
    conexao = psycopg.connect(
        url,
        connect_timeout=timeout_segundos,
        prepare_threshold=None,
    )
    if registrar_vetor:
        register_vector(conexao)
    return conexao
