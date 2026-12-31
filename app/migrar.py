"""Aplicador simples de migrações SQL versionadas, idempotente e seguro contra concorrência.

Uso:
    python -m app.migrar
"""

from pathlib import Path

import psycopg

from app.db import obter_url_banco_direta

PASTA_MIGRACOES_PADRAO = Path(__file__).resolve().parent.parent / "migracoes"
# Número fixo usado no advisory lock do PostgreSQL para evitar duas migrações simultâneas.
CHAVE_BLOQUEIO_MIGRACAO = 742910384


def _garantir_tabela_controle(conexao: psycopg.Connection) -> None:
    conexao.execute(
        """
        CREATE TABLE IF NOT EXISTS migracoes_aplicadas (
            versao TEXT PRIMARY KEY,
            aplicada_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
        )
        """
    )


def aplicar_migracoes(
    database_url: str | None = None,
    pasta_migracoes: Path = PASTA_MIGRACOES_PADRAO,
) -> list[str]:
    """Aplica, em ordem, os arquivos .sql ainda não registrados no banco.

    Usa DATABASE_URL_DIRETA (sem pool) quando definida, pois pg_advisory_lock é de
    sessão; se vazia, cai em DATABASE_URL. Cada arquivo roda em sua própria transação.
    """
    url = obter_url_banco_direta(database_url)
    arquivos = sorted(pasta_migracoes.glob("*.sql"))
    aplicadas_agora: list[str] = []

    with psycopg.connect(
        url,
        autocommit=True,
        connect_timeout=5,
        prepare_threshold=None,
    ) as conexao:
        conexao.execute("SELECT pg_advisory_lock(%s)", (CHAVE_BLOQUEIO_MIGRACAO,))
        try:
            with conexao.transaction():
                _garantir_tabela_controle(conexao)

            ja_aplicadas = {
                linha[0]
                for linha in conexao.execute("SELECT versao FROM migracoes_aplicadas").fetchall()
            }

            for arquivo in arquivos:
                versao = arquivo.name
                if versao in ja_aplicadas:
                    continue

                sql = arquivo.read_text(encoding="utf-8")
                with conexao.transaction():
                    conexao.execute(sql)
                    conexao.execute(
                        "INSERT INTO migracoes_aplicadas (versao) VALUES (%s)",
                        (versao,),
                    )
                aplicadas_agora.append(versao)
        finally:
            if not conexao.closed and not conexao.broken:
                conexao.execute("SELECT pg_advisory_unlock(%s)", (CHAVE_BLOQUEIO_MIGRACAO,))

    return aplicadas_agora


def main() -> None:
    aplicadas = aplicar_migracoes()
    if aplicadas:
        print(f"Migrações aplicadas: {', '.join(aplicadas)}")
    else:
        print("Nenhuma migração pendente.")


if __name__ == "__main__":
    main()
