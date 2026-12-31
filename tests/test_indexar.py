"""Testes de indexação em 768 e 256 dimensões (Matryoshka / halfvec(256))."""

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
        INSERT INTO paginas (diario_id, numero, texto)
        VALUES (%s, 1, 'Texto da página.')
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
    embedding_768: list[float] | None = None,
    embedding_256: list[float] | None = None,
    modelo_embedding: str | None = None,
) -> int:
    v768 = None if embedding_768 is None else "[" + ",".join(str(v) for v in embedding_768) + "]"
    v256 = None if embedding_256 is None else "[" + ",".join(str(v) for v in embedding_256) + "]"
    trecho_id = conn.execute(
        """
        INSERT INTO trechos (pagina_id, ordem, texto, embedding, embedding_256, modelo_embedding)
        VALUES (%s, %s, %s, %s::vector, %s::halfvec(256), %s)
        RETURNING id
        """,
        (pagina_id, ordem, texto, v768, v256, modelo_embedding),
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
    assert Configuracoes(_env_file=None).EMBEDDING_DIMENSOES == 768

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
            SELECT id, embedding IS NOT NULL, embedding_256 IS NOT NULL, modelo_embedding
            FROM trechos ORDER BY id
            """
        ).fetchall()
        assert estado == [
            (ids[0], False, True, embeddings.MODELO),
            (ids[1], False, True, embeddings.MODELO),
            (ids[2], False, False, None),
            (ids[3], False, False, None),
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


def test_indexar_768d_e_256d_reaproveita_768_e_mantem_colunas(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pagina_id = _inserir_pagina(conn, data_diario=date(2026, 5, 2), hash_diario="indep")
        id_so_768 = _inserir_trecho(
            conn,
            pagina_id=pagina_id,
            ordem=0,
            texto="Já tem 768",
            embedding_768=_vetor_unitario(768, 0),
            embedding_256=None,
            modelo_embedding=embeddings.MODELO,
        )
        id_so_256 = _inserir_trecho(
            conn,
            pagina_id=pagina_id,
            ordem=1,
            texto="Já tem 256",
            embedding_768=None,
            embedding_256=_vetor_unitario(256, 1),
            modelo_embedding=embeddings.MODELO,
        )
        id_novo = _inserir_trecho(
            conn,
            pagina_id=pagina_id,
            ordem=2,
            texto="Trecho novo",
            embedding_768=None,
            embedding_256=None,
            modelo_embedding=None,
        )
        conn.commit()

        # 256d reaproveita o 768 existente sem chamar o modelo e só gera para o trecho novo.
        processados_256: list[str] = []
        qtd_256 = indexar.indexar_pendentes(
            conn,
            dimensoes=256,
            gerar_documentos=lambda textos: (processados_256.extend(textos) or [_vetor_unitario(256, 2) for _ in textos]),
        )
        assert qtd_256 == 2
        assert processados_256 == ["Trecho novo"]

        # Trecho novo fica só com embedding_256 (não gera 768).
        novo_estado = conn.execute(
            "SELECT embedding IS NOT NULL, embedding_256 IS NOT NULL, modelo_embedding FROM trechos WHERE id = %s",
            (id_novo,),
        ).fetchone()
        assert novo_estado == (False, True, embeddings.MODELO)

        # 768d continua enxergando os trechos que não têm 768.
        processados_768: list[str] = []
        qtd_768 = indexar.indexar_pendentes(
            conn,
            dimensoes=768,
            gerar_documentos=lambda textos: (processados_768.extend(textos) or [_vetor_unitario(768, 3) for _ in textos]),
        )
        assert qtd_768 == 2
        assert processados_768 == ["Já tem 256", "Trecho novo"]

        linhas = conn.execute(
            "SELECT id, embedding IS NOT NULL, embedding_256 IS NOT NULL FROM trechos ORDER BY id"
        ).fetchall()
        assert linhas == [
            (id_so_768, True, True),
            (id_so_256, True, True),
            (id_novo, True, True),
        ]


def test_indexar_rejeita_dimensao_errada_do_gerador(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pagina_id = _inserir_pagina(conn, data_diario=date(2026, 5, 3), hash_diario="erro_dim")
        _inserir_trecho(conn, pagina_id=pagina_id, ordem=0, texto="Texto")
        conn.commit()

        with pytest.raises(ValueError, match="768 dimensões; o esperado é 256"):
            indexar.indexar_pendentes(
                conn,
                dimensoes=256,
                gerar_documentos=lambda textos: [_vetor_unitario(768, 0) for _ in textos],
            )


def test_cli_indexar_aceita_dimensoes_e_env(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("EMBEDDING_DIMENSOES", "256")

    with obter_conexao(url_banco_teste) as conn:
        pagina_id = _inserir_pagina(conn, data_diario=date(2026, 5, 4), hash_diario="cli_idx")
        _inserir_trecho(conn, pagina_id=pagina_id, ordem=0, texto="Texto CLI")
        conn.commit()

    monkeypatch.setattr(
        embeddings,
        "gerar_documentos",
        lambda textos, *, dimensoes=None: [_vetor_unitario(dimensoes or 768, 0) for _ in textos],
    )

    codigo = indexar.main(["--lote", "2", "--dimensoes", "256"])
    saida = capsys.readouterr()
    assert codigo == 0
    assert "256d" in saida.out
    assert "1 trecho(s)" in saida.out
