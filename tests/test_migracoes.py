"""Testes do aplicador de migrações e do esquema inicial."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import pytest

from app.db import obter_conexao
from app.migrar import aplicar_migracoes

PASTA_MIGRACOES = Path(__file__).resolve().parent.parent / "migracoes"


def _migracoes_esperadas() -> list[str]:
    return sorted(arquivo.name for arquivo in PASTA_MIGRACOES.glob("*.sql"))


def test_migracoes_sao_idempotentes_e_criam_esquema_parte_1(url_banco_teste: str) -> None:
    esperadas = _migracoes_esperadas()
    primeira = aplicar_migracoes(url_banco_teste)
    segunda = aplicar_migracoes(url_banco_teste)

    assert primeira == esperadas
    assert segunda == []

    with obter_conexao(url_banco_teste) as conexao:
        versoes = [
            linha[0]
            for linha in conexao.execute(
                "SELECT versao FROM migracoes_aplicadas ORDER BY versao"
            ).fetchall()
        ]
        assert versoes == esperadas

        extensao = conexao.execute(
            "SELECT extname FROM pg_extension WHERE extname = 'vector'"
        ).fetchone()
        assert extensao == ("vector",)

        tabelas = {
            linha[0]
            for linha in conexao.execute(
                """
                SELECT tablename
                FROM pg_tables
                WHERE schemaname = 'public'
                """
            ).fetchall()
        }
        assert {
            "diarios",
            "paginas",
            "trechos",
            "consultas",
            "municipios",
            "pedidos_municipio",
            "migracoes_aplicadas",
            "uso_limite_ip",
        }.issubset(tabelas)


def test_restricoes_unicas_e_tipo_vector(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conexao:
        diario_id = conexao.execute(
            """
            INSERT INTO diarios (territorio_id, municipio, data, edicao, extra, url, hash, situacao)
            VALUES ('2704302', 'Maceió', '2026-01-15', '1', FALSE, 'https://exemplo.org/d.pdf', 'abc123', 'processado')
            RETURNING id
            """
        ).fetchone()[0]

        with pytest.raises(psycopg.errors.UniqueViolation):
            with conexao.transaction():
                conexao.execute(
                    """
                    INSERT INTO diarios (territorio_id, municipio, data, edicao, extra, url, hash, situacao)
                    VALUES ('2704302', 'Maceió', '2026-01-15', '1', FALSE, 'https://exemplo.org/d.pdf', 'abc123', 'processado')
                    """
                )

        pagina_id = conexao.execute(
            """
            INSERT INTO paginas (diario_id, numero)
            VALUES (%s, 1)
            RETURNING id
            """,
            (diario_id,),
        ).fetchone()[0]

        with pytest.raises(psycopg.errors.UniqueViolation):
            with conexao.transaction():
                conexao.execute(
                    """
                    INSERT INTO paginas (diario_id, numero)
                    VALUES (%s, 1)
                    """,
                    (diario_id,),
                )

        vetor = [0.0] * 256
        vetor[0] = 0.25
        conexao.execute(
            """
            INSERT INTO trechos (pagina_id, ordem, texto, embedding_256, modelo_embedding)
            VALUES (%s, 0, 'Trecho de exemplo.', %s::halfvec(256), 'teste')
            """,
            (pagina_id, vetor),
        )

        embedding_lido = conexao.execute(
            "SELECT embedding_256 FROM trechos WHERE pagina_id = %s AND ordem = 0",
            (pagina_id,),
        ).fetchone()[0]
        assert embedding_lido.dimensions() == 256
        assert embedding_lido.to_list()[0] == pytest.approx(0.25)

        colunas_removidas = conexao.execute(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND ((table_name = 'trechos' AND column_name IN ('embedding', 'texto_tsv'))
                   OR (table_name = 'paginas' AND column_name = 'texto'))
            """
        ).fetchall()
        assert colunas_removidas == []

        with pytest.raises(psycopg.errors.UniqueViolation):
            with conexao.transaction():
                conexao.execute(
                    """
                    INSERT INTO trechos (pagina_id, ordem, texto)
                    VALUES (%s, 0, 'Trecho duplicado.')
                    """,
                    (pagina_id,),
                )


def test_migracoes_suportam_execucao_concorrente(url_banco_teste: str) -> None:
    esperadas = _migracoes_esperadas()
    with ThreadPoolExecutor(max_workers=2) as executor:
        resultados = list(
            executor.map(lambda _: aplicar_migracoes(url_banco_teste), range(2))
        )

    assert sorted(resultados) == [[], esperadas]


def test_migracao_008_preenche_maceio_e_cria_indices(url_banco_teste: str) -> None:
    pasta_tmp = PASTA_MIGRACOES
    aplicar_migracoes(url_banco_teste, pasta_migracoes=pasta_tmp)

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        colunas = {
            linha[0]
            for linha in conexao.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_name = 'diarios'
                """
            ).fetchall()
        }
        assert {"uf", "fonte"}.issubset(colunas)

        indices = {
            linha[0]
            for linha in conexao.execute(
                """
                SELECT indexname
                FROM pg_indexes
                WHERE tablename = 'diarios'
                """
            ).fetchall()
        }
        assert {
            "idx_diarios_territorio_data",
            "idx_diarios_uf_data",
            "idx_diarios_data",
        }.issubset(indices)

        # Insere uma linha legada de Maceió sem uf/fonte e reaplica apenas o SQL da 008.
        conexao.execute(
            """
            INSERT INTO diarios (territorio_id, municipio, data, url, hash, situacao)
            VALUES ('2704302', 'Maceió', '2026-02-01', 'https://exemplo.org/m.pdf', 'h1', 'processado')
            """
        )
        sql_008 = (PASTA_MIGRACOES / "008_brasil.sql").read_text(encoding="utf-8")
        conexao.execute(sql_008)
        linha = conexao.execute(
            "SELECT uf, fonte FROM diarios WHERE hash = 'h1'"
        ).fetchone()
        assert linha == ("AL", "querido_diario")
