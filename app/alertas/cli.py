"""CLI para cadastrar, listar e desativar temas e gerar alertas manualmente.

Uso:
    python -m app.alertas.cli cadastrar --email pessoa@example.com --descricao "concursos públicos"
    python -m app.alertas.cli listar [--todos]
    python -m app.alertas.cli desativar --id 1
    python -m app.alertas.cli gerar [--limiar 0.5]
"""

from __future__ import annotations

import argparse
import sys

import psycopg

from app.alertas.gerar import gerar_alertas
from app.alertas.temas import cadastrar_tema, desativar_tema, listar_temas
from app.busca import embeddings
from app.config import carregar_configuracoes
from app.db import obter_conexao
from app.llm import criar_llm


def _criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Gerencia temas de alerta do Diário Aberto.")
    sub = parser.add_subparsers(dest="comando", required=True)

    cmd_cadastrar = sub.add_parser("cadastrar", help="Cadastra um tema ativo para alertas.")
    cmd_cadastrar.add_argument("--email", required=True, help="E-mail que receberá os alertas.")
    cmd_cadastrar.add_argument("--descricao", required=True, help="Descrição do tema.")

    cmd_listar = sub.add_parser("listar", help="Lista temas cadastrados.")
    cmd_listar.add_argument(
        "--todos",
        action="store_true",
        help="Inclui temas desativados.",
    )

    cmd_desativar = sub.add_parser("desativar", help="Desativa um tema pelo id.")
    cmd_desativar.add_argument("--id", type=int, required=True, help="ID do tema.")

    cmd_gerar = sub.add_parser("gerar", help="Executa uma rodada de geração de alertas.")
    cmd_gerar.add_argument(
        "--limiar",
        type=float,
        default=None,
        help="Similaridade mínima (padrão: valor de ALERTAS_LIMIAR_SIMILARIDADE).",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    args = _criar_parser().parse_args(argv)
    config = carregar_configuracoes()

    try:
        with obter_conexao(config.DATABASE_URL) as conn:
            if args.comando == "cadastrar":
                tema = cadastrar_tema(conn, args.email, args.descricao)
                print(
                    f"Tema cadastrado: id={tema.id} | email={tema.email} | "
                    f"descricao={tema.descricao}"
                )
                return 0

            if args.comando == "listar":
                temas = listar_temas(conn, apenas_ativos=not args.todos)
                if not temas:
                    print("Nenhum tema cadastrado.")
                    return 0
                for tema in temas:
                    estado = "ativo" if tema.ativo else "inativo"
                    print(f"[{tema.id}] ({estado}) {tema.email} — {tema.descricao}")
                return 0

            if args.comando == "desativar":
                if desativar_tema(conn, args.id):
                    print(f"Tema {args.id} desativado.")
                    return 0
                print(f"Tema {args.id} não encontrado.", file=sys.stderr)
                return 1

            if args.comando == "gerar":
                limiar = (
                    args.limiar
                    if args.limiar is not None
                    else getattr(config, "ALERTAS_LIMIAR_SIMILARIDADE", config.LIMIAR_SIMILARIDADE)
                )
                llm = criar_llm(config)
                relatorio = gerar_alertas(conn, llm=llm, limiar_similaridade=limiar)
                print(
                    "Alertas processados: "
                    f"temas_ativos={relatorio.temas_ativos}, "
                    f"pares_avaliados={relatorio.pares_avaliados}, "
                    f"alertas_criados={relatorio.alertas_criados}, "
                    f"descartados={relatorio.descartados}, "
                    f"falhas_llm={relatorio.falhas_llm}"
                )
                return 0
    except embeddings.ErroAcessoModelo as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1
    except ValueError as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1
    except (psycopg.Error, OSError) as erro:
        print(f"Erro ao acessar o banco de dados: {erro}", file=sys.stderr)
        return 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
