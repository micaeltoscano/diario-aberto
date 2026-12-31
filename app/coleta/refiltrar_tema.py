"""Reaplica o filtro de tema às páginas já gravadas no banco.

Uso:
    python -m app.coleta.refiltrar_tema --simular
    python -m app.coleta.refiltrar_tema --fonte sigpub --simular
    python -m app.coleta.refiltrar_tema --fonte sigpub
    python -m app.coleta.refiltrar_tema

Nunca altera páginas de Maceió coletadas pelo Querido Diário
(fonte='querido_diario' e territorio_id='2704302'), usadas pela avaliação.
"""

import argparse
from dataclasses import dataclass

import psycopg

from app.coleta.gravar import reconstruir_texto_pagina
from app.coleta.tema import pagina_do_tema
from app.config import carregar_configuracoes
from app.db import obter_conexao, obter_url_banco_direta

FONTE_PROTEGIDA = "querido_diario"
TERRITORIO_PROTEGIDO = "2704302"
TABELAS_AFETADAS = ("diarios", "paginas", "trechos")


@dataclass(frozen=True)
class TamanhosBanco:
    """Tamanho total (em bytes) das tabelas afetadas e do banco."""

    diarios_bytes: int
    paginas_bytes: int
    trechos_bytes: int
    banco_bytes: int

    def formatar_mb(self) -> str:
        mb = 1024 * 1024
        return (
            f"diarios={self.diarios_bytes / mb:.2f} MB, "
            f"paginas={self.paginas_bytes / mb:.2f} MB, "
            f"trechos={self.trechos_bytes / mb:.2f} MB, "
            f"banco={self.banco_bytes / mb:.2f} MB"
        )


@dataclass(frozen=True)
class RelatorioRefiltragem:
    """Resumo da refiltragem de tema."""

    fonte: str | None
    simulacao: bool
    paginas_analisadas: int
    paginas_mantidas: int
    paginas_removidas: int
    trechos_antes: int
    trechos_removidos: int
    trechos_depois: int
    diarios_afetados: int
    diarios_sem_tema: int
    tamanhos_antes: TamanhosBanco | None = None
    tamanhos_depois: TamanhosBanco | None = None

    def formatar(self) -> str:
        alvo = f"fonte={self.fonte}" if self.fonte else "todas as fontes (exceto Maceió/QD)"
        acao = "Seriam removidas (simulação)" if self.simulacao else "Removidas"
        linhas = [
            f"Refiltragem de tema ({alvo}):",
            f"  paginas_analisadas: {self.paginas_analisadas}",
            f"  paginas_mantidas:   {self.paginas_mantidas}",
            f"  {acao}:",
            f"    paginas:          {self.paginas_removidas}",
            f"    trechos:          {self.trechos_removidos} "
            f"(antes={self.trechos_antes}, depois={self.trechos_depois})",
            f"    diarios_afetados: {self.diarios_afetados}",
            f"    diarios_sem_tema: {self.diarios_sem_tema}",
        ]
        if self.tamanhos_antes is not None:
            linhas.append(f"  tamanho_antes:  {self.tamanhos_antes.formatar_mb()}")
        if self.tamanhos_depois is not None:
            linhas.append(f"  tamanho_depois: {self.tamanhos_depois.formatar_mb()}")
        return "\n".join(linhas)


def medir_tamanhos(conexao: psycopg.Connection) -> TamanhosBanco:
    """Mede o tamanho em disco (com índices e TOAST) das tabelas afetadas e do banco."""
    diarios = int(conexao.execute("SELECT pg_total_relation_size('diarios')").fetchone()[0])
    paginas = int(conexao.execute("SELECT pg_total_relation_size('paginas')").fetchone()[0])
    trechos = int(conexao.execute("SELECT pg_total_relation_size('trechos')").fetchone()[0])
    banco = int(conexao.execute("SELECT pg_database_size(current_database())").fetchone()[0])
    return TamanhosBanco(
        diarios_bytes=diarios,
        paginas_bytes=paginas,
        trechos_bytes=trechos,
        banco_bytes=banco,
    )


def _montar_filtro_diarios(fonte: str | None) -> tuple[str, list[object]]:
    condicoes = [
        "NOT (COALESCE(d.fonte, %s) = %s AND d.territorio_id = %s)",
    ]
    parametros: list[object] = [FONTE_PROTEGIDA, FONTE_PROTEGIDA, TERRITORIO_PROTEGIDO]
    if fonte is not None:
        condicoes.append("d.fonte = %s")
        parametros.append(fonte)
    return " AND ".join(condicoes), parametros


def refiltrar_tema(
    conexao: psycopg.Connection,
    *,
    fonte: str | None = None,
    simular: bool = False,
) -> RelatorioRefiltragem:
    """Reaplica `pagina_do_tema` às páginas gravadas (exceto Maceió/Querido Diário).

    Apaga páginas que não passam mais no filtro (trechos caem em cascata) e marca
    diários que ficarem sem páginas como `sem_tema`.
    """
    fonte_limpa = fonte.strip() if fonte else None
    if fonte_limpa == "":
        fonte_limpa = None

    where_sql, parametros = _montar_filtro_diarios(fonte_limpa)
    tamanhos_antes = medir_tamanhos(conexao)

    with conexao.transaction():
        linhas = conexao.execute(
            f"""
            SELECT p.id, p.diario_id,
                   COALESCE(array_agg(t.texto ORDER BY t.ordem) FILTER (WHERE t.id IS NOT NULL), ARRAY[]::text[]) AS textos_trechos,
                   COUNT(t.id) AS qtd_trechos
            FROM paginas p
            JOIN diarios d ON d.id = p.diario_id
            LEFT JOIN trechos t ON t.pagina_id = p.id
            WHERE {where_sql}
            GROUP BY p.id, p.diario_id
            ORDER BY p.id
            """,
            parametros,
        ).fetchall()

        ids_remover: list[int] = []
        diarios_tocados: set[int] = set()
        paginas_por_diario_restantes: dict[int, int] = {}
        trechos_antes = 0
        trechos_removidos = 0

        for pagina_id, diario_id, textos_trechos, qtd_trechos in linhas:
            pagina_id_int = int(pagina_id)
            diario_id_int = int(diario_id)
            qtd_int = int(qtd_trechos)
            trechos_antes += qtd_int
            paginas_por_diario_restantes.setdefault(diario_id_int, 0)
            texto = reconstruir_texto_pagina(textos_trechos or [])

            if pagina_do_tema(texto):
                paginas_por_diario_restantes[diario_id_int] += 1
            else:
                ids_remover.append(pagina_id_int)
                diarios_tocados.add(diario_id_int)
                trechos_removidos += qtd_int

        diarios_sem_tema_ids = sorted(
            diario_id
            for diario_id in diarios_tocados
            if paginas_por_diario_restantes.get(diario_id, 0) == 0
        )

        if not simular and ids_remover:
            conexao.execute(
                "DELETE FROM paginas WHERE id = ANY(%s)",
                (ids_remover,),
            )
            if diarios_sem_tema_ids:
                conexao.execute(
                    """
                    UPDATE diarios d
                    SET situacao = 'sem_tema'
                    WHERE d.id = ANY(%s)
                      AND NOT EXISTS (
                          SELECT 1 FROM paginas p WHERE p.diario_id = d.id
                      )
                    """,
                    (diarios_sem_tema_ids,),
                )

    paginas_analisadas = len(linhas)
    paginas_removidas = len(ids_remover)
    return RelatorioRefiltragem(
        fonte=fonte_limpa,
        simulacao=simular,
        paginas_analisadas=paginas_analisadas,
        paginas_mantidas=paginas_analisadas - paginas_removidas,
        paginas_removidas=paginas_removidas,
        trechos_antes=trechos_antes,
        trechos_removidos=trechos_removidos,
        trechos_depois=trechos_antes - trechos_removidos,
        diarios_afetados=len(diarios_tocados),
        diarios_sem_tema=len(diarios_sem_tema_ids),
        tamanhos_antes=tamanhos_antes,
        tamanhos_depois=None,
    )


def executar_vacuum_analyze(database_url: str) -> TamanhosBanco:
    """Executa VACUUM ANALYZE nas tabelas afetadas (exige autocommit)."""
    with psycopg.connect(database_url, autocommit=True, connect_timeout=5) as conexao:
        for tabela in TABELAS_AFETADAS:
            conexao.execute(f"VACUUM ANALYZE {tabela}")
        return medir_tamanhos(conexao)


def _criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Reaplica o filtro de tema às páginas já gravadas (nunca em Maceió/querido_diario)."
        )
    )
    parser.add_argument(
        "--fonte",
        type=str,
        default=None,
        help="Filtra apenas diários de uma fonte específica (ex.: sigpub, dom_sc).",
    )
    parser.add_argument(
        "--simular",
        action="store_true",
        help="Apenas mostra o que seria removido, sem alterar o banco.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    config = carregar_configuracoes()
    args = _criar_parser().parse_args(argv)
    url = obter_url_banco_direta(config.DATABASE_URL)

    with obter_conexao(url, registrar_vetor=False) as conexao:
        relatorio = refiltrar_tema(
            conexao,
            fonte=args.fonte,
            simular=args.simular,
        )

    if not args.simular and relatorio.paginas_removidas > 0:
        tamanhos_depois = executar_vacuum_analyze(url)
        relatorio = RelatorioRefiltragem(
            fonte=relatorio.fonte,
            simulacao=relatorio.simulacao,
            paginas_analisadas=relatorio.paginas_analisadas,
            paginas_mantidas=relatorio.paginas_mantidas,
            paginas_removidas=relatorio.paginas_removidas,
            trechos_antes=relatorio.trechos_antes,
            trechos_removidos=relatorio.trechos_removidos,
            trechos_depois=relatorio.trechos_depois,
            diarios_afetados=relatorio.diarios_afetados,
            diarios_sem_tema=relatorio.diarios_sem_tema,
            tamanhos_antes=relatorio.tamanhos_antes,
            tamanhos_depois=tamanhos_depois,
        )

    print(relatorio.formatar())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
