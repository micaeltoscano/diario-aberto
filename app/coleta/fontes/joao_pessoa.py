"""Coletor do Diário Oficial Eletrônico de João Pessoa/PB (DOE-JP).

Lógica de raspagem adaptada de `pb_joao_pessoa.py` do repositório
`okfn-brasil/querido-diario` (licença MIT, Open Knowledge Brasil), sem Zyte nem
proxy — acesso direto de IP brasileiro a https://www.joaopessoa.pb.gov.br/doe-jp/.

Cuidados adotados:
  - Respeita `robots.txt` (e eventual `crawl-delay`, se maior que 1 s).
  - Limite de no máximo 1 requisição por segundo e User-Agent genérico sem dados pessoais.
  - Pula edições já gravadas no banco (`territorio_id`, `data`, `url`) antes de baixar o PDF.
  - Extrai o texto página por página com `app.coleta.pdf.extrair_paginas` (que usa
    `pdftotext -bbox-layout` com fallback para `pypdf`), mantendo o número real da página
    para citações `#page=N`.
  - Grava apenas páginas do tema (`filtrar_tema=True`) via `app.coleta.gravar.gravar_diario`.
  - Falha em um PDF é registrada no relatório sem interromper as demais edições.

Uso:
    python -m app.coleta.fontes.joao_pessoa --desde 2026-12-01 --ate 2026-12-31 --simular
    python -m app.coleta.fontes.joao_pessoa --desde 2026-12-01 --ate 2026-12-31
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
import html as html_mod
import logging
import re
import time
from urllib.parse import urldefrag, urljoin
from urllib.robotparser import RobotFileParser

import httpx
import psycopg

from app.coleta.gravar import gravar_diario
from app.coleta.municipios import obter_municipio, registrar_municipio
from app.coleta.pdf import ErroPDF, PaginaExtraida, calcular_hash, extrair_paginas
from app.db import obter_conexao, obter_url_banco_direta

logger = logging.getLogger(__name__)

NOME_FONTE = "joao_pessoa"
TERRITORIO_ID = "2507507"
NOME_MUNICIPIO = "João Pessoa"
UF = "PB"

URL_BASE_JP = "https://www.joaopessoa.pb.gov.br"
URL_LISTAGEM_INICIAL = f"{URL_BASE_JP}/doe-jp/"
USER_AGENT_PADRAO = "diario-aberto/0.1 (coleta educada de dados publicos)"

INTERVALO_MINIMO_SEGUNDOS = 1.0
TIMEOUT_LISTAGEM_SEGUNDOS = 30.0
TIMEOUT_PDF_SEGUNDOS = 120.0
MAX_TENTATIVAS_PADRAO = 3
ESPERA_BASE_SEGUNDOS_PADRAO = 2.0
MAX_PAGINAS_LISTAGEM_PADRAO = 100
STATUS_RETENTAVEIS = frozenset({429, 500, 502, 503, 504})

# Equivalente aos seletores do pb_joao_pessoa.py: h4.card-title e following-sibling::a/@href.
_PADRAO_CARD = re.compile(
    r"<h4[^>]*\bclass\s*=\s*['\"][^'\"]*\bcard-title\b[^'\"]*['\"][^>]*>"
    r"\s*<a[^>]*>(?P<titulo>.*?)</a>\s*</h4>"
    r".*?<a[^>]*\bhref\s*=\s*['\"](?P<href>[^'\"]+)['\"]",
    re.IGNORECASE | re.DOTALL,
)
_PADRAO_PROXIMA_PAGINA = re.compile(
    r"<a[^>]*\bclass\s*=\s*['\"][^'\"]*\bnext\b[^'\"]*['\"][^>]*\bhref\s*=\s*['\"](?P<href>[^'\"]+)['\"]"
    r"|<a[^>]*\bhref\s*=\s*['\"](?P<href_alt>[^'\"]+)['\"][^>]*\bclass\s*=\s*['\"][^'\"]*\bnext\b[^'\"]*['\"]",
    re.IGNORECASE | re.DOTALL,
)
_PADRAO_DATA_BR = re.compile(r"(\d{2})/(\d{2})/(\d{4})")
_PADRAO_EDICAO = re.compile(r"Edi[çc][ãa]o\s+(\d+\s*/\s*\d+)", re.IGNORECASE)
_PADRAO_EXTRA = re.compile(r"\b(?:suplemento|extra)\b", re.IGNORECASE)
_PADRAO_TAGS = re.compile(r"<[^>]+>")


class ErroJoaoPessoa(RuntimeError):
    """Erro ao consultar ou baixar edições do portal DOE-JP."""


@dataclass(frozen=True)
class EdicaoJoaoPessoa:
    """Metadados de uma edição extraídos da listagem do DOE-JP."""

    data: date
    edicao: str | None
    extra: bool
    url_pdf: str
    titulo: str = ""


@dataclass
class RelatorioColetaJoaoPessoa:
    """Resumo final de uma execução do coletor de João Pessoa."""

    edicoes_encontradas: int = 0
    edicoes_puladas: int = 0
    edicoes_processadas: int = 0
    edicoes_falhas: int = 0
    diarios_novos: int = 0
    diarios_repetidos: int = 0
    paginas_lidas: int = 0
    paginas_gravadas: int = 0
    trechos_gravados: int = 0
    erros: list[str] = field(default_factory=list)
    simulado: bool = False

    def formatar(self) -> str:
        modo = " (SIMULAÇÃO)" if self.simulado else ""
        linhas = [
            f"Relatório da coleta João Pessoa ({TERRITORIO_ID}/{UF}){modo}:",
            f"  edicoes_encontradas: {self.edicoes_encontradas}",
            f"  edicoes_puladas: {self.edicoes_puladas}",
            f"  edicoes_processadas: {self.edicoes_processadas}",
            f"  edicoes_falhas: {self.edicoes_falhas}",
            f"  diarios_novos: {self.diarios_novos}",
            f"  diarios_repetidos: {self.diarios_repetidos}",
            f"  paginas_lidas: {self.paginas_lidas}",
            f"  paginas_gravadas: {self.paginas_gravadas}",
            f"  trechos_gravados: {self.trechos_gravados}",
        ]
        if self.erros:
            linhas.append("  erros:")
            for erro in self.erros:
                linhas.append(f"    - {erro}")
        return "\n".join(linhas)


def _limpar_texto_html(fragmento: str) -> str:
    sem_tags = _PADRAO_TAGS.sub(" ", fragmento)
    return re.sub(r"\s+", " ", html_mod.unescape(sem_tags)).strip()


def _normalizar_url(url_pagina: str, href: str) -> str:
    absoluta = urljoin(url_pagina, html_mod.unescape(href).strip())
    sem_fragmento, _ = urldefrag(absoluta)
    return sem_fragmento


def _extrair_data(titulo: str) -> date | None:
    correspondencia = _PADRAO_DATA_BR.search(titulo)
    if not correspondencia:
        return None
    dia, mes, ano = (int(parte) for parte in correspondencia.groups())
    try:
        return date(ano, mes, dia)
    except ValueError:
        return None


def _extrair_edicao(titulo: str) -> str | None:
    correspondencia = _PADRAO_EDICAO.search(titulo)
    if not correspondencia:
        return None
    return re.sub(r"\s+", "", correspondencia.group(1))


def extrair_edicoes_html(
    html_pagina: str,
    url_pagina: str = URL_LISTAGEM_INICIAL,
) -> tuple[list[EdicaoJoaoPessoa], str | None]:
    """Extrai as edições listadas em uma página do DOE-JP e o link da próxima página."""
    edicoes: list[EdicaoJoaoPessoa] = []
    vistas: set[tuple[date, str]] = set()

    for correspondencia in _PADRAO_CARD.finditer(html_pagina):
        titulo = _limpar_texto_html(correspondencia.group("titulo"))
        data_edicao = _extrair_data(titulo)
        if data_edicao is None:
            continue

        href_pdf = correspondencia.group("href").strip()
        if not href_pdf:
            continue

        url_pdf = _normalizar_url(url_pagina, href_pdf)
        chave = (data_edicao, url_pdf)
        if chave in vistas:
            continue
        vistas.add(chave)

        edicoes.append(
            EdicaoJoaoPessoa(
                data=data_edicao,
                edicao=_extrair_edicao(titulo),
                extra=bool(_PADRAO_EXTRA.search(titulo)),
                url_pdf=url_pdf,
                titulo=titulo,
            )
        )

    proxima_url: str | None = None
    correspondencia_proxima = _PADRAO_PROXIMA_PAGINA.search(html_pagina)
    if correspondencia_proxima:
        href_proxima = (
            correspondencia_proxima.group("href")
            or correspondencia_proxima.group("href_alt")
            or ""
        ).strip()
        if href_proxima:
            proxima_url = _normalizar_url(url_pagina, href_proxima)

    return edicoes, proxima_url


class ClienteJoaoPessoa:
    """Cliente HTTP educado para o DOE-JP (robots.txt, <= 1 req/s e retentativas)."""

    def __init__(
        self,
        *,
        url_base: str = URL_BASE_JP,
        url_listagem: str | None = None,
        intervalo_minimo_segundos: float = INTERVALO_MINIMO_SEGUNDOS,
        timeout_listagem_segundos: float = TIMEOUT_LISTAGEM_SEGUNDOS,
        timeout_pdf_segundos: float = TIMEOUT_PDF_SEGUNDOS,
        max_tentativas: int = MAX_TENTATIVAS_PADRAO,
        espera_base_segundos: float = ESPERA_BASE_SEGUNDOS_PADRAO,
        user_agent: str = USER_AGENT_PADRAO,
        verificar_robots: bool = True,
        cliente_http: httpx.Client | None = None,
        dormir: Callable[[float], None] = time.sleep,
        relogio: Callable[[], float] = time.monotonic,
    ) -> None:
        if intervalo_minimo_segundos < 0:
            raise ValueError("intervalo_minimo_segundos não pode ser negativo.")
        if max_tentativas <= 0:
            raise ValueError("max_tentativas deve ser maior que zero.")

        self.url_base = url_base.rstrip("/")
        self.url_listagem = url_listagem or f"{self.url_base}/doe-jp/"
        self.intervalo_minimo_segundos = intervalo_minimo_segundos
        self.timeout_listagem_segundos = timeout_listagem_segundos
        self.timeout_pdf_segundos = timeout_pdf_segundos
        self.max_tentativas = max_tentativas
        self.espera_base_segundos = espera_base_segundos
        self.user_agent = user_agent
        self.verificar_robots = verificar_robots
        self._dormir = dormir
        self._relogio = relogio
        self._ultima_requisicao: float | None = None
        self._robots: RobotFileParser | None = None
        self._robots_carregado = False

        self._cliente_proprio = cliente_http is None
        self._cliente = cliente_http or httpx.Client(
            timeout=timeout_pdf_segundos,
            follow_redirects=True,
            headers={"User-Agent": self.user_agent},
        )

    def __enter__(self) -> "ClienteJoaoPessoa":
        return self

    def __exit__(self, *_args: object) -> None:
        self.fechar()

    def fechar(self) -> None:
        if self._cliente_proprio:
            self._cliente.close()

    def _aguardar_ritmo(self) -> None:
        agora = self._relogio()
        if self._ultima_requisicao is not None:
            decorrido = agora - self._ultima_requisicao
            falta = self.intervalo_minimo_segundos - decorrido
            if falta > 0:
                self._dormir(falta)
        self._ultima_requisicao = self._relogio()

    def _tempo_espera(self, tentativa: int, resposta: httpx.Response | None = None) -> float:
        espera = self.espera_base_segundos * (2**tentativa)
        if resposta is not None and resposta.status_code == 429:
            retry_after = resposta.headers.get("Retry-After")
            if retry_after:
                try:
                    return max(espera, float(retry_after))
                except ValueError:
                    pass
        return espera

    def _requisitar_get(
        self,
        url: str,
        *,
        timeout_segundos: float,
        permitir_404: bool = False,
    ) -> httpx.Response:
        ultimo_erro = "erro desconhecido"
        for tentativa in range(self.max_tentativas):
            self._aguardar_ritmo()
            try:
                resposta = self._cliente.get(
                    url,
                    timeout=timeout_segundos,
                    headers={"User-Agent": self.user_agent},
                )
            except (httpx.TimeoutException, httpx.TransportError) as erro:
                ultimo_erro = f"{type(erro).__name__}: {erro}"
                if tentativa + 1 < self.max_tentativas:
                    self._dormir(self._tempo_espera(tentativa))
                    continue
                raise ErroJoaoPessoa(
                    f"Falha ao acessar {url} após {self.max_tentativas} tentativa(s): "
                    f"{ultimo_erro}"
                ) from erro

            if resposta.status_code in STATUS_RETENTAVEIS:
                ultimo_erro = f"HTTP {resposta.status_code}"
                if tentativa + 1 < self.max_tentativas:
                    self._dormir(self._tempo_espera(tentativa, resposta))
                    continue
                raise ErroJoaoPessoa(
                    f"Falha ao acessar {url} após {self.max_tentativas} tentativa(s): "
                    f"{ultimo_erro}"
                )

            if permitir_404 and resposta.status_code in {404, 410}:
                return resposta

            if resposta.status_code >= 400:
                raise ErroJoaoPessoa(f"Erro HTTP {resposta.status_code} ao acessar {url}")

            return resposta

        raise ErroJoaoPessoa(f"Falha ao acessar {url}: {ultimo_erro}")

    def _garantir_robots_permitido(self, url: str) -> None:
        if not self.verificar_robots:
            return

        if not self._robots_carregado:
            url_robots = f"{self.url_base}/robots.txt"
            resposta = self._requisitar_get(
                url_robots,
                timeout_segundos=self.timeout_listagem_segundos,
                permitir_404=True,
            )
            parser = RobotFileParser()
            parser.set_url(url_robots)
            if resposta.status_code == 200:
                parser.parse(resposta.text.splitlines())
                atraso = parser.crawl_delay(self.user_agent)
                if atraso is not None and float(atraso) > self.intervalo_minimo_segundos:
                    self.intervalo_minimo_segundos = float(atraso)
            else:
                parser.parse([])
            self._robots = parser
            self._robots_carregado = True

        if self._robots is not None and not self._robots.can_fetch(self.user_agent, url):
            raise ErroJoaoPessoa(f"URL bloqueada pelo robots.txt: {url}")

    def listar_edicoes(
        self,
        data_inicio: date,
        data_fim: date,
        *,
        max_paginas: int = MAX_PAGINAS_LISTAGEM_PADRAO,
    ) -> list[EdicaoJoaoPessoa]:
        """Percorre a paginação do DOE-JP e retorna as edições do período pedido."""
        if data_inicio > data_fim:
            raise ValueError("data_inicio não pode ser maior que data_fim.")
        if max_paginas <= 0:
            raise ValueError("max_paginas deve ser maior que zero.")

        encontradas: list[EdicaoJoaoPessoa] = []
        chaves_vistas: set[tuple[date, str]] = set()
        paginas_visitadas: set[str] = set()

        url_atual: str | None = _normalizar_url(self.url_listagem, self.url_listagem)
        while url_atual and len(paginas_visitadas) < max_paginas:
            if url_atual in paginas_visitadas:
                break
            paginas_visitadas.add(url_atual)

            self._garantir_robots_permitido(url_atual)
            resposta = self._requisitar_get(
                url_atual,
                timeout_segundos=self.timeout_listagem_segundos,
            )
            edicoes_pagina, proxima_url = extrair_edicoes_html(resposta.text, url_atual)
            if not edicoes_pagina:
                break

            for edicao in edicoes_pagina:
                if data_inicio <= edicao.data <= data_fim:
                    chave = (edicao.data, edicao.url_pdf)
                    if chave not in chaves_vistas:
                        chaves_vistas.add(chave)
                        encontradas.append(edicao)

            # A listagem é em ordem decrescente de data (como em pb_joao_pessoa.py):
            # ao encontrar data anterior ao período pedido, não avançamos de página.
            if any(edicao.data < data_inicio for edicao in edicoes_pagina):
                break

            url_atual = proxima_url

        encontradas.sort(key=lambda item: (item.data, item.extra, item.url_pdf))
        return encontradas

    def baixar_pdf(self, url_pdf: str) -> bytes:
        """Baixa o PDF da edição respeitando robots.txt e limite de ritmo."""
        self._garantir_robots_permitido(url_pdf)
        resposta = self._requisitar_get(
            url_pdf,
            timeout_segundos=self.timeout_pdf_segundos,
        )
        conteudo = resposta.content
        if not conteudo:
            raise ErroJoaoPessoa(f"PDF vazio recebido de {url_pdf}.")
        return conteudo


def _carregar_edicoes_ja_gravadas(
    conexao: psycopg.Connection,
    data_inicio: date,
    data_fim: date,
) -> set[tuple[date, str]]:
    """Carrega pares `(data, url)` já gravados para João Pessoa no período."""
    linhas = conexao.execute(
        """
        SELECT data, url
        FROM diarios
        WHERE territorio_id = %s
          AND data BETWEEN %s AND %s
        """,
        (TERRITORIO_ID, data_inicio, data_fim),
    ).fetchall()
    return {(linha[0], str(linha[1])) for linha in linhas}


def _garantir_municipio_jp(conexao: psycopg.Connection) -> None:
    """Garante o registro de João Pessoa na tabela `municipios` com a fonte."""
    existente = obter_municipio(conexao, TERRITORIO_ID)
    if existente is None or not existente.fonte:
        registrar_municipio(conexao, TERRITORIO_ID, NOME_MUNICIPIO, UF, NOME_FONTE)
        conexao.commit()


def coletar_joao_pessoa(
    data_inicio: date,
    data_fim: date,
    *,
    simular: bool = False,
    database_url: str | None = None,
    cliente: ClienteJoaoPessoa | None = None,
    extrair_paginas_fn: Callable[[bytes], list[PaginaExtraida]] = extrair_paginas,
    filtrar_tema: bool = True,
) -> RelatorioColetaJoaoPessoa:
    """Lista, baixa, extrai e grava as edições do DOE-JP no período informado."""
    if data_inicio > data_fim:
        raise ValueError("data_inicio não pode ser maior que data_fim.")

    relatorio = RelatorioColetaJoaoPessoa(simulado=simular)
    url_banco = obter_url_banco_direta(database_url)

    def _executar(
        cliente_ativo: ClienteJoaoPessoa,
        conexao: psycopg.Connection,
    ) -> RelatorioColetaJoaoPessoa:
        if not simular:
            _garantir_municipio_jp(conexao)

        ja_gravados = _carregar_edicoes_ja_gravadas(conexao, data_inicio, data_fim)
        edicoes = cliente_ativo.listar_edicoes(data_inicio, data_fim)
        relatorio.edicoes_encontradas = len(edicoes)

        logger.info(
            "DOE-JP %s..%s: %d edição(ões) encontrada(s), %d já no banco no período.",
            data_inicio.isoformat(),
            data_fim.isoformat(),
            len(edicoes),
            len(ja_gravados),
        )

        for edicao in edicoes:
            chave = (edicao.data, edicao.url_pdf)
            if chave in ja_gravados:
                relatorio.edicoes_puladas += 1
                logger.info(
                    "Pulando edição já gravada: %s (ed. %s) %s",
                    edicao.data.isoformat(),
                    edicao.edicao or "?",
                    edicao.url_pdf,
                )
                continue

            if simular:
                logger.info(
                    "[SIMULAÇÃO] Baixaria: %s (ed. %s, extra=%s) %s",
                    edicao.data.isoformat(),
                    edicao.edicao or "?",
                    edicao.extra,
                    edicao.url_pdf,
                )
                continue

            try:
                pdf_bytes = cliente_ativo.baixar_pdf(edicao.url_pdf)
                hash_pdf = calcular_hash(pdf_bytes)
                paginas = extrair_paginas_fn(pdf_bytes)
                resultado = gravar_diario(
                    conexao,
                    fonte=NOME_FONTE,
                    territorio_id=TERRITORIO_ID,
                    municipio=NOME_MUNICIPIO,
                    uf=UF,
                    data=edicao.data,
                    url=edicao.url_pdf,
                    hash=hash_pdf,
                    paginas=paginas,
                    edicao=edicao.edicao,
                    extra=edicao.extra,
                    filtrar_tema=filtrar_tema,
                )
                conexao.commit()
            except (ErroJoaoPessoa, ErroPDF, psycopg.Error, ValueError) as erro:
                if not conexao.closed:
                    conexao.rollback()
                relatorio.edicoes_falhas += 1
                mensagem = f"{edicao.data.isoformat()} ({edicao.url_pdf}): {erro}"
                relatorio.erros.append(mensagem)
                logger.error("Falha ao processar edição %s", mensagem)
                continue

            ja_gravados.add(chave)
            relatorio.edicoes_processadas += 1
            relatorio.paginas_lidas += len(paginas)
            if resultado.novo:
                relatorio.diarios_novos += 1
                relatorio.paginas_gravadas += resultado.paginas_gravadas
                relatorio.trechos_gravados += resultado.trechos_gravados
            else:
                relatorio.diarios_repetidos += 1

            logger.info(
                "Gravada %s (ed. %s, extra=%s): novo=%s, %d/%d págs do tema, %d trechos.",
                edicao.data.isoformat(),
                edicao.edicao or "?",
                edicao.extra,
                resultado.novo,
                resultado.paginas_gravadas,
                len(paginas),
                resultado.trechos_gravados,
            )

        return relatorio

    with obter_conexao(url_banco, registrar_vetor=False) as conexao:
        if cliente is not None:
            return _executar(cliente, conexao)
        with ClienteJoaoPessoa() as cliente_proprio:
            return _executar(cliente_proprio, conexao)


def _criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Coleta edições do Diário Oficial Eletrônico de João Pessoa/PB (DOE-JP)."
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
        "--simular",
        action="store_true",
        help="Lista as edições e mostra o que seria baixado sem gravar no banco.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = _criar_parser().parse_args(argv)
    relatorio = coletar_joao_pessoa(
        args.desde,
        args.ate,
        simular=args.simular,
    )
    print(relatorio.formatar())
    return 0 if relatorio.edicoes_falhas == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
