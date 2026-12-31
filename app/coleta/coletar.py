"""Coleta de diários oficiais, extração por página e gravação de trechos no banco.

Uso:
    python -m app.coleta.coletar --desde 2026-10-01 --ate 2026-12-30 --busca "concurso público"
"""

import argparse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
import logging
from typing import Protocol

from app.config import carregar_configuracoes
from app.db import obter_conexao
from app.coleta.fonte import ClienteQueridoDiario, DiarioEncontrado
from app.coleta.gravar import gravar_diario
from app.coleta.municipios import obter_municipio
from app.coleta.pdf import PaginaExtraida, baixar_pdf, calcular_hash, extrair_paginas
from app.coleta.trechos import (
    SOBREPOSICAO_PADRAO,
    TAMANHO_ALVO_PADRAO,
)

logger = logging.getLogger(__name__)


class FonteDiarios(Protocol):
    """Interface mínima aceita pela coleta (facilita testes sem rede)."""

    def buscar_diarios(
        self,
        territorio_id: str,
        data_inicio: date,
        data_fim: date,
        *,
        busca: str | None = None,
    ) -> list[DiarioEncontrado]: ...


@dataclass
class RelatorioColeta:
    """Resumo final de uma execução da coleta."""

    encontrados: int = 0
    novos: int = 0
    repetidos: int = 0
    sem_texto: int = 0
    sem_tema: int = 0
    falhas: int = 0
    paginas_gravadas: int = 0
    trechos_gravados: int = 0
    erros: list[str] = field(default_factory=list)

    def formatar(self) -> str:
        linhas = [
            "Relatório da coleta:",
            f"  encontrados: {self.encontrados}",
            f"  novos: {self.novos}",
            f"  repetidos: {self.repetidos}",
            f"  sem_texto: {self.sem_texto}",
            f"  sem_tema: {self.sem_tema}",
            f"  falhas: {self.falhas}",
            f"  paginas_gravadas: {self.paginas_gravadas}",
            f"  trechos_gravados: {self.trechos_gravados}",
        ]
        if self.erros:
            linhas.append("  erros:")
            for erro in self.erros:
                linhas.append(f"    - {erro}")
        return "\n".join(linhas)


def coletar_periodo(
    data_inicio: date,
    data_fim: date,
    *,
    busca: str | None = None,
    territorio_id: str | None = None,
    uf: str | None = None,
    fonte_nome: str = "querido_diario",
    filtrar_tema: bool = False,
    database_url: str | None = None,
    fonte: FonteDiarios | None = None,
    baixar_pdf_fn: Callable[[str], bytes] = baixar_pdf,
    extrair_paginas_fn: Callable[[bytes], list[PaginaExtraida]] = extrair_paginas,
    tamanho_trecho: int = TAMANHO_ALVO_PADRAO,
    sobreposicao_trecho: int = SOBREPOSICAO_PADRAO,
) -> RelatorioColeta:
    """Coleta diários do período e grava diários, páginas e trechos (sem embedding).

    Por padrão mantém `filtrar_tema=False` para preservar o comportamento antigo de
    um único município (Maceió) usado na avaliação. Cada diário é salvo em uma
    transação própria: se um falhar, os demais continuam. Executar novamente para
    o mesmo período não duplica diários, páginas nem trechos.
    """
    if data_inicio > data_fim:
        raise ValueError("data_inicio não pode ser maior que data_fim.")

    config = carregar_configuracoes()
    territorio = territorio_id or config.TERRITORIO_ID
    url_banco = database_url or config.DATABASE_URL

    if fonte is None:
        with ClienteQueridoDiario(url_base=config.QUERIDO_DIARIO_URL) as cliente:
            diarios = cliente.buscar_diarios(
                territorio,
                data_inicio,
                data_fim,
                busca=busca,
            )
    else:
        diarios = fonte.buscar_diarios(
            territorio,
            data_inicio,
            data_fim,
            busca=busca,
        )

    relatorio = RelatorioColeta(encontrados=len(diarios))
    if not diarios:
        return relatorio

    cache_uf: dict[str, str] = {}
    with obter_conexao(url_banco, registrar_vetor=False) as conexao:
        for diario in diarios:
            try:
                logger.info("Processando diário %s (%s)", diario.data.isoformat(), diario.url)
                conteudo_pdf = baixar_pdf_fn(diario.url)
                hash_pdf = calcular_hash(conteudo_pdf)
                paginas = extrair_paginas_fn(conteudo_pdf)
                com_texto = [pagina for pagina in paginas if pagina.texto.strip()]

                uf_diario = uf
                if uf_diario is None:
                    if diario.territorio_id not in cache_uf:
                        registro = obter_municipio(conexao, diario.territorio_id)
                        if registro is not None:
                            cache_uf[diario.territorio_id] = registro.uf
                        elif diario.territorio_id == "2704302":
                            cache_uf[diario.territorio_id] = "AL"
                        else:
                            cache_uf[diario.territorio_id] = ""
                    uf_diario = cache_uf[diario.territorio_id]

                resultado = gravar_diario(
                    conexao,
                    fonte=fonte_nome,
                    territorio_id=diario.territorio_id,
                    municipio=diario.municipio,
                    uf=uf_diario,
                    data=diario.data,
                    url=diario.url,
                    hash=hash_pdf,
                    paginas=paginas,
                    edicao=diario.edicao,
                    extra=diario.extra,
                    filtrar_tema=filtrar_tema,
                    tamanho_trecho=tamanho_trecho,
                    sobreposicao_trecho=sobreposicao_trecho,
                )

                if not resultado.novo:
                    relatorio.repetidos += 1
                elif not com_texto:
                    relatorio.sem_texto += 1
                elif resultado.paginas_gravadas == 0:
                    relatorio.sem_tema += 1
                else:
                    relatorio.paginas_gravadas += resultado.paginas_gravadas
                    relatorio.trechos_gravados += resultado.trechos_gravados
                    relatorio.novos += 1
            except Exception as erro:
                relatorio.falhas += 1
                mensagem = (
                    f"{diario.data.isoformat()} ({diario.url}): "
                    f"{type(erro).__name__}: {erro}"
                )
                relatorio.erros.append(mensagem)
                logger.warning("Falha no diário: %s", mensagem)

    return relatorio


def _criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Coleta diários oficiais do Querido Diário e salva páginas e trechos."
    )
    parser.add_argument(
        "--desde",
        required=True,
        type=date.fromisoformat,
        help="Data inicial no formato AAAA-MM-DD.",
    )
    parser.add_argument(
        "--ate",
        required=True,
        type=date.fromisoformat,
        help="Data final no formato AAAA-MM-DD.",
    )
    parser.add_argument(
        "--busca",
        default=None,
        help="Texto opcional para filtrar diários (querystring).",
    )
    parser.add_argument(
        "--filtrar-tema",
        action="store_true",
        help="Grava apenas páginas que mencionam termos de concursos/processos seletivos.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = _criar_parser().parse_args(argv)
    relatorio = coletar_periodo(
        args.desde,
        args.ate,
        busca=args.busca,
        filtrar_tema=args.filtrar_tema,
    )
    print(relatorio.formatar())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
