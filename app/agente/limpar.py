"""Rotina de limpeza de registros antigos da tabela consultas (retenção padrão: 30 dias)."""

import argparse
from datetime import datetime, timedelta, timezone

import psycopg

from app.config import carregar_configuracoes
from app.db import obter_conexao


def limpar_consultas_antigas(
    conexao: psycopg.Connection,
    *,
    dias: int = 30,
    agora: datetime | None = None,
) -> int:
    """Apaga registros de consultas mais antigos que `dias` e retorna quantos foram removidos."""
    if dias <= 0:
        raise ValueError("O número de dias para limpeza deve ser maior que zero.")

    instante = agora if agora is not None else datetime.now(timezone.utc)
    if instante.tzinfo is None:
        instante = instante.replace(tzinfo=timezone.utc)
    corte = instante - timedelta(days=dias)

    cursor = conexao.execute(
        "DELETE FROM consultas WHERE criado_em < %s",
        (corte,),
    )
    conexao.commit()
    return cursor.rowcount


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Apaga registros da tabela consultas com mais de 30 dias."
    )
    config = carregar_configuracoes()
    parser.add_argument(
        "--dias",
        type=int,
        default=config.DIAS_RETENCAO_CONSULTAS,
        help="Remove registros mais antigos que este número de dias (padrão: 30).",
    )
    args = parser.parse_args()

    with obter_conexao(config.DATABASE_URL, registrar_vetor=False) as conexao:
        removidos = limpar_consultas_antigas(conexao, dias=args.dias)

    print(f"{removidos} registro(s) com mais de {args.dias} dia(s) removido(s) de consultas.")


if __name__ == "__main__":
    main()
