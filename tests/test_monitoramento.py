"""Testes do resumo de monitoramento (app/monitoramento/resumo.py)."""

from datetime import date, datetime
from decimal import Decimal

import pytest

from app.agente.datas import FUSO_FORTALEZA
from app.db import obter_conexao
from app.migrar import aplicar_migracoes
from app.monitoramento.resumo import formatar_resumo, gerar_resumo, main


def test_resumo_agrega_geral_por_dia_e_por_modelo(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    referencia = datetime(2026, 6, 10, 12, 0, tzinfo=FUSO_FORTALEZA)

    registros = [
        # Dia 2026-06-08 (dentro dos 7 dias)
        ("p1", "r1", True, "nova-lite", 100, 50, Decimal("0.000100"), 100, datetime(2026, 6, 8, 9, 0, tzinfo=FUSO_FORTALEZA)),
        # Dia 2026-06-09 (não encontrei sem modelo)
        ("p2", "Não encontrei.", False, None, 0, 0, Decimal("0.000000"), 200, datetime(2026, 6, 9, 10, 0, tzinfo=FUSO_FORTALEZA)),
        # Dia 2026-06-10 (1 sucesso + 1 erro de LLM com resposta NULL)
        ("p3", "r3", True, "nova-lite", 200, 100, Decimal("0.000200"), 300, datetime(2026, 6, 10, 8, 0, tzinfo=FUSO_FORTALEZA)),
        ("p4", None, False, "haiku", None, None, None, 1000, datetime(2026, 6, 10, 11, 0, tzinfo=FUSO_FORTALEZA)),
        # Fora da janela de 7 dias (deve ser ignorado)
        ("antiga", "r", True, "nova-lite", 999, 999, Decimal("9.990000"), 5000, datetime(2026, 5, 1, 10, 0, tzinfo=FUSO_FORTALEZA)),
    ]

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        with conexao.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO consultas (
                    pergunta, resposta, encontrou, modelo,
                    tokens_entrada, tokens_saida, custo, tempo_ms, criado_em
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                registros,
            )
        conexao.commit()

        resumo = gerar_resumo(conexao, dias=7, referencia=referencia)

    assert resumo.dias == 7
    assert resumo.data_inicio == date(2026, 6, 4)
    assert resumo.data_fim == date(2026, 6, 10)

    g = resumo.geral
    assert g.total == 4
    assert g.encontrou == 2
    assert g.nao_encontrei == 1
    assert g.erros == 1
    assert g.tempo_medio_ms == pytest.approx(400.0)
    # p95 de [100, 200, 300, 1000] = 300 + 0.85 * (1000 - 300) = 895.0
    assert g.tempo_p95_ms == pytest.approx(895.0)
    assert g.tokens_entrada == 300
    assert g.tokens_saida == 150
    assert g.custo_usd == Decimal("0.000300")

    assert [d.dia for d in resumo.por_dia] == [
        date(2026, 6, 8),
        date(2026, 6, 9),
        date(2026, 6, 10),
    ]
    assert resumo.por_dia[2].metricas.total == 2
    assert resumo.por_dia[2].metricas.erros == 1

    mapa_modelos = {m.modelo: m.metricas for m in resumo.por_modelo}
    assert set(mapa_modelos.keys()) == {"nova-lite", "haiku", "(sem modelo)"}
    assert mapa_modelos["nova-lite"].total == 2
    assert mapa_modelos["nova-lite"].custo_usd == Decimal("0.000300")
    assert mapa_modelos["haiku"].erros == 1
    assert mapa_modelos["(sem modelo)"].nao_encontrei == 1

    texto = formatar_resumo(resumo)
    assert "nova-lite" in texto
    assert "haiku" in texto
    assert "895.0 ms" in texto
    assert "US$ 0.000300" in texto


def test_resumo_reconhece_coluna_erro_quando_migracao_004_existe(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)
    referencia = datetime(2026, 6, 10, 12, 0, tzinfo=FUSO_FORTALEZA)

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        # Simula a coluna adicionada pela migração 004 caso ela ainda não tenha chegado.
        conexao.execute(
            "ALTER TABLE consultas ADD COLUMN IF NOT EXISTS erro TEXT"
        )
        conexao.execute(
            """
            INSERT INTO consultas (
                pergunta, resposta, encontrou, modelo, custo, tempo_ms, erro, criado_em
            )
            VALUES
                ('p1', 'mensagem parcial', FALSE, 'nova-lite', 0.001, 250, 'ErroLLM', %s),
                ('p2', 'Não encontrei.', FALSE, 'nova-lite', 0.001, 150, NULL, %s)
            """,
            (referencia, referencia),
        )
        conexao.commit()

        resumo = gerar_resumo(conexao, dias=3, referencia=referencia)

    assert resumo.geral.total == 2
    assert resumo.geral.erros == 1
    assert resumo.geral.nao_encontrei == 1


def test_cli_resumo_imprime_saida_legivel(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)

    codigo = main(["--dias", "7"])
    saida = capsys.readouterr().out

    assert codigo == 0
    assert "Resumo de consultas" in saida
    assert "Por dia:" in saida
    assert "Por modelo:" in saida
    assert "Nenhuma consulta no período." in saida
