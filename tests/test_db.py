"""Testes de conexão com banco compatível com Neon/PgBouncer e DATABASE_URL_DIRETA."""

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from app import db, migrar


def test_eh_conexao_com_pool_detecta_neon_e_sslmode() -> None:
    assert db.eh_conexao_com_pool(
        "postgresql://usuario:senha@ep-exemplo-pooler.us-east-1.aws.neon.tech/neondb?sslmode=require"
    )
    assert db.eh_conexao_com_pool(
        "postgresql://usuario:senha@db.exemplo.com/diario?sslmode=require"
    )
    assert db.eh_conexao_com_pool(
        "postgresql://usuario:senha@ep-exemplo-pooler.us-east-1.aws.neon.tech/neondb"
    )
    assert not db.eh_conexao_com_pool(
        "postgresql://diario:diario@127.0.0.1:5432/diario_aberto"
    )


def test_obter_url_banco_direta_respeita_precedencia(monkeypatch: pytest.MonkeyPatch) -> None:
    url_pool = "postgresql://u:p@ep-pooler.neon.tech/db?sslmode=require"
    url_direta = "postgresql://u:p@ep.neon.tech/db?sslmode=require"
    url_arg = "postgresql://u:p@127.0.0.1:5432/outro"

    monkeypatch.setenv("DATABASE_URL", url_pool)
    monkeypatch.delenv("DATABASE_URL_DIRETA", raising=False)
    assert db.obter_url_banco_direta() == url_pool

    monkeypatch.setenv("DATABASE_URL_DIRETA", "   ")
    assert db.obter_url_banco_direta() == url_pool

    monkeypatch.setenv("DATABASE_URL_DIRETA", url_direta)
    assert db.obter_url_banco_direta() == url_direta
    assert db.obter_url_banco_direta(url_arg) == url_arg


def test_obter_conexao_desliga_prepared_statements(monkeypatch: pytest.MonkeyPatch) -> None:
    chamada: dict[str, object] = {}
    conexao_falsa = MagicMock()

    def _connect_falso(url: str, **kwargs: object) -> MagicMock:
        chamada["url"] = url
        chamada["kwargs"] = kwargs
        return conexao_falsa

    monkeypatch.setattr(db.psycopg, "connect", _connect_falso)
    url_neon = "postgresql://u:p@ep-abc-pooler.us-east-1.aws.neon.tech/db?sslmode=require"

    resultado = db.obter_conexao(url_neon, registrar_vetor=False, timeout_segundos=5)

    assert resultado is conexao_falsa
    assert chamada["url"] == url_neon
    kwargs = chamada["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["prepare_threshold"] is None
    assert kwargs["connect_timeout"] == 5


def test_obter_conexao_funciona_sem_prepared_statements_no_postgres_real(
    url_banco_teste: str,
) -> None:
    migrar.aplicar_migracoes(url_banco_teste)

    with db.obter_conexao(url_banco_teste) as conexao:
        assert conexao.prepare_threshold is None
        linha = conexao.execute("SELECT 1").fetchone()
        assert linha == (1,)


def test_aplicar_migracoes_usa_database_url_direta_quando_definida(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url_usada: dict[str, object] = {}

    class _ConexaoFalsa:
        closed = False
        broken = False

        def __enter__(self) -> "_ConexaoFalsa":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def execute(self, *_args: object, **_kwargs: object) -> MagicMock:
            cursor = MagicMock()
            cursor.fetchall.return_value = []
            return cursor

        def transaction(self) -> "_ConexaoFalsa":
            return self

    def _connect_falso(url: str, **kwargs: object) -> _ConexaoFalsa:
        url_usada["url"] = url
        url_usada["kwargs"] = kwargs
        return _ConexaoFalsa()

    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@ep-pooler.neon.tech/db?sslmode=require")
    monkeypatch.setenv("DATABASE_URL_DIRETA", "postgresql://u:p@ep-direta.neon.tech/db?sslmode=require")
    monkeypatch.setattr(migrar.psycopg, "connect", _connect_falso)

    migrar.aplicar_migracoes(pasta_migracoes=tmp_path)

    assert url_usada["url"] == "postgresql://u:p@ep-direta.neon.tech/db?sslmode=require"
    kwargs = url_usada["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["prepare_threshold"] is None
    assert kwargs["autocommit"] is True
