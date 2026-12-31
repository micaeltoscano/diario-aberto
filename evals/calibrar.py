"""Analisa o resultado da etapa de busca e sugere um limiar de similaridade.

Uso:
    uv run --no-sync python -m evals.calibrar
    uv run --no-sync python -m evals.calibrar --resultado evals/resultados/<arquivo>.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path
from typing import Any

DIR_RESULTADOS_PADRAO = Path("evals/resultados")


def encontrar_ultimo_resultado_busca(diretorio: Path) -> Path:
    """Encontra o JSON de busca mais recente no diretório de resultados."""
    arquivos = sorted(diretorio.glob("*_busca_*.json"))
    if not arquivos:
        raise FileNotFoundError(
            f"Nenhum arquivo de resultado da etapa 'busca' encontrado em {diretorio}."
        )
    return arquivos[-1]


def _estatisticas(valores: list[float]) -> dict[str, float | int | None]:
    if not valores:
        return {"n": 0, "min": None, "mediana": None, "media": None, "max": None}
    return {
        "n": len(valores),
        "min": round(min(valores), 4),
        "mediana": round(statistics.median(valores), 4),
        "media": round(statistics.fmean(valores), 4),
        "max": round(max(valores), 4),
    }


def sugerir_limiar(resultado_busca: dict[str, Any]) -> dict[str, Any]:
    """Calcula estatísticas e sugere um limiar separando perguntas com e sem resposta.

    Critério simples: escolhe o limiar que maximiza o número total de acertos
    (com resposta >= limiar e sem resposta < limiar). Em caso de empate,
    prefere o limiar que bloqueia mais perguntas sem resposta; persistindo o
    empate, usa o ponto médio do intervalo empatado.
    """
    if resultado_busca.get("etapa") != "busca":
        raise ValueError("O arquivo informado não é um resultado da etapa 'busca'.")

    sims_com: list[float] = []
    sims_sem: list[float] = []
    for item in resultado_busca.get("itens", []):
        valor = item.get("melhor_similaridade")
        sim = float(valor) if valor is not None else 0.0
        if item.get("tem_resposta"):
            sims_com.append(sim)
        else:
            sims_sem.append(sim)

    if not sims_com or not sims_sem:
        raise ValueError("São necessárias perguntas com e sem resposta para calibrar o limiar.")

    valores_ordenados = sorted(set(sims_com + sims_sem))
    candidatos: list[float] = [max(0.0, valores_ordenados[0] - 0.01)]
    for a, b in zip(valores_ordenados, valores_ordenados[1:]):
        candidatos.append((a + b) / 2.0)
    candidatos.append(min(1.0, valores_ordenados[-1] + 0.01))

    melhor_chave: tuple[int, int] | None = None
    melhores_limiares: list[float] = []
    avaliacoes: list[dict[str, Any]] = []

    for limiar in candidatos:
        acertos_com = sum(1 for s in sims_com if s >= limiar)
        acertos_sem = sum(1 for s in sims_sem if s < limiar)
        total = acertos_com + acertos_sem
        avaliacoes.append(
            {
                "limiar": round(limiar, 4),
                "com_resposta_aceitas": acertos_com,
                "sem_resposta_bloqueadas": acertos_sem,
                "total_acertos": total,
            }
        )
        chave = (total, acertos_sem)
        if melhor_chave is None or chave > melhor_chave:
            melhor_chave = chave
            melhores_limiares = [limiar]
        elif chave == melhor_chave:
            melhores_limiares.append(limiar)

    limiar_sugerido = round(statistics.fmean(melhores_limiares), 4)
    com_aceitas = sum(1 for s in sims_com if s >= limiar_sugerido)
    sem_bloqueadas = sum(1 for s in sims_sem if s < limiar_sugerido)

    return {
        "limiar_sugerido": limiar_sugerido,
        "com_resposta_aceitas": com_aceitas,
        "total_com_resposta": len(sims_com),
        "sem_resposta_bloqueadas": sem_bloqueadas,
        "total_sem_resposta": len(sims_sem),
        "estatisticas_com_resposta": _estatisticas(sims_com),
        "estatisticas_sem_resposta": _estatisticas(sims_sem),
        "valores_com_resposta": [round(s, 4) for s in sorted(sims_com)],
        "valores_sem_resposta": [round(s, 4) for s in sorted(sims_sem)],
        "aviso": (
            "Atenção: este limiar foi calculado na MESMA amostra usada para medir "
            "a qualidade (risco de superajuste). Valide em perguntas novas antes de fixar."
        ),
    }


def _ler_argumentos(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Sugere um limiar de similaridade a partir do resultado da busca."
    )
    parser.add_argument(
        "--resultado",
        type=Path,
        default=None,
        help="Caminho para o JSON da etapa 'busca' (padrão: o mais recente em evals/resultados).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _ler_argumentos(argv)
    try:
        caminho = args.resultado or encontrar_ultimo_resultado_busca(DIR_RESULTADOS_PADRAO)
        dados = json.loads(caminho.read_text(encoding="utf-8"))
        relatorio = sugerir_limiar(dados)
    except (FileNotFoundError, ValueError, json.JSONDecodeError) as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1

    print(f"Arquivo analisado: {caminho}")
    print(f"Com resposta ({relatorio['total_com_resposta']}): {relatorio['estatisticas_com_resposta']}")
    print(f"  valores: {relatorio['valores_com_resposta']}")
    print(f"Sem resposta ({relatorio['total_sem_resposta']}): {relatorio['estatisticas_sem_resposta']}")
    print(f"  valores: {relatorio['valores_sem_resposta']}")
    print(f"Limiar sugerido: {relatorio['limiar_sugerido']:.4f}")
    print(
        f"  com resposta acima/igual ao limiar: "
        f"{relatorio['com_resposta_aceitas']}/{relatorio['total_com_resposta']}"
    )
    print(
        f"  sem resposta abaixo do limiar: "
        f"{relatorio['sem_resposta_bloqueadas']}/{relatorio['total_sem_resposta']}"
    )
    print(relatorio["aviso"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
