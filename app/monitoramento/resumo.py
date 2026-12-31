"""Resumo de monitoramento da tabela consultas via linha de comando.

Uso:
    python -m app.monitoramento.resumo --dias 7
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal

import psycopg

from app.agente.datas import FUSO_FORTALEZA
from app.config import carregar_configuracoes
from app.db import obter_conexao


@dataclass(frozen=True)
class MetricasGrupo:
    """Indicadores agregados para o período inteiro, um dia ou um modelo."""

    total: int
    encontrou: int
    nao_encontrei: int
    erros: int
    tempo_medio_ms: float | None
    tempo_p95_ms: float | None
    tokens_entrada: int
    tokens_saida: int
    custo_usd: Decimal


@dataclass(frozen=True)
class ResumoDia:
    dia: date
    metricas: MetricasGrupo


@dataclass(frozen=True)
class ResumoModelo:
    modelo: str
    metricas: MetricasGrupo


@dataclass(frozen=True)
class ResumoMonitoramento:
    dias: int
    data_inicio: date
    data_fim: date
    geral: MetricasGrupo
    por_dia: list[ResumoDia]
    por_modelo: list[ResumoModelo]


def _coluna_existe(conexao: psycopg.Connection, tabela: str, coluna: str) -> bool:
    linha = conexao.execute(
        """
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = %s
          AND column_name = %s
        """,
        (tabela, coluna),
    ).fetchone()
    return linha is not None


def _intervalo_dias_fortaleza(
    dias: int,
    referencia: datetime | None = None,
) -> tuple[date, date, datetime, datetime]:
    if dias < 1:
        raise ValueError("O número de dias deve ser maior ou igual a 1.")

    agora = (
        referencia.astimezone(FUSO_FORTALEZA)
        if referencia is not None
        else datetime.now(FUSO_FORTALEZA)
    )
    inicio_hoje = agora.replace(hour=0, minute=0, second=0, microsecond=0)
    inicio = inicio_hoje - timedelta(days=dias - 1)
    fim = inicio_hoje + timedelta(days=1)
    return inicio.date(), agora.date(), inicio, fim


def _expressao_erro(tem_coluna_erro: bool) -> str:
    # Mantém compatibilidade antes e depois da migração 004 (que adiciona a coluna erro).
    if tem_coluna_erro:
        return "((erro IS NOT NULL AND btrim(erro) <> '') OR resposta IS NULL)"
    return "(resposta IS NULL)"


def _construir_metricas(linha: tuple) -> MetricasGrupo:
    return MetricasGrupo(
        total=int(linha[0] or 0),
        encontrou=int(linha[1] or 0),
        nao_encontrei=int(linha[2] or 0),
        erros=int(linha[3] or 0),
        tempo_medio_ms=round(float(linha[4]), 1) if linha[4] is not None else None,
        tempo_p95_ms=round(float(linha[5]), 1) if linha[5] is not None else None,
        tokens_entrada=int(linha[6] or 0),
        tokens_saida=int(linha[7] or 0),
        custo_usd=Decimal(str(linha[8] or 0)),
    )


def gerar_resumo(
    conexao: psycopg.Connection,
    *,
    dias: int = 7,
    referencia: datetime | None = None,
) -> ResumoMonitoramento:
    """Consulta a tabela consultas e agrega métricas gerais, por dia e por modelo."""
    data_inicio, data_fim, inicio_dt, fim_dt = _intervalo_dias_fortaleza(dias, referencia)
    tem_coluna_erro = _coluna_existe(conexao, "consultas", "erro")
    expr_erro = _expressao_erro(tem_coluna_erro)

    selecao_metricas = f"""
        COUNT(*) AS total,
        COUNT(*) FILTER (WHERE encontrou AND NOT {expr_erro}) AS encontrou,
        COUNT(*) FILTER (WHERE NOT encontrou AND NOT {expr_erro}) AS nao_encontrei,
        COUNT(*) FILTER (WHERE {expr_erro}) AS erros,
        AVG(tempo_ms) AS tempo_medio_ms,
        percentile_cont(0.95) WITHIN GROUP (ORDER BY tempo_ms) AS tempo_p95_ms,
        COALESCE(SUM(tokens_entrada), 0) AS tokens_entrada,
        COALESCE(SUM(tokens_saida), 0) AS tokens_saida,
        COALESCE(SUM(custo), 0) AS custo_usd
    """

    linha_geral = conexao.execute(
        f"""
        SELECT {selecao_metricas}
        FROM consultas
        WHERE criado_em >= %s AND criado_em < %s
        """,
        (inicio_dt, fim_dt),
    ).fetchone()
    geral = _construir_metricas(linha_geral)

    linhas_dia = conexao.execute(
        f"""
        SELECT
            (criado_em AT TIME ZONE 'America/Fortaleza')::date AS dia,
            {selecao_metricas}
        FROM consultas
        WHERE criado_em >= %s AND criado_em < %s
        GROUP BY dia
        ORDER BY dia ASC
        """,
        (inicio_dt, fim_dt),
    ).fetchall()
    por_dia = [ResumoDia(dia=linha[0], metricas=_construir_metricas(linha[1:])) for linha in linhas_dia]

    linhas_modelo = conexao.execute(
        f"""
        SELECT
            COALESCE(NULLIF(btrim(modelo), ''), '(sem modelo)') AS modelo_nome,
            {selecao_metricas}
        FROM consultas
        WHERE criado_em >= %s AND criado_em < %s
        GROUP BY modelo_nome
        ORDER BY total DESC, modelo_nome ASC
        """,
        (inicio_dt, fim_dt),
    ).fetchall()
    por_modelo = [
        ResumoModelo(modelo=str(linha[0]), metricas=_construir_metricas(linha[1:]))
        for linha in linhas_modelo
    ]

    return ResumoMonitoramento(
        dias=dias,
        data_inicio=data_inicio,
        data_fim=data_fim,
        geral=geral,
        por_dia=por_dia,
        por_modelo=por_modelo,
    )


def _fmt_ms(valor: float | None) -> str:
    if valor is None:
        return "-"
    return f"{valor:.1f} ms"


def _fmt_usd(valor: Decimal) -> str:
    return f"US$ {valor:.6f}"


def formatar_resumo(resumo: ResumoMonitoramento) -> str:
    """Formata o resumo de monitoramento em texto legível para o terminal."""
    g = resumo.geral
    linhas = [
        f"Resumo de consultas — últimos {resumo.dias} dia(s) "
        f"({resumo.data_inicio.isoformat()} a {resumo.data_fim.isoformat()}, America/Fortaleza)",
        "",
        "Geral:",
        f"  Total: {g.total} | Encontrou: {g.encontrou} | "
        f'Não encontrei: {g.nao_encontrei} | Erros: {g.erros}',
        f"  Tempo médio: {_fmt_ms(g.tempo_medio_ms)} | Tempo p95: {_fmt_ms(g.tempo_p95_ms)}",
        f"  Tokens entrada: {g.tokens_entrada} | Tokens saída: {g.tokens_saida} | "
        f"Custo: {_fmt_usd(g.custo_usd)}",
        "",
        "Por dia:",
    ]

    if not resumo.por_dia:
        linhas.append("  Nenhuma consulta no período.")
    else:
        linhas.append(
            "  Dia         | Total | Não enc. | Erros | Médio     | p95       | "
            "Tok. ent. | Tok. saí. | Custo"
        )
        for item in resumo.por_dia:
            m = item.metricas
            linhas.append(
                f"  {item.dia.isoformat()}  | {m.total:5d} | {m.nao_encontrei:8d} | "
                f"{m.erros:5d} | {_fmt_ms(m.tempo_medio_ms):9s} | {_fmt_ms(m.tempo_p95_ms):9s} | "
                f"{m.tokens_entrada:9d} | {m.tokens_saida:9d} | {_fmt_usd(m.custo_usd)}"
            )

    linhas.append("")
    linhas.append("Por modelo:")
    if not resumo.por_modelo:
        linhas.append("  Nenhuma consulta no período.")
    else:
        linhas.append(
            "  Modelo                    | Total | Não enc. | Erros | Médio     | p95       | "
            "Tok. ent. | Tok. saí. | Custo"
        )
        for item in resumo.por_modelo:
            m = item.metricas
            nome = item.modelo[:25]
            linhas.append(
                f"  {nome:25s} | {m.total:5d} | {m.nao_encontrei:8d} | "
                f"{m.erros:5d} | {_fmt_ms(m.tempo_medio_ms):9s} | {_fmt_ms(m.tempo_p95_ms):9s} | "
                f"{m.tokens_entrada:9d} | {m.tokens_saida:9d} | {_fmt_usd(m.custo_usd)}"
            )

    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Mostra resumo de uso, latência, erros, tokens e custo das consultas."
    )
    parser.add_argument(
        "--dias",
        type=int,
        default=7,
        help="Quantidade de dias (incluindo hoje) no fuso America/Fortaleza. Padrão: 7.",
    )
    args = parser.parse_args(argv)
    if args.dias < 1:
        parser.error("--dias deve ser maior ou igual a 1.")

    url = carregar_configuracoes().DATABASE_URL
    with obter_conexao(url, registrar_vetor=False, timeout_segundos=5) as conexao:
        resumo = gerar_resumo(conexao, dias=args.dias)

    print(formatar_resumo(resumo))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
