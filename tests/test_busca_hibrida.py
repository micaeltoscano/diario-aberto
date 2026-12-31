"""Testes da busca híbrida (vetorial HNSW + textual do PostgreSQL via RRF)."""

from __future__ import annotations

import math
from datetime import date

import pytest

from app.busca import buscar as modulo_buscar
from app.busca import embeddings
from app.config import Configuracoes
from app.db import obter_conexao
from app.migrar import aplicar_migracoes


def _vetor_unitario(
    indice: int,
    peso_secundario: float = 0.0,
    indice_secundario: int = 1,
) -> list[float]:
    vetor = [0.0] * embeddings.DIMENSOES
    vetor[indice] = 1.0
    if peso_secundario:
        vetor[indice_secundario] = peso_secundario
    norma = math.sqrt(sum(valor * valor for valor in vetor))
    return [valor / norma for valor in vetor]


def _inserir_diario_e_pagina(
    conn,
    *,
    data_diario: date,
    hash_diario: str,
    territorio_id: str = "2704302",
    municipio: str = "Maceió",
    uf: str | None = "AL",
    pagina: int = 1,
    link: str = "https://exemplo.org/diario.pdf",
) -> int:
    diario_id = conn.execute(
        """
        INSERT INTO diarios (territorio_id, municipio, uf, data, edicao, extra, url, hash, situacao)
        VALUES (%s, %s, %s, %s, '1', FALSE, %s, %s, 'processado')
        RETURNING id
        """,
        (territorio_id, municipio, uf, data_diario, link, hash_diario),
    ).fetchone()[0]
    pagina_id = conn.execute(
        """
        INSERT INTO paginas (diario_id, numero)
        VALUES (%s, %s)
        RETURNING id
        """,
        (diario_id, pagina),
    ).fetchone()[0]
    return int(pagina_id)


def _inserir_trecho(
    conn,
    *,
    pagina_id: int,
    ordem: int,
    texto: str,
    embedding_256: list[float] | None,
    modelo_embedding: str | None = embeddings.MODELO,
) -> int:
    vetor_256_sql = (
        None if embedding_256 is None else "[" + ",".join(str(v) for v in embedding_256) + "]"
    )
    trecho_id = conn.execute(
        """
        INSERT INTO trechos (pagina_id, ordem, texto, embedding_256, modelo_embedding)
        VALUES (%s, %s, %s, %s::halfvec(256), %s)
        RETURNING id
        """,
        (pagina_id, ordem, texto, vetor_256_sql, modelo_embedding),
    ).fetchone()[0]
    return int(trecho_id)


def test_config_busca_modo_padrao_normalizacao_e_validacao(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("BUSCA_MODO", raising=False)
    assert Configuracoes(_env_file=None).BUSCA_MODO == "hibrida"

    monkeypatch.setenv("BUSCA_MODO", "  VETORIAL ")
    assert Configuracoes(_env_file=None).BUSCA_MODO == "vetorial"

    with pytest.raises(Exception):
        Configuracoes(_env_file=None, BUSCA_MODO="invalido")


def test_buscar_hibrida_promove_termo_exato_e_preserva_similaridade_vetorial(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pag_fev = _inserir_diario_e_pagina(
            conn,
            data_diario=date(2026, 2, 10),
            hash_diario="h_fev",
            pagina=12,
            link="https://exemplo.org/fev.pdf",
        )
        # Tem similaridade vetorial maior (1.0), mas não cita o número exato nem o termo.
        id_so_vetorial = _inserir_trecho(
            conn,
            pagina_id=pag_fev,
            ordem=0,
            texto="Aviso geral sobre concursos municipais e cronograma.",
            embedding_256=_vetor_unitario(0),
        )
        # Tem similaridade vetorial menor (0.7071), mas bate na busca textual exata.
        id_com_termo = _inserir_trecho(
            conn,
            pagina_id=pag_fev,
            ordem=1,
            texto="Retificação do edital 42/2026 para enfermagem.",
            embedding_256=_vetor_unitario(0, peso_secundario=1.0, indice_secundario=1),
        )
        # Mesmo com termo exato, outro modelo deve ser ignorado.
        _inserir_trecho(
            conn,
            pagina_id=pag_fev,
            ordem=2,
            texto="Retificação do edital 42/2026 para enfermagem.",
            embedding_256=_vetor_unitario(0),
            modelo_embedding="outro/modelo",
        )
        # Mesmo com termo exato, trecho sem embedding deve ser ignorado.
        _inserir_trecho(
            conn,
            pagina_id=pag_fev,
            ordem=3,
            texto="Retificação do edital 42/2026 para enfermagem.",
            embedding_256=None,
            modelo_embedding=None,
        )
        conn.commit()

        monkeypatch.setattr(embeddings, "gerar_pergunta", lambda _, dimensoes=None: _vetor_unitario(0))

        # No modo vetorial, o primeiro continua sendo o de cosseno 1.0.
        res_vetorial = modulo_buscar.buscar(conn, "edital 42/2026 enfermagem", limite=5, modo="vetorial")
        assert [t.id for t in res_vetorial] == [id_so_vetorial, id_com_termo]

        # No modo híbrido, RRF promove o trecho que aparece nos dois rankings.
        res_hibrida = modulo_buscar.buscar(conn, "edital 42/2026 enfermagem", limite=5, modo="hibrida")
        assert [t.id for t in res_hibrida] == [id_com_termo, id_so_vetorial]
        # Similaridade continua sendo a vetorial (não a pontuação RRF).
        assert res_hibrida[0].similaridade == pytest.approx(1 / math.sqrt(2), abs=1e-3)
        assert res_hibrida[1].similaridade == pytest.approx(1.0, abs=1e-3)


def test_buscar_hibrida_respeita_periodo_limite_e_env_busca_modo(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pag_jan = _inserir_diario_e_pagina(conn, data_diario=date(2026, 1, 15), hash_diario="p_jan", pagina=3)
        pag_fev = _inserir_diario_e_pagina(conn, data_diario=date(2026, 2, 15), hash_diario="p_fev", pagina=7)
        pag_mar = _inserir_diario_e_pagina(conn, data_diario=date(2026, 3, 15), hash_diario="p_mar", pagina=9)

        id_jan = _inserir_trecho(
            conn,
            pagina_id=pag_jan,
            ordem=0,
            texto="Edital 99/2026 para professores.",
            embedding_256=_vetor_unitario(0, peso_secundario=1.0, indice_secundario=1),
        )
        id_fev_vet = _inserir_trecho(
            conn,
            pagina_id=pag_fev,
            ordem=0,
            texto="Comunicado sobre calendário escolar.",
            embedding_256=_vetor_unitario(0),
        )
        id_fev_txt = _inserir_trecho(
            conn,
            pagina_id=pag_fev,
            ordem=1,
            texto="Edital 99/2026 retificado para professores.",
            embedding_256=_vetor_unitario(0, peso_secundario=1.0, indice_secundario=2),
        )
        _inserir_trecho(
            conn,
            pagina_id=pag_mar,
            ordem=0,
            texto="Edital 99/2026 homologado para professores.",
            embedding_256=_vetor_unitario(0),
        )
        conn.commit()

        monkeypatch.setattr(embeddings, "gerar_pergunta", lambda _, dimensoes=None: _vetor_unitario(0))
        monkeypatch.setenv("BUSCA_MODO", "hibrida")

        so_fev = modulo_buscar.buscar(
            conn,
            "edital 99/2026 professores",
            data_inicio=date(2026, 2, 1),
            data_fim=date(2026, 2, 28),
            limite=1,
        )
        assert [t.id for t in so_fev] == [id_fev_txt]

        jan_e_fev = modulo_buscar.buscar(
            conn,
            "edital 99/2026 professores",
            data_inicio=date(2026, 1, 15),
            data_fim=date(2026, 2, 15),
            limite=5,
        )
        assert [t.id for t in jan_e_fev] in (
            [id_jan, id_fev_txt, id_fev_vet],
            [id_fev_txt, id_jan, id_fev_vet],
        )


def test_buscar_hibrida_query_vazia_e_modo_invalido(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pag = _inserir_diario_e_pagina(conn, data_diario=date(2026, 2, 10), hash_diario="q_vazia")
        id_1 = _inserir_trecho(conn, pagina_id=pag, ordem=0, texto="Primeiro.", embedding_256=_vetor_unitario(0))
        id_2 = _inserir_trecho(conn, pagina_id=pag, ordem=1, texto="Segundo.", embedding_256=_vetor_unitario(1))
        conn.commit()

        monkeypatch.setattr(embeddings, "gerar_pergunta", lambda _, dimensoes=None: _vetor_unitario(0))

        # Somente stopwords / pontuação: plainto_tsquery fica vazia e cai na ordem vetorial.
        res = modulo_buscar.buscar(conn, "de da do ???", limite=5, modo="hibrida")
        assert [t.id for t in res] == [id_1, id_2]

        with pytest.raises(ValueError, match="Modo de busca inválido"):
            modulo_buscar.buscar(conn, "concurso", modo="desconhecido")


def test_migracao_011_remove_colunas_legadas_e_cria_indices_gin_e_hnsw(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        colunas_removidas = conn.execute(
            """
            SELECT table_name, column_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND ((table_name = 'trechos' AND column_name IN ('texto_tsv', 'embedding'))
                   OR (table_name = 'paginas' AND column_name = 'texto'))
            """
        ).fetchall()
        tipo_temas = conn.execute(
            """
            SELECT udt_name
            FROM information_schema.columns
            WHERE table_schema = 'public'
              AND table_name = 'temas'
              AND column_name = 'embedding'
            """
        ).fetchone()
        indices = {
            linha[0]: linha[1].lower()
            for linha in conn.execute(
                """
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = 'public'
                  AND tablename = 'trechos'
                """
            ).fetchall()
        }

    assert colunas_removidas == []
    assert tipo_temas == ("halfvec",)
    assert "idx_trechos_texto_tsv_col" not in indices
    assert "idx_trechos_texto_tsv" in indices
    assert "using gin" in indices["idx_trechos_texto_tsv"]
    assert "to_tsvector('portuguese'::regconfig, texto)" in indices["idx_trechos_texto_tsv"]
    assert "idx_trechos_embedding_256_hnsw" in indices
    assert "using hnsw" in indices["idx_trechos_embedding_256_hnsw"]
    assert "halfvec_cosine_ops" in indices["idx_trechos_embedding_256_hnsw"]


def test_buscar_hibrida_filtra_por_territorio_ids_e_uf(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pag_al = _inserir_diario_e_pagina(
            conn,
            data_diario=date(2026, 2, 10),
            hash_diario="h_al",
            territorio_id="2704302",
            municipio="Maceió",
            uf="AL",
        )
        pag_pb = _inserir_diario_e_pagina(
            conn,
            data_diario=date(2026, 2, 10),
            hash_diario="h_pb",
            territorio_id="2507507",
            municipio="João Pessoa",
            uf="PB",
        )
        # Maceió bate perfeitamente no vetor e no texto, mas deve ser excluído pelos filtros.
        _inserir_trecho(
            conn,
            pagina_id=pag_al,
            ordem=0,
            texto="Edital 42/2026 para enfermagem em Maceió.",
            embedding_256=_vetor_unitario(0),
        )
        id_pb_vet = _inserir_trecho(
            conn,
            pagina_id=pag_pb,
            ordem=0,
            texto="Aviso geral sobre cronograma.",
            embedding_256=_vetor_unitario(0),
        )
        id_pb_txt = _inserir_trecho(
            conn,
            pagina_id=pag_pb,
            ordem=1,
            texto="Edital 42/2026 para enfermagem em João Pessoa.",
            embedding_256=_vetor_unitario(0, peso_secundario=1.0, indice_secundario=1),
        )
        conn.commit()

        monkeypatch.setattr(embeddings, "gerar_pergunta", lambda _, dimensoes=None: _vetor_unitario(0))

        por_uf = modulo_buscar.buscar(
            conn, "edital 42/2026 enfermagem", limite=5, uf="PB", modo="hibrida"
        )
        assert [t.id for t in por_uf] == [id_pb_txt, id_pb_vet]
        assert all(t.uf == "PB" for t in por_uf)

        por_terr = modulo_buscar.buscar(
            conn,
            "edital 42/2026 enfermagem",
            limite=5,
            territorio_ids=["2507507"],
            modo="hibrida",
        )
        assert [t.id for t in por_terr] == [id_pb_txt, id_pb_vet]
