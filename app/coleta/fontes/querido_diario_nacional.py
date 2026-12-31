"""Coletor nacional via API pública do Querido Diário (descoberta + PDF oficial).

Busca em `/gazettes` sem `territory_ids`, usando `consulta_querido_diario()` para
descobrir diários de concursos e processos seletivos em todo o Brasil. Em seguida
baixa o PDF oficial (`url`), extrai o texto página por página e grava somente as
páginas do tema (com o número real da página).

Uso:
    python -m app.coleta.fontes.querido_diario_nacional --desde 2026-12-23 --ate 2026-12-30
    python -m app.coleta.fontes.querido_diario_nacional --desde 2026-12-23 --ate 2026-12-30 --uf SP --limite-diarios 20
    python -m app.coleta.fontes.querido_diario_nacional --desde 2026-12-23 --ate 2026-12-30 --simular
"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import date
import logging
import time
from typing import Protocol

import httpx

from app.coleta.fonte import (
    ClienteQueridoDiario,
    DiarioEncontrado,
    ErroFonte,
    USER_AGENT_PADRAO,
)
from app.coleta.gravar import gravar_diario
from app.coleta.municipios import obter_municipio, registrar_municipio
from app.coleta.pdf import PaginaExtraida, baixar_pdf, calcular_hash, extrair_paginas
from app.coleta.tema import consulta_querido_diario
from app.config import carregar_configuracoes
from app.db import obter_conexao

logger = logging.getLogger(__name__)

NOME_FONTE = "querido_diario"
TIMEOUT_API_SEGUNDOS = 60.0
MAX_TENTATIVAS_API = 4
ESPERA_BASE_API_SEGUNDOS = 2.0
MAX_REQUISICOES_API_POR_MINUTO = 30
INTERVALO_DOWNLOAD_PDF_SEGUNDOS = 1.0

# Prefixo de 2 dígitos do código IBGE para fallback caso `state_code` venha vazio.
_UF_POR_PREFIXO_IBGE: dict[str, str] = {
    "11": "RO",
    "12": "AC",
    "13": "AM",
    "14": "RR",
    "15": "PA",
    "16": "AP",
    "17": "TO",
    "21": "MA",
    "22": "PI",
    "23": "CE",
    "24": "RN",
    "25": "PB",
    "26": "PE",
    "27": "AL",
    "28": "SE",
    "29": "BA",
    "31": "MG",
    "32": "ES",
    "33": "RJ",
    "35": "SP",
    "41": "PR",
    "42": "SC",
    "43": "RS",
    "50": "MS",
    "51": "MT",
    "52": "GO",
    "53": "DF",
}


class FonteNacional(Protocol):
    """Interface mínima para iterar diários nacionais (facilita testes sem rede)."""

    def iterar_diarios_nacionais(
        self,
        data_inicio: date,
        data_fim: date,
        *,
        busca: str | None = None,
        tamanho_pagina: int = 100,
    ) -> Iterator[DiarioEncontrado]: ...


@dataclass
class EstatisticasUF:
    """Contadores da coleta agregados por UF."""

    vistos: int = 0
    novos: int = 0
    pulados: int = 0
    sem_texto: int = 0
    falhas: int = 0
    paginas_gravadas: int = 0
    trechos_gravados: int = 0


@dataclass
class RelatorioColetaNacional:
    """Resumo final de uma execução do coletor nacional."""

    vistos: int = 0
    novos: int = 0
    pulados: int = 0
    sem_texto: int = 0
    falhas: int = 0
    paginas_gravadas: int = 0
    trechos_gravados: int = 0
    por_uf: dict[str, EstatisticasUF] = field(default_factory=dict)
    erros: list[str] = field(default_factory=list)
    simulado: bool = False

    def _uf(self, sigla: str) -> EstatisticasUF:
        chave = sigla or "??"
        if chave not in self.por_uf:
            self.por_uf[chave] = EstatisticasUF()
        return self.por_uf[chave]

    def registrar_visto(self, uf: str) -> None:
        self.vistos += 1
        self._uf(uf).vistos += 1

    def registrar_novo(self, uf: str, paginas: int, trechos: int) -> None:
        self.novos += 1
        self.paginas_gravadas += paginas
        self.trechos_gravados += trechos
        stats = self._uf(uf)
        stats.novos += 1
        stats.paginas_gravadas += paginas
        stats.trechos_gravados += trechos

    def registrar_pulado(self, uf: str) -> None:
        self.pulados += 1
        self._uf(uf).pulados += 1

    def registrar_sem_texto(self, uf: str) -> None:
        self.sem_texto += 1
        self._uf(uf).sem_texto += 1

    def registrar_falha(self, uf: str, mensagem: str) -> None:
        self.falhas += 1
        self._uf(uf).falhas += 1
        self.erros.append(mensagem)

    def formatar(self) -> str:
        titulo = (
            "Relatório da coleta nacional (SIMULAÇÃO):"
            if self.simulado
            else "Relatório da coleta nacional (Querido Diário):"
        )
        linhas = [
            titulo,
            f"  vistos: {self.vistos}",
            f"  novos: {self.novos}",
            f"  pulados: {self.pulados}",
            f"  sem_texto: {self.sem_texto}",
            f"  falhas: {self.falhas}",
            f"  paginas_gravadas: {self.paginas_gravadas}",
            f"  trechos_gravados: {self.trechos_gravados}",
        ]
        if self.por_uf:
            linhas.append("  por_uf:")
            for sigla in sorted(self.por_uf):
                stats = self.por_uf[sigla]
                linhas.append(
                    f"    {sigla}: vistos={stats.vistos} novos={stats.novos} "
                    f"pulados={stats.pulados} sem_texto={stats.sem_texto} "
                    f"falhas={stats.falhas} paginas={stats.paginas_gravadas} "
                    f"trechos={stats.trechos_gravados}"
                )
        if self.erros:
            linhas.append("  erros:")
            for erro in self.erros:
                linhas.append(f"    - {erro}")
        return "\n".join(linhas)


def _resolver_uf(diario: DiarioEncontrado) -> str:
    uf = diario.uf.strip().upper()
    if len(uf) == 2:
        return uf
    prefixo = diario.territorio_id.strip()[:2]
    return _UF_POR_PREFIXO_IBGE.get(prefixo, "")


def _diario_ja_gravado(
    conexao: object,
    territorio_id: str,
    data: date,
    url: str,
) -> bool:
    """Consulta rápida antes do download para evitar baixar PDF já salvo."""
    linha = conexao.execute(  # type: ignore[attr-defined]
        """
        SELECT 1
        FROM diarios
        WHERE territorio_id = %s
          AND data = %s
          AND url = %s
        LIMIT 1
        """,
        (territorio_id, data, url),
    ).fetchone()
    return linha is not None


def _criar_downloader_padrao(
    cliente_http: httpx.Client,
    *,
    intervalo_segundos: float = INTERVALO_DOWNLOAD_PDF_SEGUNDOS,
    dormir: Callable[[float], None] = time.sleep,
    relogio: Callable[[], float] = time.monotonic,
) -> Callable[[str], bytes]:
    """Cria função de download de PDF com pausa educada entre requisições."""
    ultimo_download: float | None = None

    def baixar(url: str) -> bytes:
        nonlocal ultimo_download
        agora = relogio()
        if ultimo_download is not None:
            falta = intervalo_segundos - (agora - ultimo_download)
            if falta > 0:
                dormir(falta)
        ultimo_download = relogio()
        return baixar_pdf(
            url,
            cliente_http=cliente_http,
            timeout_segundos=TIMEOUT_API_SEGUNDOS,
            max_tentativas=MAX_TENTATIVAS_API,
            espera_base_segundos=ESPERA_BASE_API_SEGUNDOS,
            dormir=dormir,
        )

    return baixar


def coletar_nacional(
    data_inicio: date,
    data_fim: date,
    *,
    uf: str | None = None,
    limite_diarios: int | None = None,
    simular: bool = False,
    database_url: str | None = None,
    fonte: FonteNacional | None = None,
    baixar_pdf_fn: Callable[[str], bytes] | None = None,
    extrair_paginas_fn: Callable[[bytes], list[PaginaExtraida]] = extrair_paginas,
    tamanho_pagina: int = 100,
    consulta: str | None = None,
    dormir: Callable[[float], None] = time.sleep,
) -> RelatorioColetaNacional:
    """Coleta diários do Brasil no Querido Diário, filtrando páginas do tema.

    - Consulta `/gazettes` sem `territory_ids`, usando `consulta_querido_diario()`.
    - Pula diários já gravados antes de baixar (por `territorio_id`, `data` e `url`)
      e também confere o hash via `gravar_diario`.
    - Registra municípios novos na tabela `municipios` quando necessário.
    - Cada diário é processado de forma isolada: falha em um não para os demais.
    - Em modo `simular=True`, apenas lista e conta os diários sem gravar nem baixar.
    """
    if data_inicio > data_fim:
        raise ValueError("data_inicio não pode ser maior que data_fim.")
    if limite_diarios is not None and limite_diarios <= 0:
        raise ValueError("limite_diarios deve ser maior que zero.")

    uf_filtro = uf.strip().upper() if uf else None
    if uf_filtro is not None and len(uf_filtro) != 2:
        raise ValueError("uf deve ter exatamente 2 letras (ex.: SP, PB, AL).")

    config = carregar_configuracoes()
    url_banco = database_url or config.DATABASE_URL
    querystring = consulta if consulta is not None else consulta_querido_diario()
    relatorio = RelatorioColetaNacional(simulado=simular)

    def _processar_diarios(
        iterador: Iterator[DiarioEncontrado],
        *,
        conexao: object | None,
        downloader: Callable[[str], bytes] | None,
    ) -> None:
        try:
            for diario in iterador:
                sigla_uf = _resolver_uf(diario)
                if uf_filtro is not None and sigla_uf != uf_filtro:
                    continue

                if limite_diarios is not None and relatorio.vistos >= limite_diarios:
                    break

                relatorio.registrar_visto(sigla_uf)

                if simular:
                    logger.info(
                        "[SIMULAR] %s | %s/%s (%s) | %s",
                        diario.data.isoformat(),
                        diario.municipio,
                        sigla_uf or "??",
                        diario.territorio_id,
                        diario.url,
                    )
                    continue

                assert conexao is not None and downloader is not None

                try:
                    if _diario_ja_gravado(
                        conexao,
                        diario.territorio_id,
                        diario.data,
                        diario.url,
                    ):
                        logger.info(
                            "Pulando diário já gravado: %s %s/%s (%s)",
                            diario.data.isoformat(),
                            diario.municipio,
                            sigla_uf or "??",
                            diario.url,
                        )
                        relatorio.registrar_pulado(sigla_uf)
                        continue

                    logger.info(
                        "Baixando diário %s %s/%s (%s)",
                        diario.data.isoformat(),
                        diario.municipio,
                        sigla_uf or "??",
                        diario.url,
                    )
                    conteudo_pdf = downloader(diario.url)
                    hash_pdf = calcular_hash(conteudo_pdf)
                    paginas = extrair_paginas_fn(conteudo_pdf)
                    tem_texto = any(pagina.texto.strip() for pagina in paginas)

                    with conexao.transaction():  # type: ignore[attr-defined]
                        if obter_municipio(conexao, diario.territorio_id) is None:
                            registrar_municipio(
                                conexao,
                                diario.territorio_id,
                                diario.municipio,
                                sigla_uf,
                                NOME_FONTE,
                            )

                        resultado = gravar_diario(
                            conexao,
                            fonte=NOME_FONTE,
                            territorio_id=diario.territorio_id,
                            municipio=diario.municipio,
                            uf=sigla_uf,
                            data=diario.data,
                            url=diario.url,
                            hash=hash_pdf,
                            paginas=paginas,
                            edicao=diario.edicao,
                            extra=diario.extra,
                            filtrar_tema=True,
                        )

                    if not resultado.novo:
                        relatorio.registrar_pulado(sigla_uf)
                    elif not tem_texto:
                        relatorio.registrar_sem_texto(sigla_uf)
                    else:
                        relatorio.registrar_novo(
                            sigla_uf,
                            resultado.paginas_gravadas,
                            resultado.trechos_gravados,
                        )
                except Exception as erro:
                    mensagem = (
                        f"{diario.data.isoformat()} {diario.municipio}/{sigla_uf or '??'} "
                        f"({diario.url}): {type(erro).__name__}: {erro}"
                    )
                    relatorio.registrar_falha(sigla_uf, mensagem)
                    logger.warning("Falha ao processar diário: %s", mensagem)
        except ErroFonte as erro:
            mensagem = f"Busca na API do Querido Diário interrompida: {erro}"
            relatorio.registrar_falha(uf_filtro or "", mensagem)
            logger.warning("%s", mensagem)

    def _executar_com_fonte(fonte_ativa: FonteNacional) -> None:
        iterador = fonte_ativa.iterar_diarios_nacionais(
            data_inicio,
            data_fim,
            busca=querystring,
            tamanho_pagina=tamanho_pagina,
        )

        if simular:
            _processar_diarios(iterador, conexao=None, downloader=None)
            return

        with obter_conexao(url_banco, registrar_vetor=False) as conexao:
            if baixar_pdf_fn is not None:
                _processar_diarios(iterador, conexao=conexao, downloader=baixar_pdf_fn)
            else:
                with httpx.Client(
                    timeout=TIMEOUT_API_SEGUNDOS,
                    follow_redirects=True,
                    headers={"User-Agent": USER_AGENT_PADRAO},
                ) as cliente_pdf:
                    downloader = _criar_downloader_padrao(cliente_pdf, dormir=dormir)
                    _processar_diarios(iterador, conexao=conexao, downloader=downloader)

    if fonte is None:
        with ClienteQueridoDiario(
            url_base=config.QUERIDO_DIARIO_URL,
            max_requisicoes_por_minuto=MAX_REQUISICOES_API_POR_MINUTO,
            timeout_segundos=TIMEOUT_API_SEGUNDOS,
            max_tentativas=MAX_TENTATIVAS_API,
            espera_base_segundos=ESPERA_BASE_API_SEGUNDOS,
            dormir=dormir,
        ) as cliente:
            _executar_com_fonte(cliente)
    else:
        _executar_com_fonte(fonte)

    return relatorio


def _criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Coleta nacional pelo Querido Diário (descoberta por tema + extração do PDF "
            "oficial mantendo apenas páginas de concursos e processos seletivos)."
        )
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
        "--uf",
        default=None,
        help="Filtra resultados para uma UF específica (ex.: SP, PB, AL).",
    )
    parser.add_argument(
        "--limite-diarios",
        type=int,
        default=None,
        help="Quantidade máxima de diários a processar após filtro de UF.",
    )
    parser.add_argument(
        "--simular",
        action="store_true",
        help="Apenas consulta a API e exibe o relatório, sem baixar PDFs nem gravar.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = _criar_parser().parse_args(argv)
    relatorio = coletar_nacional(
        args.desde,
        args.ate,
        uf=args.uf,
        limite_diarios=args.limite_diarios,
        simular=args.simular,
    )
    print(relatorio.formatar())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
