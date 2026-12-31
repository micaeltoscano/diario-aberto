"""Fixtures compartilhadas dos testes pytest usando um banco separado do de desenvolvimento."""

import os
from collections.abc import Iterator
from urllib.parse import urlparse, urlunparse

import psycopg
import pytest
from psycopg import sql

from app.config import carregar_configuracoes


def _substituir_nome_banco(url: str, novo_banco: str) -> str:
    partes = urlparse(url)
    return urlunparse(partes._replace(path=f"/{novo_banco}"))


def _extrair_nome_banco(url: str) -> str:
    return urlparse(url).path.lstrip("/")


@pytest.fixture
def url_banco_teste() -> Iterator[str]:
    """Cria um banco exclusivo para cada teste e o remove ao final."""
    url_dev = carregar_configuracoes().DATABASE_URL
    banco_dev = _extrair_nome_banco(url_dev)

    url_teste = os.getenv("TEST_DATABASE_URL") or _substituir_nome_banco(
        url_dev, f"{banco_dev}_teste"
    )
    banco_teste = _extrair_nome_banco(url_teste)

    if not banco_teste or banco_teste == banco_dev:
        raise RuntimeError(
            "Os testes devem usar um banco separado do banco de desenvolvimento."
        )

    url_admin = _substituir_nome_banco(url_teste, "postgres")

    with psycopg.connect(url_admin, autocommit=True, connect_timeout=5) as conexao:
        conexao.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(banco_teste)
            )
        )
        conexao.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(banco_teste)))

    try:
        yield url_teste
    finally:
        with psycopg.connect(url_admin, autocommit=True, connect_timeout=5) as conexao:
            conexao.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(banco_teste)
                )
            )
