"""Remove diários oficiais fora da janela de retenção configurada.

Uso:
    python -m app.coleta.limpar_antigos --dias 90 --simular
    python -m app.coleta.limpar_antigos --dias 90
"""

import argparse
from dataclasses import dataclass
from datetime import date, timedelta

import psycopg

from app.config import carregar_configuracoes
from app.db import obter_conexao


@dataclass(frozen=True)
class RelatorioLimpeza:
    """Resumo de quantos registros seriam ou foram removidos."""

    data_corte: date
    dias: int
    simulacao: bool
    diarios: int
    paginas: int
    trechos: int

    def formatar(self) -> str:
        acao = "Seriam removidos (simulação)" if self.simulacao else "Removidos"
        return "\n".join(
            [
                f"Limpeza de diários anteriores a {self.data_corte.isoformat()} "
                f"(janela: {self.dias} dias):",
                f"  {acao}:",
                f"    diarios: {self.diarios}",
                f"    paginas: {self.paginas}",
                f"    trechos: {self.trechos}",
            ]
        )


def limpar_diarios_antigos(
    conexao: psycopg.Connection,
    *,
    dias: int = 90,
    referencia: date | None = None,
    simular: bool = False,
) -> RelatorioLimpeza:
    """Apaga (ou apenas conta, em simulação) diários com `data < hoje - dias`.

    As tabelas `paginas` e `trechos` usam `ON DELETE CASCADE` a partir de `diarios`.
    """
    if dias < 1:
        raise ValueError("dias deve ser maior ou igual a 1.")

    data_corte = (referencia or date.today()) - timedelta(days=dias)

    with conexao.transaction():
        total_diarios = int(
            conexao.execute(
                "SELECT COUNT(*) FROM diarios WHERE data < %s",
                (data_corte,),
            ).fetchone()[0]
        )
        total_paginas = int(
            conexao.execute(
                """
                SELECT COUNT(*)
                FROM paginas p
                JOIN diarios d ON d.id = p.diario_id
                WHERE d.data < %s
                """,
                (data_corte,),
            ).fetchone()[0]
        )
        total_trechos = int(
            conexao.execute(
                """
                SELECT COUNT(*)
                FROM trechos t
                JOIN paginas p ON p.id = t.pagina_id
                JOIN diarios d ON d.id = p.diario_id
                WHERE d.data < %s
                """,
                (data_corte,),
            ).fetchone()[0]
        )

        if not simular and total_diarios > 0:
            conexao.execute("DELETE FROM diarios WHERE data < %s", (data_corte,))

    return RelatorioLimpeza(
        data_corte=data_corte,
        dias=dias,
        simulacao=simular,
        diarios=total_diarios,
        paginas=total_paginas,
        trechos=total_trechos,
    )


def _criar_parser(dias_padrao: int) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Apaga diários oficiais mais antigos que a janela de dias."
    )
    parser.add_argument(
        "--dias",
        type=int,
        default=dias_padrao,
        help=f"Manter diários dos últimos N dias (padrão: {dias_padrao}).",
    )
    parser.add_argument(
        "--simular",
        action="store_true",
        help="Apenas conta o que seria removido, sem apagar dados.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    config = carregar_configuracoes()
    args = _criar_parser(config.JANELA_DIAS).parse_args(argv)
    if args.dias < 1:
        print("Erro: --dias deve ser maior ou igual a 1.")
        return 2

    with obter_conexao(config.DATABASE_URL, registrar_vetor=False) as conexao:
        relatorio = limpar_diarios_antigos(
            conexao,
            dias=args.dias,
            simular=args.simular,
        )
    print(relatorio.formatar())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
