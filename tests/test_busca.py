"""Testes de embeddings (com modelo falso), indexação retomável e busca exata no pgvector."""

from __future__ import annotations

import math
from datetime import date

import pytest

from app.busca import buscar as modulo_buscar
from app.busca import embeddings, indexar
from app.db import obter_conexao
from app.migrar import aplicar_migracoes


def _vetor_unitario(indice: int, peso_secundario: float = 0.0, indice_secundario: int = 1) -> list[float]:
    """Cria um vetor de 256 dimensões normalizado para testes determinísticos de cosseno."""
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
    uf: str | None = None,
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
    embedding: list[float] | None = None,
    embedding_256: list[float] | None = None,
    modelo_embedding: str | None = None,
) -> int:
    vetor_256 = embedding_256 if embedding_256 is not None else embedding
    vetor_256_sql = None if vetor_256 is None else "[" + ",".join(str(v) for v in vetor_256) + "]"
    trecho_id = conn.execute(
        """
        INSERT INTO trechos (pagina_id, ordem, texto, embedding_256, modelo_embedding)
        VALUES (%s, %s, %s, %s::halfvec(256), %s)
        RETURNING id
        """,
        (pagina_id, ordem, texto, vetor_256_sql, modelo_embedding),
    ).fetchone()[0]
    return int(trecho_id)


def test_indexar_preenche_em_lotes_grava_modelo_e_retoma(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pagina_id = _inserir_diario_e_pagina(conn, data_diario=date(2026, 2, 10), hash_diario="h1")
        ids = [
            _inserir_trecho(conn, pagina_id=pagina_id, ordem=i, texto=f"Trecho {i}")
            for i in range(5)
        ]
        conn.commit()

        chamadas_primeira: list[list[str]] = []

        def fake_com_falha(textos: list[str]) -> list[list[float]]:
            chamadas_primeira.append(textos)
            if len(chamadas_primeira) == 2:
                raise RuntimeError("falha simulada no segundo lote")
            return [_vetor_unitario(i) for i in range(len(textos))]

        with pytest.raises(RuntimeError, match="falha simulada"):
            indexar.indexar_pendentes(
                conn,
                tamanho_lote=2,
                dimensoes=256,
                gerar_documentos=fake_com_falha,
            )

        # Primeiro lote já ficou salvo no banco; os demais seguem pendentes.
        salvos = conn.execute(
            "SELECT id, embedding_256 IS NOT NULL, modelo_embedding FROM trechos ORDER BY id"
        ).fetchall()
        assert salvos[:2] == [
            (ids[0], True, embeddings.MODELO),
            (ids[1], True, embeddings.MODELO),
        ]
        assert salvos[2:] == [
            (ids[2], False, None),
            (ids[3], False, None),
            (ids[4], False, None),
        ]

        chamadas_retomada: list[list[str]] = []

        def fake_ok(textos: list[str]) -> list[list[float]]:
            chamadas_retomada.append(textos)
            return [_vetor_unitario(0) for _ in textos]

        atualizados = indexar.indexar_pendentes(
            conn,
            tamanho_lote=2,
            dimensoes=256,
            gerar_documentos=fake_ok,
        )
        assert atualizados == 3
        assert chamadas_retomada == [["Trecho 2", "Trecho 3"], ["Trecho 4"]]

        # Rodar novamente não reprocessa nada.
        segunda_execucao = indexar.indexar_pendentes(
            conn,
            tamanho_lote=2,
            dimensoes=256,
            gerar_documentos=lambda _: pytest.fail("Não deveria chamar embeddings novamente"),
        )
        assert segunda_execucao == 0


def test_indexar_recalcula_trechos_de_modelo_antigo(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pagina_id = _inserir_diario_e_pagina(conn, data_diario=date(2026, 2, 11), hash_diario="h2")
        antigo_id = _inserir_trecho(
            conn,
            pagina_id=pagina_id,
            ordem=0,
            texto="Trecho modelo antigo",
            embedding=_vetor_unitario(3),
            modelo_embedding="modelo-antigo",
        )
        atual_id = _inserir_trecho(
            conn,
            pagina_id=pagina_id,
            ordem=1,
            texto="Trecho modelo atual",
            embedding=_vetor_unitario(0),
            modelo_embedding=embeddings.MODELO,
        )
        conn.commit()

        processados: list[str] = []

        def fake_docs(textos: list[str]) -> list[list[float]]:
            processados.extend(textos)
            return [_vetor_unitario(0) for _ in textos]

        total = indexar.indexar_pendentes(conn, tamanho_lote=10, dimensoes=256, gerar_documentos=fake_docs)
        assert total == 1
        assert processados == ["Trecho modelo antigo"]

        modelos = dict(
            conn.execute("SELECT id, modelo_embedding FROM trechos").fetchall()
        )
        assert modelos == {
            antigo_id: embeddings.MODELO,
            atual_id: embeddings.MODELO,
        }


def test_buscar_ordena_por_cosseno_filtra_datas_modelo_e_limite(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pag_jan = _inserir_diario_e_pagina(
            conn,
            data_diario=date(2026, 1, 10),
            hash_diario="jan",
            pagina=12,
            link="https://exemplo.org/jan.pdf",
        )
        pag_fev = _inserir_diario_e_pagina(
            conn,
            data_diario=date(2026, 2, 15),
            hash_diario="fev",
            pagina=47,
            link="https://exemplo.org/fev.pdf",
        )
        pag_mar = _inserir_diario_e_pagina(
            conn,
            data_diario=date(2026, 3, 20),
            hash_diario="mar",
            pagina=8,
            link="https://exemplo.org/mar.pdf",
        )

        # Pergunta apontará para eixo 0.
        id_perfeito = _inserir_trecho(
            conn,
            pagina_id=pag_fev,
            ordem=0,
            texto="Edital de enfermagem com 12 vagas.",
            embedding=_vetor_unitario(0),
            modelo_embedding=embeddings.MODELO,
        )
        id_medio = _inserir_trecho(
            conn,
            pagina_id=pag_jan,
            ordem=0,
            texto="Processo seletivo para saúde.",
            embedding=_vetor_unitario(0, peso_secundario=1.0, indice_secundario=1),
            modelo_embedding=embeddings.MODELO,
        )
        id_baixo = _inserir_trecho(
            conn,
            pagina_id=pag_mar,
            ordem=0,
            texto="Licitação de merenda escolar.",
            embedding=_vetor_unitario(1),
            modelo_embedding=embeddings.MODELO,
        )
        # Deve ser ignorado por ser de outro modelo mesmo com similaridade 1.0.
        _inserir_trecho(
            conn,
            pagina_id=pag_fev,
            ordem=1,
            texto="Trecho de modelo diferente.",
            embedding=_vetor_unitario(0),
            modelo_embedding="outro/modelo",
        )
        # Deve ser ignorado por não ter embedding.
        _inserir_trecho(
            conn,
            pagina_id=pag_fev,
            ordem=2,
            texto="Trecho sem embedding.",
            embedding=None,
            modelo_embedding=None,
        )
        conn.commit()

        monkeypatch.setattr(embeddings, "gerar_pergunta", lambda _: _vetor_unitario(0))

        # Ordem por similaridade de cosseno + exclusão de outro modelo e nulos.
        todos = modulo_buscar.buscar(conn, "enfermagem", limite=10, dimensoes=256)
        assert [t.id for t in todos] == [id_perfeito, id_medio, id_baixo]
        assert todos[0].similaridade == pytest.approx(1.0, abs=1e-3)
        assert todos[1].similaridade == pytest.approx(1 / math.sqrt(2), abs=1e-3)
        assert todos[2].similaridade == pytest.approx(0.0, abs=1e-3)
        assert todos[0] == modulo_buscar.Trecho(
            id=id_perfeito,
            texto="Edital de enfermagem com 12 vagas.",
            similaridade=todos[0].similaridade,
            municipio="Maceió",
            data=date(2026, 2, 15),
            pagina=47,
            link="https://exemplo.org/fev.pdf",
            uf="",
        )

        # Limite.
        limitado = modulo_buscar.buscar(conn, "enfermagem", limite=2, dimensoes=256)
        assert [t.id for t in limitado] == [id_perfeito, id_medio]

        # Filtro de datas (inclusive nas pontas).
        so_fev = modulo_buscar.buscar(
            conn,
            "enfermagem",
            data_inicio=date(2026, 2, 15),
            data_fim=date(2026, 2, 15),
            limite=10,
            dimensoes=256,
        )
        assert [t.id for t in so_fev] == [id_perfeito]

        fev_e_mar = modulo_buscar.buscar(
            conn,
            "enfermagem",
            data_inicio=date(2026, 2, 1),
            limite=10,
            dimensoes=256,
        )
        assert [t.id for t in fev_e_mar] == [id_perfeito, id_baixo]

        jan_e_fev = modulo_buscar.buscar(
            conn,
            "enfermagem",
            data_fim=date(2026, 2, 28),
            limite=10,
            dimensoes=256,
        )
        assert [t.id for t in jan_e_fev] == [id_perfeito, id_medio]


def test_embeddings_usa_encode_query_document_float32_e_lazy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import numpy as np
    import torch

    # Lista vazia não deve tentar carregar o modelo.
    monkeypatch.setattr(embeddings, "_modelo_carregado", None)
    assert embeddings.gerar_documentos([]) == []
    assert embeddings._modelo_carregado is None

    registros: list[tuple[str, object]] = []

    class ModeloFalso:
        def __init__(self, nome: str, *, model_kwargs: dict, local_files_only: bool = False) -> None:
            registros.append(("init", (nome, model_kwargs, local_files_only)))

        def encode_document(
            self,
            textos,
            convert_to_numpy=True,
            show_progress_bar=False,
            truncate_dim=None,
            normalize_embeddings=False,
        ):
            registros.append(("doc", list(textos)))
            dim = truncate_dim or embeddings.DIMENSOES
            return np.zeros((len(textos), dim), dtype=np.float32)

        def encode_query(
            self,
            texto,
            convert_to_numpy=True,
            show_progress_bar=False,
            truncate_dim=None,
            normalize_embeddings=False,
        ):
            registros.append(("query", texto))
            dim = truncate_dim or embeddings.DIMENSOES
            return np.ones((dim,), dtype=np.float32)

    import sentence_transformers

    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", ModeloFalso)
    monkeypatch.setattr(embeddings, "_modelo_carregado", None)
    monkeypatch.setattr(
        embeddings,
        "carregar_configuracoes",
        lambda: pytest.fail("Não deveria ler configurações quando o modelo está no cache local"),
    )

    docs = embeddings.gerar_documentos(["a", "b"])
    perg = embeddings.gerar_pergunta("  pergunta teste  ")

    assert len(docs) == 2 and len(docs[0]) == 256
    assert len(perg) == 256
    assert registros[0] == ("init", (embeddings.MODELO, {"dtype": torch.float32}, True))
    assert registros[1] == ("doc", ["a", "b"])
    assert registros[2] == ("query", "pergunta teste")


def test_hf_token_config_e_repasse_ao_carregamento_sem_vazamento(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import numpy as np
    import sentence_transformers
    import torch

    from app.config import Configuracoes

    # Token vazio ou só com espaços vira None.
    monkeypatch.delenv("HF_TOKEN", raising=False)
    assert Configuracoes(_env_file=None).hf_token is None
    monkeypatch.setenv("HF_TOKEN", "   ")
    assert Configuracoes(_env_file=None).hf_token is None

    segredo = "hf_token_super_secreto_123"
    monkeypatch.setenv("HF_TOKEN", segredo)
    config = Configuracoes(_env_file=None)
    assert config.hf_token is not None
    assert config.hf_token.get_secret_value() == segredo
    assert segredo not in repr(config)
    assert segredo not in str(config)

    # Token do ambiente chega ao SentenceTransformer quando falta no cache local.
    chamadas: list[dict[str, object]] = []

    class ModeloComToken:
        def __init__(
            self,
            nome: str,
            *,
            model_kwargs: dict,
            local_files_only: bool = False,
            token: str | None = None,
        ) -> None:
            chamadas.append(
                {
                    "nome": nome,
                    "model_kwargs": model_kwargs,
                    "local_files_only": local_files_only,
                    "token": token,
                }
            )
            if local_files_only:
                raise OSError("not found in cached files")

        def encode_query(self, texto, convert_to_numpy=True, show_progress_bar=False, **kwargs):
            return np.ones((embeddings.DIMENSOES,), dtype=np.float32)

    monkeypatch.setattr(embeddings, "carregar_configuracoes", lambda: Configuracoes(_env_file=None))
    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", ModeloComToken)
    monkeypatch.setattr(embeddings, "_modelo_carregado", None)

    embeddings.gerar_pergunta("concurso")
    assert chamadas == [
        {
            "nome": embeddings.MODELO,
            "model_kwargs": {"dtype": torch.float32},
            "local_files_only": True,
            "token": None,
        },
        {
            "nome": embeddings.MODELO,
            "model_kwargs": {"dtype": torch.float32},
            "local_files_only": False,
            "token": segredo,
        },
    ]

    # Token não aparece na mensagem de erro de acesso nem em erro inesperado.
    class ModeloQueFalhaAcesso:
        def __init__(self, nome: str, *, local_files_only: bool = False, **kwargs) -> None:
            if local_files_only:
                raise OSError("not found in cached files")
            raise RuntimeError(f"401 Client Error: Unauthorized usando token {segredo}")

    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", ModeloQueFalhaAcesso)
    monkeypatch.setattr(embeddings, "_modelo_carregado", None)

    with pytest.raises(embeddings.ErroAcessoModelo) as exc_info:
        embeddings.gerar_pergunta("concurso")
    assert segredo not in str(exc_info.value)
    assert exc_info.value.__cause__ is None
    assert ".env" in str(exc_info.value)
    assert "HF_TOKEN=" in str(exc_info.value)

    class ModeloQueFalhaInesperado:
        def __init__(self, nome: str, *, local_files_only: bool = False, **kwargs) -> None:
            if local_files_only:
                raise OSError("not found in cached files")
            raise RuntimeError(f"falha de rede com cabeçalho {segredo}")

    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", ModeloQueFalhaInesperado)
    monkeypatch.setattr(embeddings, "_modelo_carregado", None)

    with pytest.raises(RuntimeError) as exc_inesperado:
        embeddings.gerar_pergunta("concurso")
    assert segredo not in str(exc_inesperado.value)
    assert exc_inesperado.value.__cause__ is None


def test_embeddings_cache_presente_e_ausente_sem_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import numpy as np
    import sentence_transformers
    import torch

    from app.config import Configuracoes

    # 1. Cache presente: carrega localmente em uma única chamada, sem token/rede.
    chamadas_cache_ok: list[dict[str, object]] = []

    class ModeloNoCache:
        def __init__(self, nome: str, **kwargs) -> None:
            chamadas_cache_ok.append({"nome": nome, **kwargs})

        def encode_query(self, texto, convert_to_numpy=True, show_progress_bar=False, **kwargs):
            return np.ones((embeddings.DIMENSOES,), dtype=np.float32)

    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", ModeloNoCache)
    monkeypatch.setattr(embeddings, "_modelo_carregado", None)
    monkeypatch.setattr(
        embeddings,
        "carregar_configuracoes",
        lambda: pytest.fail("Não deveria buscar HF_TOKEN quando o cache local existe"),
    )

    vetor = embeddings.gerar_pergunta("edital")
    assert len(vetor) == embeddings.DIMENSOES
    assert chamadas_cache_ok == [
        {
            "nome": embeddings.MODELO,
            "model_kwargs": {"dtype": torch.float32},
            "local_files_only": True,
        }
    ]

    # 2. Cache ausente e sem HF_TOKEN: tenta cache local, tenta download, e falha com mensagem clara.
    chamadas_sem_token: list[dict[str, object]] = []

    class ModeloAusenteSemToken:
        def __init__(self, nome: str, **kwargs) -> None:
            chamadas_sem_token.append({"nome": nome, **kwargs})
            if kwargs.get("local_files_only"):
                raise OSError("Cannot find the requested files in the disk cache")
            raise RuntimeError("401 Client Error: Unauthorized")

    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", ModeloAusenteSemToken)
    monkeypatch.setattr(embeddings, "_modelo_carregado", None)
    monkeypatch.setattr(
        embeddings,
        "carregar_configuracoes",
        lambda: Configuracoes(_env_file=None, hf_token=None),
    )

    with pytest.raises(embeddings.ErroAcessoModelo) as exc_info:
        embeddings.gerar_pergunta("edital")

    assert len(chamadas_sem_token) == 2
    assert chamadas_sem_token[0]["local_files_only"] is True
    assert "local_files_only" not in chamadas_sem_token[1]
    assert "token" not in chamadas_sem_token[1]
    mensagem = str(exc_info.value)
    assert "cache local" in mensagem
    assert "HF_TOKEN" in mensagem
    assert ".env" in mensagem


def test_cli_buscar_e_indexar_tratam_erro_de_acesso_com_mensagem_clara(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)

    def negar_acesso(*args, **kwargs):
        raise embeddings.ErroAcessoModelo(
            "Não foi possível acessar o modelo 'google/embeddinggemma-300m'. Aceite a licença."
        )

    monkeypatch.setattr(embeddings, "_obter_modelo", negar_acesso)

    codigo_busca = modulo_buscar.main(["edital"])
    saida_busca = capsys.readouterr()
    assert codigo_busca == 1
    assert "embeddinggemma-300m" in saida_busca.err
    assert "licença" in saida_busca.err

    with obter_conexao(url_banco_teste) as conn:
        pagina_id = _inserir_diario_e_pagina(conn, data_diario=date(2026, 2, 1), hash_diario="hx")
        _inserir_trecho(conn, pagina_id=pagina_id, ordem=0, texto="Texto pendente.")
        conn.commit()

    codigo_idx = indexar.main(["--lote", "2"])
    saida_idx = capsys.readouterr()
    assert codigo_idx == 1
    assert "embeddinggemma-300m" in saida_idx.err
    assert "licença" in saida_idx.err


def test_cli_buscar_exibe_similaridade_data_pagina_link_e_trecho(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pagina_id = _inserir_diario_e_pagina(
            conn,
            data_diario=date(2026, 4, 5),
            hash_diario="cli1",
            pagina=19,
            link="https://exemplo.org/diario-abril.pdf",
        )
        _inserir_trecho(
            conn,
            pagina_id=pagina_id,
            ordem=0,
            texto="Convocação de aprovados no concurso público.",
            embedding=_vetor_unitario(0),
            modelo_embedding=embeddings.MODELO,
        )
        conn.commit()

    monkeypatch.setattr(embeddings, "gerar_pergunta", lambda _: _vetor_unitario(0))

    codigo = modulo_buscar.main(["convocação", "--limite", "3", "--dimensoes", "256"])
    saida = capsys.readouterr()
    assert codigo == 0
    assert "similaridade=1.0000" in saida.out
    assert "data=2026-04-05" in saida.out
    assert "página=19" in saida.out
    assert "link=https://exemplo.org/diario-abril.pdf" in saida.out
    assert "Convocação de aprovados no concurso público." in saida.out


def test_buscar_filtra_por_territorio_ids_e_uf(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste) as conn:
        pag_maceio = _inserir_diario_e_pagina(
            conn,
            data_diario=date(2026, 2, 10),
            hash_diario="maceio",
            territorio_id="2704302",
            municipio="Maceió",
            uf="AL",
            pagina=1,
        )
        pag_jp = _inserir_diario_e_pagina(
            conn,
            data_diario=date(2026, 2, 11),
            hash_diario="jp",
            territorio_id="2507507",
            municipio="João Pessoa",
            uf="PB",
            pagina=2,
        )
        pag_cg = _inserir_diario_e_pagina(
            conn,
            data_diario=date(2026, 2, 12),
            hash_diario="cg",
            territorio_id="2504009",
            municipio="Campina Grande",
            uf="PB",
            pagina=3,
        )

        id_maceio = _inserir_trecho(
            conn,
            pagina_id=pag_maceio,
            ordem=0,
            texto="Concurso de Maceió.",
            embedding=_vetor_unitario(0),
            modelo_embedding=embeddings.MODELO,
        )
        id_jp = _inserir_trecho(
            conn,
            pagina_id=pag_jp,
            ordem=0,
            texto="Concurso de João Pessoa.",
            embedding=_vetor_unitario(0, peso_secundario=0.5, indice_secundario=1),
            modelo_embedding=embeddings.MODELO,
        )
        id_cg = _inserir_trecho(
            conn,
            pagina_id=pag_cg,
            ordem=0,
            texto="Concurso de Campina Grande.",
            embedding=_vetor_unitario(0, peso_secundario=1.0, indice_secundario=1),
            modelo_embedding=embeddings.MODELO,
        )
        conn.commit()

        monkeypatch.setattr(embeddings, "gerar_pergunta", lambda _: _vetor_unitario(0))

        # Sem filtro: todos com campo uf preenchido.
        todos = modulo_buscar.buscar(conn, "concurso", limite=10, modo="vetorial", dimensoes=256)
        assert [(t.id, t.uf) for t in todos] == [(id_maceio, "AL"), (id_jp, "PB"), (id_cg, "PB")]

        # Filtro por UF (aceita minúscula e espaços).
        so_pb = modulo_buscar.buscar(conn, "concurso", limite=10, uf=" pb ", modo="vetorial", dimensoes=256)
        assert [t.id for t in so_pb] == [id_jp, id_cg]

        # Filtro por um ou vários territorio_ids.
        so_jp = modulo_buscar.buscar(
            conn, "concurso", limite=10, territorio_ids=["2507507"], modo="vetorial", dimensoes=256
        )
        assert [t.id for t in so_jp] == [id_jp]

        dois = modulo_buscar.buscar(
            conn,
            "concurso",
            limite=10,
            territorio_ids=["2704302", "2504009"],
            modo="vetorial",
            dimensoes=256,
        )
        assert [t.id for t in dois] == [id_maceio, id_cg]

        # UF + territorio_ids combinados.
        combinado = modulo_buscar.buscar(
            conn,
            "concurso",
            limite=10,
            territorio_ids=["2507507", "2704302"],
            uf="PB",
            modo="vetorial",
            dimensoes=256,
        )
        assert [t.id for t in combinado] == [id_jp]

        # Lista vazia retorna [] sem precisar gerar embedding.
        monkeypatch.setattr(
            embeddings,
            "gerar_pergunta",
            lambda _: pytest.fail("Não deveria chamar embeddings com territorio_ids=[]"),
        )
        assert modulo_buscar.buscar(conn, "concurso", territorio_ids=[]) == []


def test_embeddings_matryoshka_256d_e_truncar_e_normalizar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import numpy as np
    import sentence_transformers

    # Helper puro: trunca e renormaliza.
    truncado = embeddings.truncar_e_normalizar([3.0, 4.0] + [0.0] * 254 + [100.0] * 46, dimensoes=256)
    assert len(truncado) == 256
    assert truncado[0] == pytest.approx(0.6)
    assert truncado[1] == pytest.approx(0.8)
    assert math.sqrt(sum(v * v for v in truncado)) == pytest.approx(1.0)

    chamadas: list[tuple[str, dict]] = []

    class ModeloFalso:
        def __init__(self, nome: str, **kwargs) -> None:
            pass

        def encode_document(self, textos, **kwargs):
            chamadas.append(("doc", kwargs))
            dim = kwargs.get("truncate_dim", embeddings.DIMENSOES)
            return np.ones((len(textos), dim), dtype=np.float32)

        def encode_query(self, texto, **kwargs):
            chamadas.append(("query", kwargs))
            dim = kwargs.get("truncate_dim", embeddings.DIMENSOES)
            return np.ones((dim,), dtype=np.float32)

    monkeypatch.setattr(sentence_transformers, "SentenceTransformer", ModeloFalso)
    monkeypatch.setattr(embeddings, "_modelo_carregado", None)

    docs = embeddings.gerar_documentos(["a"], dimensoes=256)
    perg = embeddings.gerar_pergunta("pergunta", dimensoes=256)
    assert len(docs[0]) == 256
    assert len(perg) == 256
    assert chamadas[0][1]["truncate_dim"] == 256
    assert chamadas[0][1]["normalize_embeddings"] is True
    assert chamadas[1][1]["truncate_dim"] == 256
    assert chamadas[1][1]["normalize_embeddings"] is True


def test_buscar_256d_halfvec_ordena_por_cosseno(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)

    def _v256(indice: int, peso_secundario: float = 0.0) -> list[float]:
        v = [0.0] * 256
        v[indice] = 1.0
        if peso_secundario:
            v[1] = peso_secundario
        n = math.sqrt(sum(x * x for x in v))
        return [x / n for x in v]

    with obter_conexao(url_banco_teste) as conn:
        pag = _inserir_diario_e_pagina(
            conn,
            data_diario=date(2026, 2, 10),
            hash_diario="h256",
            uf="AL",
        )
        id_perto = _inserir_trecho(
            conn,
            pagina_id=pag,
            ordem=0,
            texto="Edital 256 perto.",
            embedding=None,
            embedding_256=_v256(0),
            modelo_embedding=embeddings.MODELO,
        )
        id_medio = _inserir_trecho(
            conn,
            pagina_id=pag,
            ordem=1,
            texto="Edital 256 médio.",
            embedding=None,
            embedding_256=_v256(0, peso_secundario=1.0),
            modelo_embedding=embeddings.MODELO,
        )
        id_longe = _inserir_trecho(
            conn,
            pagina_id=pag,
            ordem=2,
            texto="Outro assunto.",
            embedding=None,
            embedding_256=_v256(1),
            modelo_embedding=embeddings.MODELO,
        )
        conn.commit()

        monkeypatch.setattr(embeddings, "gerar_pergunta", lambda _, dimensoes=None: _v256(0))

        res = modulo_buscar.buscar(conn, "edital", limite=5, modo="vetorial", dimensoes=256)
        assert [t.id for t in res] == [id_perto, id_medio, id_longe]
        assert res[0].similaridade == pytest.approx(1.0, abs=1e-3)
        assert res[1].similaridade == pytest.approx(1 / math.sqrt(2), abs=1e-3)
        assert res[2].similaridade == pytest.approx(0.0, abs=1e-3)
        assert res[0].uf == "AL"


def test_cli_buscar_aceita_uf_territorio_e_dimensoes(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)

    v256 = [1.0] + [0.0] * 255
    with obter_conexao(url_banco_teste) as conn:
        pag_al = _inserir_diario_e_pagina(
            conn, data_diario=date(2026, 4, 5), hash_diario="cli_al", territorio_id="2704302", municipio="Maceió", uf="AL", pagina=1
        )
        pag_pb = _inserir_diario_e_pagina(
            conn, data_diario=date(2026, 4, 5), hash_diario="cli_pb", territorio_id="2507507", municipio="João Pessoa", uf="PB", pagina=2
        )
        _inserir_trecho(conn, pagina_id=pag_al, ordem=0, texto="Texto de Alagoas.", embedding_256=v256, modelo_embedding=embeddings.MODELO)
        _inserir_trecho(conn, pagina_id=pag_pb, ordem=0, texto="Texto da Paraíba.", embedding_256=v256, modelo_embedding=embeddings.MODELO)
        conn.commit()

    monkeypatch.setattr(embeddings, "gerar_pergunta", lambda _, dimensoes=None: v256)

    codigo = modulo_buscar.main(["edital", "--uf", "PB", "--territorio-id", "2507507", "--dimensoes", "256"])
    saida = capsys.readouterr()
    assert codigo == 0
    assert "Texto da Paraíba." in saida.out
    assert "João Pessoa/PB" in saida.out
    assert "Texto de Alagoas." not in saida.out
