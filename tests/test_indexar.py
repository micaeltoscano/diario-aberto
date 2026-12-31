"""Testes de indexação em 256 dimensões (Matryoshka / halfvec(256))."""

from __future__ import annotations

import math
from datetime import date

import pytest

from app.busca import embeddings, indexar
from app.config import Configuracoes
from app.db import obter_conexao
from app.migrar import aplicar_migracoes


def _vetor_unitario(dimensoes: int, indice: int = 0) -> list[float]:
    vetor = [0.0] * dimensoes
    vetor[indice] = 1.0
    norma = math.sqrt(sum(v * v for v in vetor))
    return [v / norma for v in vetor]


def _inserir_pagina(conn, *, data_diario: date, hash_diario: str) -> int:
    diario_id = conn.execute(
        """
        INSERT INTO diarios (territorio_id, municipio, uf, fonte, data, edicao, extra, url, hash, situacao)
        VALUES ('2704302', 'Maceió', 'AL', 'querido_diario', %s, '1', FALSE, 'https://exemplo.org/d.pdf', %s, 'processado')
        RETURNING id
        """,
        (data_diario, hash_diario),
    ).fetchone()[0]
    pagina_id = conn.execute(
        """
        INSERT INTO paginas (diario_id, numero)
        VALUES (%s, 1)
        RETURNING id
        """,
        (diario_id,),
    ).fetchone()[0]
    return int(pagina_id)


def _inserir_trecho(
    conn,
    *,
    pagina_id: int,
    ordem: int,
    texto: str,
    embedding_256: list[float] | None = None,
    modelo_embedding: str | None = None,
) -> int:
    v256 = None if embedding_256 is None else "[" + ",".join(str(v) for v in embedding_256) + "]"
    trecho_id = conn.execute(
        """
        INSERT INTO trechos (pagina_id, ordem, texto, embedding_256, modelo_embedding)
        VALUES (%s, %s, %s, %s::halfvec(256), %s)
        RETURNING id
        """,
        (pagina_id, ordem, texto, v256, modelo_embedding),
    ).fetchone()[0]
    return int(trecho_id)


def test_config_embedding_dimensoes_validacao(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("EMBEDDING_DIMENSOES", raising=False)
    monkeypatch.delenv("LIMIAR_SIMILARIDADE", raising=False)
    padrao = Configuracoes(_env_file=None)
    assert padrao.EMBEDDING_DIMENSOES == 256
    assert padrao.LIMIAR_SIMILARIDADE == pytest.approx(0.63)

    monkeypatch.setenv("EMBEDDING_DIMENSOES", "256")
    assert Configuracoes(_env_file=None).EMBEDDING_DIMENSOES == 256

    monkeypatch.setenv("EMBEDDING_DIMENSOES", "768")
    with pytest.raises(Exception, match="768 não é mais suportado"):
        Configuracoes(_env_file=None)

    with pytest.raises(Exception):
        Configuracoes(_env_file=None, EMBEDDING_DIMENSOES=512)


def test_indexar_256d_grava_halfvec_e_retoma(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pagina_id = _inserir_pagina(conn, data_diario=date(2026, 5, 1), hash_diario="idx256")
        ids = [
            _inserir_trecho(conn, pagina_id=pagina_id, ordem=i, texto=f"Trecho {i}")
            for i in range(4)
        ]
        conn.commit()

        chamadas: list[tuple[list[str], int | None]] = []

        def fake_com_falha(textos: list[str], *, dimensoes: int | None = None) -> list[list[float]]:
            chamadas.append((list(textos), dimensoes))
            if len(chamadas) == 2:
                raise RuntimeError("falha simulada no segundo lote")
            return [_vetor_unitario(256, i) for i in range(len(textos))]

        with pytest.raises(RuntimeError, match="falha simulada"):
            indexar.indexar_pendentes(
                conn,
                tamanho_lote=2,
                dimensoes=256,
                gerar_documentos=fake_com_falha,
            )

        assert chamadas[0] == (["Trecho 0", "Trecho 1"], 256)
        estado = conn.execute(
            """
            SELECT id, embedding_256 IS NOT NULL, modelo_embedding
            FROM trechos ORDER BY id
            """
        ).fetchall()
        assert estado == [
            (ids[0], True, embeddings.MODELO),
            (ids[1], True, embeddings.MODELO),
            (ids[2], False, None),
            (ids[3], False, None),
        ]

        atualizados = indexar.indexar_pendentes(
            conn,
            tamanho_lote=2,
            dimensoes=256,
            gerar_documentos=lambda textos, dimensoes=None: [_vetor_unitario(256, 0) for _ in textos],
        )
        assert atualizados == 2

        repeticao = indexar.indexar_pendentes(
            conn,
            tamanho_lote=2,
            dimensoes=256,
            gerar_documentos=lambda _: pytest.fail("Não deveria reprocessar em 256d"),
        )
        assert repeticao == 0


def test_indexar_rejeita_768d_e_dimensao_errada_do_gerador(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pagina_id = _inserir_pagina(conn, data_diario=date(2026, 5, 3), hash_diario="erro_dim")
        _inserir_trecho(conn, pagina_id=pagina_id, ordem=0, texto="Texto")
        conn.commit()

        with pytest.raises(ValueError, match="768 não é mais suportada"):
            indexar.indexar_pendentes(
                conn,
                dimensoes=768,
                gerar_documentos=lambda textos: [_vetor_unitario(768, 0) for _ in textos],
            )

        with pytest.raises(ValueError, match="768 dimensões; o esperado é 256"):
            indexar.indexar_pendentes(
                conn,
                dimensoes=256,
                gerar_documentos=lambda textos: [_vetor_unitario(768, 0) for _ in textos],
            )


def test_cli_indexar_aceita_256_e_rejeita_768(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("EMBEDDING_DIMENSOES", "256")

    codigo_768 = indexar.main(["--lote", "2", "--dimensoes", "768"])
    saida_768 = capsys.readouterr()
    assert codigo_768 == 1
    assert "768" in saida_768.err
    assert "256" in saida_768.err

    with obter_conexao(url_banco_teste) as conn:
        pagina_id = _inserir_pagina(conn, data_diario=date(2026, 5, 4), hash_diario="cli_idx")
        _inserir_trecho(conn, pagina_id=pagina_id, ordem=0, texto="Texto CLI")
        conn.commit()

    monkeypatch.setattr(
        embeddings,
        "gerar_documentos",
        lambda textos, *, dimensoes=None: [_vetor_unitario(dimensoes or 256, 0) for _ in textos],
    )

    codigo = indexar.main(["--lote", "2", "--dimensoes", "256"])
    saida = capsys.readouterr()
    assert codigo == 0
    assert "256d" in saida.out
    assert "1 trecho(s)" in saida.out
