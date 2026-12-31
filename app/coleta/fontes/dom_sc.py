"""Coletor do DOM/SC (CIGA) a partir dos pacotes diários de dados abertos.

Lê os links de arquivos `.zip` diretamente da página HTML do conjunto de dados
mensal em `https://dados.ciga.sc.gov.br/dataset/domsc-publicacoes-de-MM-AAAA`
(NUNCA usa `/api/`, bloqueado no `robots.txt`), respeitando `Crawl-Delay: 10`
(uma requisição a cada 10 segundos) e User-Agent genérico sem dados pessoais.

Cada ZIP contém um JSON com duas seções:
  - `autopublicacoes`: atos individuais com `url` do PDF do ato e `texto` em
    XHTML (geralmente dividido em `<div class="page">...</div>`, o que permite
    preservar o número real de cada página do PDF do ato).
  - `edicao_ordinaria`: edição consolidada do dia com `url` contendo `#page=N`,
    `data` (DD/MM/AAAA) e lista `atos` (sem `url` nem página individual por ato).

Decisão de respeito ao `robots.txt`:
  - `dados.ciga.sc.gov.br` libera `/dataset/` com `Crawl-Delay: 10` e bloqueia `/api/`.
  - `diariomunicipal.sc.gov.br` e `edicao.dom.sc.gov.br` têm `Disallow: /` para `*`.
  - Por isso, o coletor usa por padrão o texto já entregue nos JSONs do CIGA e NÃO
    baixa PDFs automaticamente de domínios que bloqueiam robôs.
  - Em `edicao_ordinaria`, os atos do tema de um mesmo município são reunidos sob
    o número `#page=N` informado na própria URL da edição (1 linha em `diarios` por
    município por edição). Caso o chamador injete `baixar_pdf_fn` com
    `baixar_pdf_sem_pagina=True` (ex.: em testes ou origem liberada), o coletor
    tenta baixar o PDF uma única vez e localizar a página real de cada ato.

Uso:
    python -m app.coleta.fontes.dom_sc --desde 2026-12-29 --ate 2026-12-30 --simular
    python -m app.coleta.fontes.dom_sc --desde 2026-12-29 --ate 2026-12-30
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from html.parser import HTMLParser
import io
import json
import logging
import re
import time
import unicodedata
from urllib.parse import urljoin, urlparse
import zipfile

import httpx
import psycopg

from app.coleta.gravar import gravar_diario
from app.coleta.municipios import Municipio
from app.coleta.pdf import PaginaExtraida, calcular_hash, extrair_paginas
from app.coleta.tema import pagina_do_tema
from app.config import carregar_configuracoes
from app.db import obter_conexao

logger = logging.getLogger(__name__)

NOME_FONTE = "dom_sc"
UF_SC = "SC"
URL_BASE_CIGA = "https://dados.ciga.sc.gov.br"
USER_AGENT_PADRAO = "diario-aberto/0.1 (coleta educada de dados publicos)"
INTERVALO_MINIMO_SEGUNDOS = 10.0
TIMEOUT_SEGUNDOS_PADRAO = 60.0
MAX_TENTATIVAS_PADRAO = 3
ESPERA_BASE_SEGUNDOS_PADRAO = 2.0
STATUS_RETENTAVEIS = frozenset({429, 500, 502, 503, 504})

_REGEX_LINK_ZIP = re.compile(
    r'href=["\']([^"\']*cigadados_publicacoes_(\d{4})_(\d{2})_(\d{2})_(\d{4})_(\d{4})\.zip[^"\']*)["\']',
    re.IGNORECASE,
)
_REGEX_DIV_PAGE = re.compile(r'<div[^>]*class=["\']page["\'][^>]*>', re.IGNORECASE)
_REGEX_PAGE_URL = re.compile(r"#page=(\d+)", re.IGNORECASE)
_REGEX_EDICAO_URL = re.compile(r"edicao_(\d+)", re.IGNORECASE)
_REGEX_TAGS = re.compile(r"<[^>]+>")
_REGEX_SUFIXO_UF = re.compile(r"\s*[-/]\s*sc\s*$", re.IGNORECASE)


class ErroDomSC(RuntimeError):
    """Erro ao consultar ou processar pacotes de dados abertos do DOM/SC."""


@dataclass(frozen=True)
class PacoteZip:
    """Metadados de um arquivo ZIP listado na página HTML mensal do CIGA."""

    data: date
    janela: str
    url: str


@dataclass(frozen=True)
class AtoDomSC:
    """Publicação normalizada lida de `autopublicacoes` ou `edicao_ordinaria`."""

    origem: str  # "autopublicacao" ou "edicao_ordinaria"
    codigo: str
    titulo: str
    data: date
    municipio: str
    entidade: str
    categoria: str
    url: str
    texto_bruto: str
    pagina_referencia: int | None = None
    edicao: str | None = None


@dataclass(frozen=True)
class ResultadoPacote:
    """Publicações extraídas de um único arquivo ZIP diário."""

    data_pacote: date
    autopublicacoes: list[AtoDomSC]
    edicao_ordinaria_url: str | None
    edicao_ordinaria_data: date | None
    edicao_ordinaria_edicao: str | None
    edicao_ordinaria_pagina: int | None
    edicao_ordinaria_atos: list[AtoDomSC]


@dataclass
class RelatorioDomSC:
    """Resumo final de uma execução do coletor DOM/SC."""

    zips_encontrados: int = 0
    zips_processados: int = 0
    atos_lidos: int = 0
    atos_do_tema: int = 0
    sem_municipio: int = 0
    municipio_nao_encontrado: int = 0
    diarios_novos: int = 0
    diarios_repetidos: int = 0
    paginas_gravadas: int = 0
    trechos_gravados: int = 0
    falhas: int = 0
    municipios_atingidos: set[str] = field(default_factory=set)
    erros: list[str] = field(default_factory=list)
    simulado: bool = False

    def formatar(self) -> str:
        prefixo = "[SIMULAÇÃO] " if self.simulado else ""
        linhas = [
            f"{prefixo}Relatório da coleta DOM/SC (CIGA):",
            f"  zips_encontrados: {self.zips_encontrados}",
            f"  zips_processados: {self.zips_processados}",
            f"  atos_lidos: {self.atos_lidos}",
            f"  atos_do_tema: {self.atos_do_tema}",
            f"  sem_municipio: {self.sem_municipio}",
            f"  municipio_nao_encontrado: {self.municipio_nao_encontrado}",
            f"  diarios_novos: {self.diarios_novos}",
            f"  diarios_repetidos: {self.diarios_repetidos}",
            f"  paginas_gravadas: {self.paginas_gravadas}",
            f"  trechos_gravados: {self.trechos_gravados}",
            f"  municipios_atingidos: {len(self.municipios_atingidos)}",
            f"  falhas: {self.falhas}",
        ]
        if self.municipios_atingidos:
            amostra = ", ".join(sorted(self.municipios_atingidos)[:15])
            extra = (
                f" (+{len(self.municipios_atingidos) - 15})"
                if len(self.municipios_atingidos) > 15
                else ""
            )
            linhas.append(f"  amostra_municipios: {amostra}{extra}")
        if self.erros:
            linhas.append("  erros:")
            for erro in self.erros:
                linhas.append(f"    - {erro}")
        return "\n".join(linhas)


class _ExtratorTextoHTML(HTMLParser):
    """Converte XHTML do Apache Tika em texto legível, ignorando `<head>`/`<style>`/`<script>`."""

    _TAGS_IGNORADAS = frozenset({"head", "style", "script"})
    _TAGS_QUEBRA = frozenset({"p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._partes: list[str] = []
        self._nivel_ignorado = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        nome = tag.lower()
        if nome in self._TAGS_IGNORADAS:
            self._nivel_ignorado += 1
        elif self._nivel_ignorado == 0 and nome in self._TAGS_QUEBRA:
            self._partes.append("\n")

    def handle_endtag(self, tag: str) -> None:
        nome = tag.lower()
        if nome in self._TAGS_IGNORADAS and self._nivel_ignorado > 0:
            self._nivel_ignorado -= 1
        elif self._nivel_ignorado == 0 and nome in self._TAGS_QUEBRA:
            self._partes.append("\n")

    def handle_data(self, data: str) -> None:
        if self._nivel_ignorado == 0:
            self._partes.append(data)

    def obter_texto(self) -> str:
        bruto = "".join(self._partes).replace("\x00", "").replace("\xa0", " ")
        linhas = [re.sub(r"[ \t]+", " ", linha).strip() for linha in bruto.splitlines()]
        texto = "\n".join(linhas)
        return re.sub(r"\n{3,}", "\n\n", texto).strip()


def html_para_texto(conteudo: str) -> str:
    """Converte HTML/XHTML (ou texto puro) em texto limpo sem bytes nulos."""
    if not conteudo:
        return ""
    if "<" not in conteudo:
        return conteudo.replace("\x00", "").strip()

    extrator = _ExtratorTextoHTML()
    extrator.feed(conteudo)
    extrator.close()
    return extrator.obter_texto()


def extrair_paginas_ato(texto_bruto: str) -> tuple[list[PaginaExtraida], bool]:
    """Extrai páginas numeradas de um ato XHTML do CIGA.

    Retorna `(paginas, pagina_confiavel)`:
      - Se o XHTML tiver blocos `<div class="page">` bem formados (pouco ou nenhum
        texto antes do primeiro bloco dentro de `<body>` e pelo menos um bloco não
        vazio), retorna cada bloco não vazio com seu índice real (1-based) e
        `pagina_confiavel=True`.
      - Caso contrário (sem `<div class="page">` ou com páginas vazias de DOCX),
        retorna o texto inteiro como página 1 e `pagina_confiavel=False`.
    """
    if not texto_bruto or not texto_bruto.strip():
        return ([], False)

    partes = _REGEX_DIV_PAGE.split(texto_bruto)
    if len(partes) > 1:
        pre_bloco = partes[0]
        indice_body = pre_bloco.lower().find("<body")
        pre_body = pre_bloco[indice_body:] if indice_body >= 0 else ""
        texto_pre_body = _REGEX_TAGS.sub(" ", pre_body).strip()

        blocos_nao_vazios: list[PaginaExtraida] = []
        for numero, bloco in enumerate(partes[1:], start=1):
            texto_limpo = html_para_texto(bloco)
            if len(texto_limpo) > 5:
                blocos_nao_vazios.append(PaginaExtraida(numero=numero, texto=texto_limpo))

        if blocos_nao_vazios and len(texto_pre_body) <= 20:
            return (blocos_nao_vazios, True)

    texto_inteiro = html_para_texto(texto_bruto)
    if not texto_inteiro:
        return ([], False)
    return ([PaginaExtraida(numero=1, texto=texto_inteiro)], False)


def normalizar_nome_municipio(nome: str) -> str:
    """Normaliza nome de município para casar com a tabela `municipios`."""
    limpo = _REGEX_SUFIXO_UF.sub("", (nome or "").strip())
    sem_acentos = "".join(
        caractere
        for caractere in unicodedata.normalize("NFKD", limpo)
        if not unicodedata.combining(caractere)
    )
    sem_pontuacao = re.sub(r"['’`\-]", " ", sem_acentos.lower())
    return re.sub(r"\s+", " ", sem_pontuacao).strip()


def normalizar_texto_busca(texto: str) -> str:
    """Normaliza texto para comparação de trechos ao localizar página em um PDF."""
    sem_ordinais = re.sub(r"[º°ª]", " ", texto or "")
    sem_acentos = "".join(
        caractere
        for caractere in unicodedata.normalize("NFKD", sem_ordinais)
        if not unicodedata.combining(caractere)
    )
    return re.sub(r"\W+", " ", sem_acentos.lower()).strip()


def _separar_url_e_pagina(url: str) -> tuple[str, int | None]:
    """Separa a URL base (sem `#page=N`) e o número da página, se existir."""
    limpa = (url or "").strip()
    if not limpa:
        return ("", None)

    pagina: int | None = None
    match = _REGEX_PAGE_URL.search(limpa)
    if match:
        numero = int(match.group(1))
        if numero > 0:
            pagina = numero

    url_base = limpa.split("#", 1)[0].strip()
    # edicao.dom.sc.gov.br redireciona 301 de http:// para https://.
    if url_base.startswith("http://edicao.dom.sc.gov.br/"):
        url_base = "https://" + url_base[len("http://"):]
    return (url_base, pagina)


def _extrair_numero_edicao(url_base: str) -> str | None:
    match = _REGEX_EDICAO_URL.search(url_base)
    return match.group(1) if match else None


def _converter_data_ciga(valor: object, *, fallback: date) -> date:
    texto = str(valor or "").strip()
    if not texto:
        return fallback
    # Formato de autopublicacoes: "2026-12-30 12:32:47" ou "2026-12-30".
    match_iso = re.match(r"^(\d{4})-(\d{2})-(\d{2})", texto)
    if match_iso:
        return date(int(match_iso.group(1)), int(match_iso.group(2)), int(match_iso.group(3)))
    # Formato de edicao_ordinaria: "30/12/2026".
    match_br = re.match(r"^(\d{2})/(\d{2})/(\d{4})", texto)
    if match_br:
        return date(int(match_br.group(3)), int(match_br.group(2)), int(match_br.group(1)))
    return fallback


def _validar_url_permitida(url: str) -> None:
    """Recusa `/api/` em `dados.ciga.sc.gov.br` (bloqueado pelo `robots.txt`)."""
    partes = urlparse(url)
    host = (partes.hostname or "").lower()
    caminho = partes.path or ""
    if host.endswith("dados.ciga.sc.gov.br") and (
        caminho == "/api" or caminho.startswith("/api/")
    ):
        raise ErroDomSC(f"Acesso bloqueado pelo robots.txt do CIGA (/api/): {url}")


def _listar_meses(data_inicio: date, data_fim: date) -> list[tuple[int, int]]:
    meses: list[tuple[int, int]] = []
    ano, mes = data_inicio.year, data_inicio.month
    while (ano, mes) <= (data_fim.year, data_fim.month):
        meses.append((ano, mes))
        if mes == 12:
            ano += 1
            mes = 1
        else:
            mes += 1
    return meses


def extrair_links_zip_html(
    html_pagina: str,
    *,
    url_base: str = URL_BASE_CIGA,
    data_inicio: date | None = None,
    data_fim: date | None = None,
) -> list[PacoteZip]:
    """Extrai e ordena os links de ZIP diários de uma página HTML mensal do CIGA."""
    encontrados: dict[str, PacoteZip] = {}
    for match in _REGEX_LINK_ZIP.finditer(html_pagina):
        href, ano, mes, dia, hora_ini, hora_fim = match.groups()
        data_pacote = date(int(ano), int(mes), int(dia))
        if data_inicio is not None and data_pacote < data_inicio:
            continue
        if data_fim is not None and data_pacote > data_fim:
            continue
        url_completa = urljoin(url_base.rstrip("/") + "/", href.strip())
        _validar_url_permitida(url_completa)
        encontrados[url_completa] = PacoteZip(
            data=data_pacote,
            janela=f"{hora_ini}_{hora_fim}",
            url=url_completa,
        )

    return sorted(encontrados.values(), key=lambda p: (p.data, p.janela, p.url))


def ler_pacote_zip(conteudo_zip: bytes, data_pacote: date) -> ResultadoPacote:
    """Lê o JSON dentro de um ZIP diário do CIGA e devolve os atos estruturados."""
    if not conteudo_zip:
        raise ErroDomSC(f"ZIP vazio recebido para {data_pacote.isoformat()}.")

    try:
        with zipfile.ZipFile(io.BytesIO(conteudo_zip)) as arquivo:
            nomes_json = [nome for nome in arquivo.namelist() if nome.lower().endswith(".json")]
            if not nomes_json:
                raise ErroDomSC(f"ZIP de {data_pacote.isoformat()} não contém arquivo JSON.")
            dados = json.loads(arquivo.read(nomes_json[0]).decode("utf-8"))
    except ErroDomSC:
        raise
    except (zipfile.BadZipFile, UnicodeDecodeError, ValueError, OSError) as erro:
        raise ErroDomSC(f"Falha ao ler ZIP de {data_pacote.isoformat()}: {erro}") from erro

    if not isinstance(dados, dict):
        raise ErroDomSC(f"JSON inesperado no ZIP de {data_pacote.isoformat()}.")

    return parsear_json_ciga(dados, data_pacote)


def parsear_json_ciga(dados: dict[str, object], data_pacote: date) -> ResultadoPacote:
    """Converte o dicionário JSON de um ZIP do CIGA em `ResultadoPacote`."""
    autopublicacoes: list[AtoDomSC] = []
    itens_auto = dados.get("autopublicacoes")
    if isinstance(itens_auto, list):
        for item in itens_auto:
            if not isinstance(item, dict):
                continue
            codigo = str(item.get("codigo") or "").strip()
            url_bruta = str(item.get("url") or item.get("link") or "").strip()
            url_base, pagina_ref = _separar_url_e_pagina(url_bruta)
            autopublicacoes.append(
                AtoDomSC(
                    origem="autopublicacao",
                    codigo=codigo,
                    titulo=str(item.get("titulo") or "").strip(),
                    data=_converter_data_ciga(item.get("data"), fallback=data_pacote),
                    municipio=str(item.get("municipio") or "").strip(),
                    entidade=str(item.get("entidade") or "").strip(),
                    categoria=str(item.get("categoria") or "").strip(),
                    url=url_base,
                    texto_bruto=str(item.get("texto") or ""),
                    pagina_referencia=pagina_ref,
                    edicao=f"auto-{codigo}" if codigo else None,
                )
            )

    eo_url_base: str | None = None
    eo_data: date | None = None
    eo_edicao: str | None = None
    eo_pagina: int | None = None
    eo_atos: list[AtoDomSC] = []

    eo = dados.get("edicao_ordinaria")
    if isinstance(eo, dict):
        eo_url_base_str, eo_pagina = _separar_url_e_pagina(str(eo.get("url") or ""))
        eo_url_base = eo_url_base_str or None
        eo_data = _converter_data_ciga(eo.get("data"), fallback=data_pacote)
        eo_edicao = _extrair_numero_edicao(eo_url_base_str) if eo_url_base_str else None
        itens_eo = eo.get("atos")
        if isinstance(itens_eo, list):
            for item in itens_eo:
                if not isinstance(item, dict):
                    continue
                codigo = str(item.get("codigo") or "").strip()
                eo_atos.append(
                    AtoDomSC(
                        origem="edicao_ordinaria",
                        codigo=codigo,
                        titulo=str(item.get("titulo") or "").strip(),
                        data=eo_data,
                        municipio=str(item.get("municipio") or "").strip(),
                        entidade=str(item.get("entidade") or "").strip(),
                        categoria=str(item.get("categoria") or "").strip(),
                        url=eo_url_base_str,
                        texto_bruto=str(item.get("texto") or ""),
                        pagina_referencia=eo_pagina,
                        edicao=eo_edicao,
                    )
                )

    return ResultadoPacote(
        data_pacote=data_pacote,
        autopublicacoes=autopublicacoes,
        edicao_ordinaria_url=eo_url_base,
        edicao_ordinaria_data=eo_data,
        edicao_ordinaria_edicao=eo_edicao,
        edicao_ordinaria_pagina=eo_pagina,
        edicao_ordinaria_atos=eo_atos,
    )


def _formatar_texto_ato(titulo: str, entidade: str, texto: str) -> str:
    """Antepõe título/entidade quando não aparecem no início do texto do ato."""
    cabecalho_partes: list[str] = []
    texto_norm = normalizar_texto_busca(texto[:300])
    if titulo and normalizar_texto_busca(titulo) not in texto_norm:
        cabecalho_partes.append(titulo)
    if entidade and normalizar_texto_busca(entidade) not in texto_norm:
        cabecalho_partes.append(entidade)

    if not cabecalho_partes:
        return texto
    return "\n".join(cabecalho_partes) + "\n\n" + texto


def localizar_pagina_no_pdf(
    paginas_pdf: list[PaginaExtraida],
    *,
    titulo: str,
    texto: str,
    pagina_inicial: int | None = None,
) -> int | None:
    """Encontra a página (1-based) mais provável de um ato dentro de um PDF consolidado."""
    pistas: list[str] = []
    titulo_norm = normalizar_texto_busca(titulo)
    if len(titulo_norm) >= 12:
        pistas.append(titulo_norm)

    texto_norm = normalizar_texto_busca(texto)
    if len(texto_norm) >= 40:
        pistas.append(texto_norm[:80])

    if not pistas:
        return pagina_inicial

    ordenadas = sorted(
        paginas_pdf,
        key=lambda p: (0 if pagina_inicial and p.numero >= pagina_inicial else 1, p.numero),
    )
    for pista in pistas:
        for pagina in ordenadas:
            if pista in normalizar_texto_busca(pagina.texto):
                return pagina.numero
    return pagina_inicial


class ClienteCigaDados:
    """Cliente HTTP educado para páginas HTML e ZIPs de `dados.ciga.sc.gov.br`."""

    def __init__(
        self,
        url_base: str = URL_BASE_CIGA,
        *,
        intervalo_minimo_segundos: float = INTERVALO_MINIMO_SEGUNDOS,
        timeout_segundos: float = TIMEOUT_SEGUNDOS_PADRAO,
        max_tentativas: int = MAX_TENTATIVAS_PADRAO,
        espera_base_segundos: float = ESPERA_BASE_SEGUNDOS_PADRAO,
        user_agent: str = USER_AGENT_PADRAO,
        cliente_http: httpx.Client | None = None,
        dormir: Callable[[float], None] = time.sleep,
        relogio: Callable[[], float] = time.monotonic,
    ) -> None:
        if intervalo_minimo_segundos < 0:
            raise ValueError("intervalo_minimo_segundos não pode ser negativo.")
        if max_tentativas <= 0:
            raise ValueError("max_tentativas deve ser maior que zero.")

        self.url_base = url_base.rstrip("/")
        self.intervalo_minimo_segundos = intervalo_minimo_segundos
        self.timeout_segundos = timeout_segundos
        self.max_tentativas = max_tentativas
        self.espera_base_segundos = espera_base_segundos
        self._dormir = dormir
        self._relogio = relogio
        self._ultima_requisicao: float | None = None

        self._cliente_proprio = cliente_http is None
        self._cliente = cliente_http or httpx.Client(
            timeout=timeout_segundos,
            follow_redirects=True,
            headers={"User-Agent": user_agent},
        )

    def __enter__(self) -> ClienteCigaDados:
        return self

    def __exit__(self, *_args: object) -> None:
        self.fechar()

    def fechar(self) -> None:
        if self._cliente_proprio:
            self._cliente.close()

    def _respeitar_ritmo(self) -> None:
        agora = self._relogio()
        if self._ultima_requisicao is not None:
            falta = self.intervalo_minimo_segundos - (agora - self._ultima_requisicao)
            if falta > 0:
                self._dormir(falta)
        self._ultima_requisicao = self._relogio()

    def _tempo_retentativa(
        self, tentativa: int, resposta: httpx.Response | None = None
    ) -> float:
        espera = max(self.intervalo_minimo_segundos, self.espera_base_segundos * (2**tentativa))
        if resposta is not None and resposta.status_code == 429:
            retry_after = resposta.headers.get("Retry-After")
            if retry_after:
                try:
                    return max(espera, float(retry_after))
                except ValueError:
                    pass
        return espera

    def _requisitar(self, url: str) -> httpx.Response:
        _validar_url_permitida(url)
        ultimo_erro = "erro desconhecido"

        for tentativa in range(self.max_tentativas):
            self._respeitar_ritmo()
            try:
                resposta = self._cliente.get(url, timeout=self.timeout_segundos)
            except (httpx.TimeoutException, httpx.TransportError) as erro:
                ultimo_erro = f"{type(erro).__name__}: {erro}"
                if tentativa + 1 < self.max_tentativas:
                    self._dormir(self._tempo_retentativa(tentativa))
                    continue
                raise ErroDomSC(
                    f"Falha ao acessar {url} após {self.max_tentativas} tentativa(s): {ultimo_erro}"
                ) from erro

            if resposta.status_code in STATUS_RETENTAVEIS:
                ultimo_erro = f"HTTP {resposta.status_code}"
                if tentativa + 1 < self.max_tentativas:
                    self._dormir(self._tempo_retentativa(tentativa, resposta))
                    continue
                raise ErroDomSC(
                    f"Falha ao acessar {url} após {self.max_tentativas} tentativa(s): {ultimo_erro}"
                )

            if resposta.status_code >= 400:
                raise ErroDomSC(f"Erro ao acessar {url}: HTTP {resposta.status_code}")

            return resposta

        raise ErroDomSC(f"Falha ao acessar {url}: {ultimo_erro}")

    def listar_zips(self, data_inicio: date, data_fim: date) -> list[PacoteZip]:
        """Consulta as páginas HTML mensais do CIGA e retorna os ZIPs do período."""
        if data_inicio > data_fim:
            raise ValueError("data_inicio não pode ser maior que data_fim.")

        pacotes: list[PacoteZip] = []
        vistos: set[str] = set()
        for ano, mes in _listar_meses(data_inicio, data_fim):
            url_dataset = f"{self.url_base}/dataset/domsc-publicacoes-de-{mes:02d}-{ano}"
            logger.info("Listando pacotes CIGA em %s", url_dataset)
            resposta = self._requisitar(url_dataset)
            for pacote in extrair_links_zip_html(
                resposta.text,
                url_base=self.url_base,
                data_inicio=data_inicio,
                data_fim=data_fim,
            ):
                if pacote.url not in vistos:
                    vistos.add(pacote.url)
                    pacotes.append(pacote)

        return sorted(pacotes, key=lambda p: (p.data, p.janela, p.url))

    def baixar_zip(self, url: str) -> bytes:
        """Baixa um arquivo ZIP de `dados.ciga.sc.gov.br` respeitando o intervalo de 10 s."""
        logger.info("Baixando ZIP CIGA %s", url)
        resposta = self._requisitar(url)
        if not resposta.content:
            raise ErroDomSC(f"ZIP vazio recebido de {url}.")
        return resposta.content


def carregar_mapa_municipios_sc(conexao: psycopg.Connection) -> dict[str, Municipio]:
    """Carrega os municípios de SC da tabela `municipios` indexados por nome normalizado."""
    linhas = conexao.execute(
        """
        SELECT codigo_ibge, nome, uf, fonte
        FROM municipios
        WHERE uf = %s
        """,
        (UF_SC,),
    ).fetchall()
    mapa: dict[str, Municipio] = {}
    for codigo_ibge, nome, uf, fonte in linhas:
        mun = Municipio(
            codigo_ibge=str(codigo_ibge),
            nome=str(nome),
            uf=str(uf),
            fonte=str(fonte) if fonte is not None else None,
        )
        mapa[normalizar_nome_municipio(mun.nome)] = mun
    return mapa


def _gerar_hash_autopublicacao(ato: AtoDomSC) -> str:
    chave = f"dom_sc:auto:{ato.codigo}:{ato.url}" if ato.codigo else f"dom_sc:auto:{ato.url}"
    return calcular_hash(chave.encode("utf-8"))


def _gerar_hash_edicao_ordinaria(url_base: str) -> str:
    return calcular_hash(f"dom_sc:eo:{url_base}".encode("utf-8"))


def _processar_autopublicacao(
    ato: AtoDomSC,
    *,
    mapa_municipios: dict[str, Municipio] | None,
    conexao: psycopg.Connection | None,
    relatorio: RelatorioDomSC,
    simular: bool,
    baixar_pdf_fn: Callable[[str], bytes] | None,
    extrair_paginas_fn: Callable[[bytes], list[PaginaExtraida]],
    baixar_pdf_sem_pagina: bool,
) -> None:
    relatorio.atos_lidos += 1
    if not ato.municipio:
        relatorio.sem_municipio += 1
        return

    mun: Municipio | None = None
    if mapa_municipios is not None:
        mun = mapa_municipios.get(normalizar_nome_municipio(ato.municipio))
        if mun is None:
            relatorio.municipio_nao_encontrado += 1
            return

    paginas, pagina_confiavel = extrair_paginas_ato(ato.texto_bruto)
    if (not paginas or (not pagina_confiavel and baixar_pdf_sem_pagina)) and (
        baixar_pdf_fn is not None and ato.url
    ):
        # Só baixa o PDF se o texto não existir no JSON ou se o chamador pediu explicitamente.
        if not paginas or any(pagina_do_tema(p.texto) for p in paginas) or pagina_do_tema(ato.titulo):
            try:
                conteudo_pdf = baixar_pdf_fn(ato.url)
                paginas_pdf = [p for p in extrair_paginas_fn(conteudo_pdf) if p.texto.strip()]
                if paginas_pdf:
                    paginas = paginas_pdf
            except Exception as erro:
                logger.warning("Falha no fallback PDF %s: %s", ato.url, erro)

    if not paginas:
        return

    # Filtra as páginas originais antes de adicionar título/entidade para não
    # promover páginas de capa/aviso a páginas do tema por causa do cabeçalho.
    paginas_tema = [p for p in paginas if pagina_do_tema(p.texto)]
    if not paginas_tema:
        if len(paginas) == 1 and pagina_do_tema(ato.titulo):
            paginas_tema = list(paginas)
        else:
            return

    # Inclui título/entidade na primeira página do tema para ajudar na busca e citação.
    primeira = paginas_tema[0]
    texto_primeira = _formatar_texto_ato(ato.titulo, ato.entidade, primeira.texto)
    paginas_finais = [
        PaginaExtraida(numero=primeira.numero, texto=texto_primeira),
        *paginas_tema[1:],
    ]

    relatorio.atos_do_tema += 1
    nome_municipio = mun.nome if mun is not None else ato.municipio
    relatorio.municipios_atingidos.add(nome_municipio)

    if simular or conexao is None or mun is None:
        relatorio.diarios_novos += 1
        relatorio.paginas_gravadas += len(paginas_finais)
        return

    resultado = gravar_diario(
        conexao,
        fonte=NOME_FONTE,
        territorio_id=mun.codigo_ibge,
        municipio=mun.nome,
        uf=UF_SC,
        data=ato.data,
        url=ato.url,
        hash=_gerar_hash_autopublicacao(ato),
        paginas=paginas_finais,
        edicao=ato.edicao,
        extra=False,
        filtrar_tema=True,
    )
    if resultado.novo:
        relatorio.diarios_novos += 1
        relatorio.paginas_gravadas += resultado.paginas_gravadas
        relatorio.trechos_gravados += resultado.trechos_gravados
    else:
        relatorio.diarios_repetidos += 1


def _processar_edicao_ordinaria(
    pacote: ResultadoPacote,
    *,
    mapa_municipios: dict[str, Municipio] | None,
    conexao: psycopg.Connection | None,
    relatorio: RelatorioDomSC,
    simular: bool,
    baixar_pdf_fn: Callable[[str], bytes] | None,
    extrair_paginas_fn: Callable[[bytes], list[PaginaExtraida]],
    baixar_pdf_sem_pagina: bool,
) -> None:
    if not pacote.edicao_ordinaria_atos or not pacote.edicao_ordinaria_url:
        return

    url_base = pacote.edicao_ordinaria_url
    data_eo = pacote.edicao_ordinaria_data or pacote.data_pacote
    pagina_eo = pacote.edicao_ordinaria_pagina or 1
    hash_edicao = _gerar_hash_edicao_ordinaria(url_base)

    # Agrupa somente os atos do tema por município.
    atos_por_municipio: dict[str, tuple[str, Municipio | None, list[tuple[AtoDomSC, str]]]] = (
        defaultdict(lambda: ("", None, []))
    )

    for ato in pacote.edicao_ordinaria_atos:
        relatorio.atos_lidos += 1
        if not ato.municipio:
            relatorio.sem_municipio += 1
            continue

        mun: Municipio | None = None
        if mapa_municipios is not None:
            mun = mapa_municipios.get(normalizar_nome_municipio(ato.municipio))
            if mun is None:
                relatorio.municipio_nao_encontrado += 1
                continue
            chave = mun.codigo_ibge
            nome_mun = mun.nome
        else:
            chave = normalizar_nome_municipio(ato.municipio)
            nome_mun = ato.municipio

        texto_ato = _formatar_texto_ato(ato.titulo, ato.entidade, html_para_texto(ato.texto_bruto))
        if not texto_ato.strip() or not pagina_do_tema(texto_ato):
            continue

        relatorio.atos_do_tema += 1
        _, _, lista = atos_por_municipio[chave]
        lista.append((ato, texto_ato))
        atos_por_municipio[chave] = (nome_mun, mun, lista)

    if not atos_por_municipio:
        return

    paginas_pdf_eo: list[PaginaExtraida] | None = None
    if baixar_pdf_sem_pagina and baixar_pdf_fn is not None:
        try:
            conteudo_pdf = baixar_pdf_fn(url_base)
            paginas_pdf_eo = extrair_paginas_fn(conteudo_pdf)
        except Exception as erro:
            logger.warning("Falha ao baixar PDF da edição ordinária %s: %s", url_base, erro)

    for nome_mun, mun, itens in atos_por_municipio.values():
        relatorio.municipios_atingidos.add(nome_mun)

        # Junta atos que caem na mesma página para respeitar UNIQUE (diario_id, numero).
        blocos_por_pagina: dict[int, list[str]] = defaultdict(list)
        for ato, texto_ato in itens:
            numero_pagina = pagina_eo
            if paginas_pdf_eo:
                encontrada = localizar_pagina_no_pdf(
                    paginas_pdf_eo,
                    titulo=ato.titulo,
                    texto=texto_ato,
                    pagina_inicial=pagina_eo,
                )
                if encontrada is not None:
                    numero_pagina = encontrada
            blocos_por_pagina[numero_pagina].append(texto_ato)

        paginas = [
            PaginaExtraida(numero=num, texto="\n\n---\n\n".join(blocos))
            for num, blocos in sorted(blocos_por_pagina.items())
        ]

        if simular or conexao is None or mun is None:
            relatorio.diarios_novos += 1
            relatorio.paginas_gravadas += len(paginas)
            continue

        resultado = gravar_diario(
            conexao,
            fonte=NOME_FONTE,
            territorio_id=mun.codigo_ibge,
            municipio=mun.nome,
            uf=UF_SC,
            data=data_eo,
            url=url_base,
            hash=hash_edicao,
            paginas=paginas,
            edicao=pacote.edicao_ordinaria_edicao,
            extra=False,
            filtrar_tema=True,
        )
        if resultado.novo:
            relatorio.diarios_novos += 1
            relatorio.paginas_gravadas += resultado.paginas_gravadas
            relatorio.trechos_gravados += resultado.trechos_gravados
        else:
            relatorio.diarios_repetidos += 1


def coletar_dom_sc(
    data_inicio: date,
    data_fim: date,
    *,
    simular: bool = False,
    database_url: str | None = None,
    cliente: ClienteCigaDados | None = None,
    mapa_municipios: dict[str, Municipio] | None = None,
    baixar_pdf_fn: Callable[[str], bytes] | None = None,
    extrair_paginas_fn: Callable[[bytes], list[PaginaExtraida]] = extrair_paginas,
    baixar_pdf_sem_pagina: bool = False,
    intervalo_segundos: float = INTERVALO_MINIMO_SEGUNDOS,
    dormir: Callable[[float], None] = time.sleep,
) -> RelatorioDomSC:
    """Coleta publicações do DOM/SC (CIGA) no período e grava apenas páginas do tema."""
    if data_inicio > data_fim:
        raise ValueError("data_inicio não pode ser maior que data_fim.")

    config = carregar_configuracoes()
    url_banco = database_url or config.DATABASE_URL
    relatorio = RelatorioDomSC(simulado=simular)

    def _executar(
        cliente_ativo: ClienteCigaDados,
        conexao: psycopg.Connection | None,
        mapa_ativo: dict[str, Municipio] | None,
    ) -> None:
        pacotes = cliente_ativo.listar_zips(data_inicio, data_fim)
        relatorio.zips_encontrados = len(pacotes)
        if not pacotes:
            return

        # Avisa no log quais dias do intervalo não têm os 3 ZIPs habituais.
        contagem_por_dia: dict[date, int] = defaultdict(int)
        for p in pacotes:
            contagem_por_dia[p.data] += 1
        dia = data_inicio
        while dia <= data_fim:
            qtd = contagem_por_dia.get(dia, 0)
            if qtd < 3:
                logger.info("Dia %s com %d ZIP(s) disponível(is) (esperado até 3).", dia, qtd)
            dia += timedelta(days=1)

        for pacote in pacotes:
            try:
                conteudo_zip = cliente_ativo.baixar_zip(pacote.url)
                resultado = ler_pacote_zip(conteudo_zip, pacote.data)
                relatorio.zips_processados += 1

                for ato in resultado.autopublicacoes:
                    _processar_autopublicacao(
                        ato,
                        mapa_municipios=mapa_ativo,
                        conexao=conexao,
                        relatorio=relatorio,
                        simular=simular,
                        baixar_pdf_fn=baixar_pdf_fn,
                        extrair_paginas_fn=extrair_paginas_fn,
                        baixar_pdf_sem_pagina=baixar_pdf_sem_pagina,
                    )

                _processar_edicao_ordinaria(
                    resultado,
                    mapa_municipios=mapa_ativo,
                    conexao=conexao,
                    relatorio=relatorio,
                    simular=simular,
                    baixar_pdf_fn=baixar_pdf_fn,
                    extrair_paginas_fn=extrair_paginas_fn,
                    baixar_pdf_sem_pagina=baixar_pdf_sem_pagina,
                )
            except Exception as erro:
                relatorio.falhas += 1
                mensagem = f"{pacote.data.isoformat()} ({pacote.url}): {type(erro).__name__}: {erro}"
                relatorio.erros.append(mensagem)
                logger.warning("Falha ao processar pacote DOM/SC: %s", mensagem)

    def _rodar_com_cliente(cliente_ativo: ClienteCigaDados) -> None:
        if simular:
            if mapa_municipios is not None:
                _executar(cliente_ativo, None, mapa_municipios)
                return
            try:
                with obter_conexao(url_banco, registrar_vetor=False) as conexao_leitura:
                    mapa = carregar_mapa_municipios_sc(conexao_leitura)
            except Exception as erro:
                logger.warning(
                    "Simulação sem consulta à tabela municipios (%s); usando nomes brutos.",
                    erro,
                )
                mapa = None
            _executar(cliente_ativo, None, mapa)
            return

        with obter_conexao(url_banco, registrar_vetor=False) as conexao:
            mapa = (
                mapa_municipios
                if mapa_municipios is not None
                else carregar_mapa_municipios_sc(conexao)
            )
            if not mapa:
                raise ErroDomSC(
                    "Tabela `municipios` sem registros de SC. "
                    "Rode `python -m app.coleta.municipios --carregar` antes."
                )
            _executar(cliente_ativo, conexao, mapa)

    if cliente is None:
        with ClienteCigaDados(
            intervalo_minimo_segundos=intervalo_segundos,
            dormir=dormir,
        ) as cliente_proprio:
            _rodar_com_cliente(cliente_proprio)
    else:
        _rodar_com_cliente(cliente)

    return relatorio


def _criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Coleta publicações do DOM/SC via pacotes ZIP abertos do CIGA "
            "(dados.ciga.sc.gov.br, sem /api/, 1 req a cada 10 s)."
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
        "--simular",
        action="store_true",
        help="Baixa os ZIPs e mostra o resumo sem gravar no banco de dados.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = _criar_parser().parse_args(argv)
    relatorio = coletar_dom_sc(args.desde, args.ate, simular=args.simular)
    print(relatorio.formatar())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
