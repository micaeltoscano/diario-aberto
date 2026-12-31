"""Testes das rotas /interno/*: autenticação, advisory lock, coleta e idempotência."""

from __future__ import annotations

import logging
import threading
import time
from datetime import date

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.alertas import cadastrar_tema, listar_alertas_pendentes
from app.api.interno import (
    CHAVE_BLOQUEIO_COLETA,
    obter_funcao_coleta_diaria,
    obter_funcao_gerar_embedding,
    obter_funcao_indexar,
    obter_llm_interno,
)
from app.api.main import app
from app.busca import embeddings
from app.coleta.diaria import RelatorioDiaria, ResultadoFonte
from app.db import obter_conexao
from app.llm import LLMFalso
from app.migrar import aplicar_migracoes

TOKEN_TESTE = "token-secreto-de-teste-12345"


def _vetor(x: float, y: float) -> list[float]:
    return [x, y] + [0.0] * (embeddings.DIMENSOES - 2)


def _formatar_vetor(vetor: list[float]) -> str:
    return "[" + ",".join(str(float(v)) for v in vetor) + "]"


def _aguardar_execucao(
    cliente: TestClient,
    execucao_id: int,
    headers: dict[str, str],
    *,
    timeout: float = 5.0,
) -> dict:
    limite = time.monotonic() + timeout
    while time.monotonic() < limite:
        resp = cliente.get(f"/interno/coletas/{execucao_id}", headers=headers)
        assert resp.status_code == 200
        dados = resp.json()
        if dados["status"] != "em_andamento":
            return dados
        time.sleep(0.05)
    raise AssertionError(f"Execução {execucao_id} não terminou em {timeout}s.")


def test_interno_fechado_503_sem_token_configurado(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TOKEN_INTERNO", raising=False)
    cliente = TestClient(app)

    assert cliente.post("/interno/coletas").status_code == 503
    assert cliente.get("/interno/alertas/pendentes").status_code == 503
    assert cliente.post("/interno/alertas/1/enviado").status_code == 503

    monkeypatch.setenv("TOKEN_INTERNO", "   ")
    assert cliente.get("/interno/alertas/pendentes").status_code == 503


def test_interno_rejeita_token_ausente_ou_errado_e_nao_loga_segredo(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("TOKEN_INTERNO", TOKEN_TESTE)
    cliente = TestClient(app)
    token_errado = "token-incorreto-999"

    with caplog.at_level(logging.DEBUG):
        assert cliente.get("/interno/alertas/pendentes").status_code == 401
        assert (
            cliente.get(
                "/interno/alertas/pendentes",
                headers={"Authorization": f"Basic {TOKEN_TESTE}"},
            ).status_code
            == 401
        )
        resp_errado = cliente.get(
            "/interno/alertas/pendentes",
            headers={"Authorization": f"Bearer {token_errado}"},
        )
        assert resp_errado.status_code == 401
        assert TOKEN_TESTE not in resp_errado.text
        assert token_errado not in resp_errado.text

    assert TOKEN_TESTE not in caplog.text
    assert token_errado not in caplog.text


def test_interno_coleta_indexa_gera_alerta_e_enviado_idempotente(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("TOKEN_INTERNO", TOKEN_TESTE)
    headers = {"Authorization": f"Bearer {TOKEN_TESTE}"}

    with obter_conexao(url_banco_teste) as conn:
        cadastrar_tema(
            conn,
            "alerta@example.com",
            "concursos públicos",
            gerar_embedding=lambda _t: _vetor(1.0, 0.0),
        )

    def _coleta_diaria_falsa(
        *,
        dias: int,
        data_inicio: date,
        data_fim: date,
        fontes: list[str],
        portais: list[str],
        busca: str | None = None,
        database_url: str | None = None,
        adquirir_lock: bool = True,
        registrar_execucao: bool = True,
        execucao_id: int | None = None,
        indexar_fn=None,
    ) -> RelatorioDiaria:
        assert dias == 7
        assert (data_fim - data_inicio).days == 6  # padrão: últimos 7 dias inclusive
        assert busca is None
        assert "querido_diario" in fontes
        assert portais == ["famup"]
        assert adquirir_lock is False
        assert registrar_execucao is False
        assert execucao_id is not None

        with obter_conexao(database_url, registrar_vetor=False) as conn:
            diario_id = conn.execute(
                """
                INSERT INTO diarios (territorio_id, municipio, uf, fonte, data, url, hash, situacao)
                VALUES ('2704302', 'Maceió', 'AL', 'querido_diario', %s,
                        'https://diario.example/edital.pdf', 'hash-a', 'processado')
                ON CONFLICT (territorio_id, data, hash) DO UPDATE SET url = EXCLUDED.url
                RETURNING id
                """,
                (data_fim,),
            ).fetchone()[0]
            pagina_id = conn.execute(
                """
                INSERT INTO paginas (diario_id, numero, texto)
                VALUES (%s, 7, 'Concurso público aberto CPF 123.456.789-00')
                ON CONFLICT (diario_id, numero) DO NOTHING
                RETURNING id
                """,
                (diario_id,),
            ).fetchone()
            if pagina_id is None:
                novos, pulados, paginas, trechos = 0, 1, 0, 0
            else:
                conn.execute(
                    """
                    INSERT INTO trechos (pagina_id, ordem, texto)
                    VALUES (%s, 0, 'Concurso público aberto CPF 123.456.789-00')
                    ON CONFLICT (pagina_id, ordem) DO NOTHING
                    """,
                    (pagina_id[0],),
                )
                conn.commit()
                novos, pulados, paginas, trechos = 1, 0, 1, 1

        indexados = 0
        if indexar_fn is not None:
            with obter_conexao(database_url) as conn_idx:
                indexados = int(indexar_fn(conn_idx))

        return RelatorioDiaria(
            data_inicio=data_inicio,
            data_fim=data_fim,
            dias=dias,
            janela_dias=90,
            fontes=list(fontes),
            portais=list(portais),
            execucao_id=execucao_id,
            resultados_fontes=[
                ResultadoFonte(
                    fonte="querido_diario",
                    novos=novos,
                    pulados=pulados,
                    paginas=paginas,
                    trechos=trechos,
                )
            ],
            trechos_indexados=indexados,
        )

    def _indexar_falso(conn: psycopg.Connection) -> int:
        linhas = conn.execute(
            "SELECT id FROM trechos WHERE embedding IS NULL"
        ).fetchall()
        for (trecho_id,) in linhas:
            conn.execute(
                "UPDATE trechos SET embedding = %s::vector, modelo_embedding = %s WHERE id = %s",
                (_formatar_vetor(_vetor(1.0, 0.0)), embeddings.MODELO, trecho_id),
            )
        conn.commit()
        return len(linhas)

    llm = LLMFalso(
        responder=lambda _s, _u, _e: {
            "relevante": True,
            "resumo": "Aberto concurso público municipal (CPF 123.456.789-00).",
        }
    )

    app.dependency_overrides[obter_funcao_coleta_diaria] = lambda: _coleta_diaria_falsa
    app.dependency_overrides[obter_funcao_indexar] = lambda: _indexar_falso
    app.dependency_overrides[obter_funcao_gerar_embedding] = lambda: (
        lambda _t: _vetor(1.0, 0.0)
    )
    app.dependency_overrides[obter_llm_interno] = lambda: llm

    try:
        cliente = TestClient(app)

        # Primeira coleta
        resp1 = cliente.post("/interno/coletas", headers=headers)
        assert resp1.status_code == 202
        exec1 = _aguardar_execucao(cliente, resp1.json()["id"], headers)
        assert exec1["status"] == "concluida"
        assert exec1["relatorio"]["coleta"]["novos"] == 1
        assert exec1["relatorio"]["trechos_indexados"] == 1
        assert exec1["relatorio"]["alertas"]["alertas_criados"] == 1

        # Segunda coleta: segura, sem alerta duplicado
        resp2 = cliente.post("/interno/coletas", headers=headers, json={"dias": 7})
        assert resp2.status_code == 202
        exec2 = _aguardar_execucao(cliente, resp2.json()["id"], headers)
        assert exec2["status"] == "concluida"
        assert exec2["relatorio"]["coleta"]["repetidos"] == 1
        assert exec2["relatorio"]["alertas"]["alertas_criados"] == 0

        # Lista pendentes
        resp_pend = cliente.get("/interno/alertas/pendentes", headers=headers)
        assert resp_pend.status_code == 200
        corpo_pend = resp_pend.json()
        assert corpo_pend["total"] == 1
        alerta = corpo_pend["alertas"][0]
        assert alerta["link"] == "https://diario.example/edital.pdf"
        assert alerta["pagina"] == 7
        assert "123.456.789-00" not in alerta["resumo"]

        # Marca enviado duas vezes (idempotente)
        env1 = cliente.post(f"/interno/alertas/{alerta['id']}/enviado", headers=headers)
        assert env1.status_code == 200
        dados_env1 = env1.json()
        assert dados_env1["situacao"] == "enviado"
        assert dados_env1["ja_enviado"] is False

        env2 = cliente.post(f"/interno/alertas/{alerta['id']}/enviado", headers=headers)
        assert env2.status_code == 200
        dados_env2 = env2.json()
        assert dados_env2["situacao"] == "enviado"
        assert dados_env2["ja_enviado"] is True
        assert dados_env2["enviado_em"] == dados_env1["enviado_em"]

        # Depois de enviado, não aparece mais como pendente
        assert cliente.get("/interno/alertas/pendentes", headers=headers).json()["total"] == 0
        assert (
            cliente.post("/interno/alertas/999999/enviado", headers=headers).status_code
            == 404
        )
    finally:
        app.dependency_overrides.clear()


def test_interno_coleta_simultanea_bloqueada_por_advisory_lock(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("TOKEN_INTERNO", TOKEN_TESTE)
    headers = {"Authorization": f"Bearer {TOKEN_TESTE}"}

    iniciou = threading.Event()
    liberar = threading.Event()

    def _coleta_lenta(
        *,
        dias: int,
        data_inicio: date,
        data_fim: date,
        fontes: list[str],
        portais: list[str],
        **_kwargs: object,
    ) -> RelatorioDiaria:
        iniciou.set()
        liberar.wait(timeout=5)
        return RelatorioDiaria(
            data_inicio=data_inicio,
            data_fim=data_fim,
            dias=dias,
            janela_dias=90,
            fontes=list(fontes),
            portais=list(portais),
        )

    app.dependency_overrides[obter_funcao_coleta_diaria] = lambda: _coleta_lenta
    app.dependency_overrides[obter_funcao_indexar] = lambda: (lambda _conn: 0)
    app.dependency_overrides[obter_llm_interno] = lambda: LLMFalso()

    try:
        cliente = TestClient(app)
        resp1 = cliente.post("/interno/coletas", headers=headers)
        assert resp1.status_code == 202
        assert iniciou.wait(timeout=3)

        # Segunda chamada simultânea deve ser recusada com 409
        resp2 = cliente.post("/interno/coletas", headers=headers)
        assert resp2.status_code == 409
        assert resp2.json()["erro"] == "coleta_em_andamento"

        liberar.set()
        exec1 = _aguardar_execucao(cliente, resp1.json()["id"], headers)
        assert exec1["status"] == "concluida"

        # Depois de concluída, o advisory lock deve estar livre.
        with psycopg.connect(url_banco_teste, autocommit=True) as conn_check:
            livre = conn_check.execute(
                "SELECT pg_try_advisory_lock(%s)", (CHAVE_BLOQUEIO_COLETA,)
            ).fetchone()[0]
            assert livre is True
            conn_check.execute("SELECT pg_advisory_unlock(%s)", (CHAVE_BLOQUEIO_COLETA,))
    finally:
        liberar.set()
        app.dependency_overrides.clear()


def test_interno_enviado_rejeita_alerta_descartado_com_409(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("TOKEN_INTERNO", TOKEN_TESTE)
    headers = {"Authorization": f"Bearer {TOKEN_TESTE}"}

    with obter_conexao(url_banco_teste) as conn:
        tema = cadastrar_tema(
            conn,
            "teste@example.com",
            "concursos públicos",
            gerar_embedding=lambda _t: _vetor(1.0, 0.0),
        )
        diario_id = conn.execute(
            """
            INSERT INTO diarios (territorio_id, municipio, data, url, hash, situacao)
            VALUES ('2704302', 'Maceió', '2026-12-20', 'https://diario.example/d.pdf', 'h-desc', 'processado')
            RETURNING id
            """
        ).fetchone()[0]
        pagina_id = conn.execute(
            "INSERT INTO paginas (diario_id, numero, texto) VALUES (%s, 1, 'foto') RETURNING id",
            (diario_id,),
        ).fetchone()[0]
        trecho_id = conn.execute(
            "INSERT INTO trechos (pagina_id, ordem, texto) VALUES (%s, 0, 'foto') RETURNING id",
            (pagina_id,),
        ).fetchone()[0]
        alerta_id = conn.execute(
            """
            INSERT INTO alertas (tema_id, trecho_id, resumo, situacao)
            VALUES (%s, %s, '', 'descartado')
            RETURNING id
            """,
            (tema.id, trecho_id),
        ).fetchone()[0]
        conn.commit()
        assert listar_alertas_pendentes(conn) == []

    cliente = TestClient(app)
    resp = cliente.post(f"/interno/alertas/{alerta_id}/enviado", headers=headers)
    assert resp.status_code == 409


def test_interno_coleta_rejeita_fontes_ou_portais_invalidos(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TOKEN_INTERNO", TOKEN_TESTE)
    headers = {"Authorization": f"Bearer {TOKEN_TESTE}"}
    cliente = TestClient(app)

    resp_fonte = cliente.post(
        "/interno/coletas",
        headers=headers,
        json={"dias": 2, "fontes": ["fonte_inexistente"]},
    )
    assert resp_fonte.status_code == 422
    assert resp_fonte.json()["detail"]["erro"] == "fontes_invalidas"

    resp_portal = cliente.post(
        "/interno/coletas",
        headers=headers,
        json={"dias": 2, "portais": ["portal_inexistente"]},
    )
    assert resp_portal.status_code == 422
    assert resp_portal.json()["detail"]["erro"] == "portais_invalidos"
