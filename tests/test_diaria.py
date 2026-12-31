"""Testes da coleta diária unificada (sem acesso à internet)."""

from __future__ import annotations

from datetime import date, timedelta
import threading

import psycopg
import pytest

from app.coleta import diaria
from app.coleta.diaria import (
    CHAVE_BLOQUEIO_COLETA,
    ErroColetaEmAndamento,
    ResultadoFonte,
    executar_coleta_diaria,
    main,
    ordenar_portais_por_pedidos,
)
from app.coleta.fontes.dom_sc import RelatorioDomSC
from app.coleta.fontes.joao_pessoa import RelatorioColetaJoaoPessoa
from app.coleta.fontes.querido_diario_nacional import RelatorioColetaNacional
from app.coleta.fontes.sigpub import RelatorioColetaSigpub
from app.coleta.municipios import registrar_municipio
from app.coleta.pedidos import registrar_pedido_municipio
from app.db import obter_conexao
from app.migrar import aplicar_migracoes


def test_ordenar_portais_por_pedidos() -> None:
    pedidos = [
        ("2704302", "AL", 1),
        ("2507507", "PB", 5),
        ("3106200", "MG", 3),
    ]
    ordenados = ordenar_portais_por_pedidos(["ama", "amm-mg", "famup", "amp"], pedidos)
    assert ordenados == ["famup", "amm-mg", "ama", "amp"]


def test_cli_rejeita_argumentos_invalidos(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--dias", "0"]) == 2
    assert "--dias" in capsys.readouterr().err

    assert main(["--fontes", "inexistente"]) == 2
    assert "desconhecida" in capsys.readouterr().err

    assert main(["--portais", "nao_existe"]) == 2
    assert "desconhecido" in capsys.readouterr().err


def test_coleta_diaria_sequencia_completa_prioridade_e_registro(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        registrar_municipio(conn, "3106200", "Belo Horizonte", "MG", "querido_diario")
        registrar_municipio(conn, "2507507", "João Pessoa", "PB", "joao_pessoa")
        registrar_municipio(conn, "2704302", "Maceió", "AL", "querido_diario")
        registrar_pedido_municipio(conn, "3106200")
        registrar_pedido_municipio(conn, "2507507")
        registrar_pedido_municipio(conn, "2507507")
        conn.commit()

    ordem_chamadas: list[str] = []
    portais_chamados: list[str] = []
    prioridades_qd: list[str] = []
    hoje = date(2026, 12, 30)

    def _qd_prioridade(
        territorios: list[str],
        _inicio: date,
        _fim: date,
        *,
        database_url: str,
        simular: bool,
        resultado: ResultadoFonte,
    ) -> None:
        ordem_chamadas.append("qd_prioridade")
        prioridades_qd.extend(territorios)
        assert not simular
        assert database_url == url_banco_teste
        resultado.novos += 1
        resultado.paginas += 2
        resultado.trechos += 4

    def _qd(_inicio: date, _fim: date, **_kw: object) -> RelatorioColetaNacional:
        ordem_chamadas.append("querido_diario")
        return RelatorioColetaNacional(
            novos=2,
            pulados=1,
            sem_texto=1,
            falhas=0,
            paginas_gravadas=3,
            trechos_gravados=6,
        )

    def _sigpub(portal: str, _inicio: date, _fim: date, **_kw: object) -> RelatorioColetaSigpub:
        ordem_chamadas.append(f"sigpub:{portal}")
        portais_chamados.append(portal)
        return RelatorioColetaSigpub(
            portal=portal,
            uf="PB" if portal == "famup" else "MG",
            diarios_novos=1,
            diarios_repetidos=2,
            edicoes_falhas=0,
            paginas_gravadas=2,
            trechos_gravados=5,
        )

    def _dom_sc(_inicio: date, _fim: date, **_kw: object) -> RelatorioDomSC:
        ordem_chamadas.append("dom_sc")
        return RelatorioDomSC(
            diarios_novos=3,
            diarios_repetidos=1,
            falhas=0,
            paginas_gravadas=4,
            trechos_gravados=8,
        )

    def _jp(_inicio: date, _fim: date, **_kw: object) -> RelatorioColetaJoaoPessoa:
        ordem_chamadas.append("joao_pessoa")
        with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
            conn.execute(
                """
                INSERT INTO diarios (territorio_id, municipio, uf, fonte, data, url, hash, situacao)
                VALUES ('2507507', 'João Pessoa', 'PB', 'joao_pessoa', %s,
                        'https://exemplo.org/jp.pdf', 'hash-jp-1', 'processado')
                """,
                (hoje,),
            )
            conn.commit()
        return RelatorioColetaJoaoPessoa(
            diarios_novos=1,
            edicoes_puladas=2,
            diarios_repetidos=1,
            edicoes_falhas=0,
            paginas_gravadas=5,
            trechos_gravados=9,
        )

    def _indexar(_conn: psycopg.Connection) -> int:
        ordem_chamadas.append("indexar")
        return 7

    relatorio = executar_coleta_diaria(
        dias=3,
        data_fim=hoje,
        fontes=["querido_diario", "sigpub", "dom_sc", "joao_pessoa"],
        portais=["ama", "amm-mg", "famup"],
        janela_dias=90,
        database_url=url_banco_teste,
        coletar_qd_territorio_fn=_qd_prioridade,
        coletar_qd_fn=_qd,
        coletar_sigpub_fn=_sigpub,
        coletar_dom_sc_fn=_dom_sc,
        coletar_jp_fn=_jp,
        indexar_fn=_indexar,
    )

    # Prioridade: João Pessoa (2 pedidos) antes de Belo Horizonte (1 pedido).
    assert prioridades_qd == ["2507507", "3106200"]
    # Portais SIGPub: FAMUP (PB: 2 pedidos), AMM-MG (MG: 1 pedido), AMA (AL: 0).
    assert portais_chamados == ["famup", "amm-mg", "ama"]
    assert ordem_chamadas == [
        "qd_prioridade",
        "querido_diario",
        "sigpub:famup",
        "sigpub:amm-mg",
        "sigpub:ama",
        "dom_sc",
        "joao_pessoa",
        "indexar",
    ]

    assert relatorio.data_inicio == hoje - timedelta(days=2)
    assert relatorio.data_fim == hoje
    assert relatorio.novos == 10
    assert relatorio.pulados == 11
    assert relatorio.paginas_gravadas == 20
    assert relatorio.trechos_gravados == 42
    assert relatorio.trechos_indexados == 7
    assert relatorio.pedidos_atendidos == ["2507507"]
    assert relatorio.limpeza is not None
    assert relatorio.limpeza.diarios == 0
    assert relatorio.tamanho_banco_bytes is not None and relatorio.tamanho_banco_bytes > 0
    assert relatorio.execucao_id is not None

    texto = relatorio.formatar()
    assert "querido_diario:" in texto
    assert "sigpub:" in texto
    assert "dom_sc:" in texto
    assert "joao_pessoa:" in texto
    assert "tamanho_banco:" in texto
    assert "pedidos_atendidos: 1 (2507507)" in texto

    # Execução registrada em execucoes_coleta.
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        linha = conn.execute(
            "SELECT status, data_inicio, data_fim, relatorio, finalizado_em "
            "FROM execucoes_coleta WHERE id = %s",
            (relatorio.execucao_id,),
        ).fetchone()
    assert linha is not None
    assert linha[0] == "concluida"
    assert linha[1] == hoje - timedelta(days=2)
    assert linha[2] == hoje
    assert linha[3]["novos"] == 10
    assert linha[3]["pedidos"]["atendidos"] == ["2507507"]
    assert linha[4] is not None


def test_coleta_diaria_tolera_falha_de_uma_fonte_e_continua(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    def _qd_quebrado(_i: date, _f: date, **_kw: object) -> RelatorioColetaNacional:
        raise RuntimeError("API fora do ar")

    def _dom_ok(_i: date, _f: date, **_kw: object) -> RelatorioDomSC:
        return RelatorioDomSC(diarios_novos=2, paginas_gravadas=3, trechos_gravados=4)

    relatorio = executar_coleta_diaria(
        dias=2,
        fontes=["querido_diario", "dom_sc"],
        database_url=url_banco_teste,
        coletar_qd_fn=_qd_quebrado,
        coletar_dom_sc_fn=_dom_ok,
        indexar_fn=lambda _conn: 4,
    )

    assert not relatorio.todas_fontes_falharam
    assert relatorio.novos == 2
    assert relatorio.falhas == 1
    assert relatorio.resultados_fontes[0].erro_fatal == "RuntimeError: API fora do ar"
    assert relatorio.resultados_fontes[1].novos == 2
    assert relatorio.trechos_indexados == 4

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        status = conn.execute(
            "SELECT status FROM execucoes_coleta WHERE id = %s",
            (relatorio.execucao_id,),
        ).fetchone()[0]
    assert status == "concluida"


def test_coleta_diaria_todas_fontes_falham_marca_erro(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)

    def _falhar(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("sem rede")

    relatorio = executar_coleta_diaria(
        dias=1,
        fontes=["querido_diario", "dom_sc"],
        database_url=url_banco_teste,
        coletar_qd_fn=_falhar,  # type: ignore[arg-type]
        coletar_dom_sc_fn=_falhar,  # type: ignore[arg-type]
        indexar_fn=lambda _conn: 0,
    )

    assert relatorio.todas_fontes_falharam
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        linha = conn.execute(
            "SELECT status, erro FROM execucoes_coleta WHERE id = %s",
            (relatorio.execucao_id,),
        ).fetchone()
    assert linha[0] == "erro"
    assert linha[1] == "Todas as fontes falharam."


def test_coleta_diaria_advisory_lock_bloqueia_execucao_simultanea(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)
    iniciou = threading.Event()
    liberar = threading.Event()
    erro_segunda: list[BaseException] = []

    def _qd_lento(_i: date, _f: date, **_kw: object) -> RelatorioColetaNacional:
        iniciou.set()
        liberar.wait(timeout=5)
        return RelatorioColetaNacional()

    def _rodar_primeira() -> None:
        executar_coleta_diaria(
            dias=1,
            fontes=["querido_diario"],
            database_url=url_banco_teste,
            coletar_qd_fn=_qd_lento,
            indexar_fn=lambda _conn: 0,
        )

    t1 = threading.Thread(target=_rodar_primeira, daemon=True)
    t1.start()
    try:
        assert iniciou.wait(timeout=3)
        with pytest.raises(ErroColetaEmAndamento):
            executar_coleta_diaria(
                dias=1,
                fontes=["querido_diario"],
                database_url=url_banco_teste,
                coletar_qd_fn=lambda *_a, **_k: RelatorioColetaNacional(),
                indexar_fn=lambda _conn: 0,
            )
    finally:
        liberar.set()
        t1.join(timeout=5)

    assert not erro_segunda
    with psycopg.connect(url_banco_teste, autocommit=True) as conn:
        livre = conn.execute(
            "SELECT pg_try_advisory_lock(%s)", (CHAVE_BLOQUEIO_COLETA,)
        ).fetchone()[0]
        assert livre is True
        conn.execute("SELECT pg_advisory_unlock(%s)", (CHAVE_BLOQUEIO_COLETA,))


def test_coleta_diaria_simular_nao_grava_nem_indexa(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    indexou = False
    marcou = False

    def _indexar(_conn: psycopg.Connection) -> int:
        nonlocal indexou
        indexou = True
        return 1

    def _marcar(_conn: psycopg.Connection) -> list[str]:
        nonlocal marcou
        marcou = True
        return []

    relatorio = executar_coleta_diaria(
        dias=2,
        fontes=["dom_sc"],
        simular=True,
        database_url=url_banco_teste,
        coletar_dom_sc_fn=lambda *_a, **_k: RelatorioDomSC(diarios_novos=1, paginas_gravadas=2),
        indexar_fn=_indexar,
        marcar_pedidos_fn=_marcar,
    )

    assert relatorio.simulado is True
    assert relatorio.execucao_id is None
    assert not indexou
    assert not marcou
    assert relatorio.limpeza is not None and relatorio.limpeza.simulacao is True

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        total_execucoes = conn.execute("SELECT COUNT(*) FROM execucoes_coleta").fetchone()[0]
    assert total_execucoes == 0


def test_coleta_diaria_cli_retorna_2_se_lock_ocupado(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setattr(diaria, "obter_url_banco_direta", lambda _u=None: url_banco_teste)

    with psycopg.connect(url_banco_teste, autocommit=True) as conn_lock:
        assert conn_lock.execute(
            "SELECT pg_try_advisory_lock(%s)", (CHAVE_BLOQUEIO_COLETA,)
        ).fetchone()[0]
        try:
            codigo = main(["--dias", "1", "--fontes", "dom_sc"])
            assert codigo == 2
            assert "andamento" in capsys.readouterr().err
        finally:
            conn_lock.execute("SELECT pg_advisory_unlock(%s)", (CHAVE_BLOQUEIO_COLETA,))
