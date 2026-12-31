"""Coletor do Diário Oficial da União (DOU) via INLABS (Imprensa Nacional).

Fluxo oficial documentado em `github.com/Imprensa-Nacional/inlabs`:
  1. Autenticação: `POST https://inlabs.in.gov.br/logar.php` (form-urlencoded com
     `email` e `password`), que devolve o cookie `inlabs_session_cookie`.
  2. Download do pacote XML por data e seção:
     `GET https://inlabs.in.gov.br/index.php?p=AAAA-MM-DD&dl=AAAA-MM-DD-{SECAO}.zip`
     com cabeçalho `origem: 736372697074`.

Cuidados adotados:
  - As credenciais vêm apenas de `INLABS_EMAIL` e `INLABS_SENHA` (campos `SecretStr`
    em `app/config.py`). Nunca são registradas em log, erro ou relatório.
  - Pausa mínima de 1 s entre requisições e User-Agent genérico sem dados pessoais.
  - Se o servidor responder com bloqueio de WAF / anti-bot (403, 429 ou página
    de verificação), a coleta para imediatamente sem tentar contornar.
  - Cada matéria do XML passa individualmente pelo filtro `pagina_do_tema`; as
    matérias aprovadas são agrupadas por `(data, seção)` e por `numberPage` real
    e gravadas com `gravar_diario(..., fonte="dou", territorio_id="BR",
    municipio="União", uf="BR", filtrar_tema=False)`.
  - O link salvo na edição usa a URL pública oficial em `pesquisa.in.gov.br`
    presente no atributo `pdfPage` do próprio XML (convertida para `https://`,
    com `pagina=1` para a edição). Sem `pdfPage`, usa a URL de PDF do INLABS.

Uso:
    python -m app.coleta.fontes.dou_inlabs --desde 2026-12-28 --ate 2026-12-30 --simular
    python -m app.coleta.fontes.dou_inlabs --desde 2026-12-28 --ate 2026-12-30 --secoes DO1,DO2,DO3
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
import html as html_mod
import io
import logging
import re
import time
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
import xml.etree.ElementTree as ET
import zipfile

import httpx
import psycopg

from app.coleta.gravar import gravar_diario
from app.coleta.pdf import PaginaExtraida, calcular_hash
from app.coleta.tema import pagina_do_tema
from app.config import Configuracoes, carregar_configuracoes
from app.db import obter_conexao

logger = logging.getLogger(__name__)

NOME_FONTE = "dou"
TERRITORIO_ID = "BR"
NOME_MUNICIPIO = "União"
UF = "BR"

SECOES_PADRAO: tuple[str, ...] = ("DO1", "DO2", "DO3")
SECOES_VALIDAS: tuple[str, ...] = ("DO1", "DO2", "DO3", "DO1E", "DO2E", "DO3E")

URL_BASE_INLABS = "https://inlabs.in.gov.br"
URL_LOGIN_INLABS = f"{URL_BASE_INLABS}/logar.php"
URL_DOWNLOAD_INLABS = f"{URL_BASE_INLABS}/index.php"
HEADER_ORIGEM_INLABS = "736372697074"
COOKIE_SESSAO = "inlabs_session_cookie"
USER_AGENT_PADRAO = "diario-aberto/0.1 (coleta educada de dados publicos)"

INTERVALO_MINIMO_SEGUNDOS = 1.0
TIMEOUT_LOGIN_SEGUNDOS = 30.0
TIMEOUT_DOWNLOAD_SEGUNDOS = 120.0
MAX_TENTATIVAS_DOWNLOAD = 3
ESPERA_BASE_SEGUNDOS = 2.0
STATUS_RETENTAVEIS = frozenset({500, 502, 503, 504})
STATUS_BLOQUEIO_WAF = frozenset({403, 429})

_MARCADORES_WAF: tuple[str, ...] = (
    "request rejected",
    "security verification",
    "check point",
    "access denied",
    "captcha",
    "cf-challenge",
    "attention required!",
)

_PADRAO_COMENTARIO_HTML = re.compile(r"<!--.*?-->", re.DOTALL)
_PADRAO_SCRIPT_STYLE = re.compile(
    r"<(script|style)\b[^>]*>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)
_PADRAO_BR = re.compile(r"<br\s*/?>", re.IGNORECASE)
_PADRAO_FIM_BLOCO = re.compile(
    r"</(?:p|div|tr|li|h[1-6]|table|blockquote)>",
    re.IGNORECASE,
)
_PADRAO_FIM_CELULA = re.compile(r"</(?:td|th)>", re.IGNORECASE)
_PADRAO_TAGS = re.compile(r"<[^>]+>")
_PADRAO_ESPACOS_LINHA = re.compile(r"[ \t\f\v]+")
_PADRAO_QUEBRAS_MULTIPLAS = re.compile(r"\n{3,}")
_PADRAO_DATA_BR = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")
_PADRAO_ENTIDADE_XML_PERIGOSA = re.compile(rb"<!(?:ENTITY|DOCTYPE)\b", re.IGNORECASE)


class ErroInlabs(RuntimeError):
    """Erro geral ao autenticar, baixar ou ler pacotes do INLABS."""


class ErroCredenciaisInlabs(ErroInlabs):
    """Credenciais ausentes ou recusadas pelo INLABS."""


class ErroBloqueioWAF(ErroInlabs):
    """Bloqueio de WAF ou desafio anti-bot detectado (interrompe a coleta)."""


@dataclass(frozen=True)
class MateriaDOU:
    """Uma matéria extraída de um arquivo XML dentro do pacote diário do INLABS."""

    id_materia: str
    secao: str
    data: date
    edicao: str | None
    numero_pagina: int
    url_pagina: str
    orgao: str
    tipo: str
    titulo: str
    texto: str
    nome_arquivo: str = ""


@dataclass(frozen=True)
class SecaoDOU:
    """Resumo e páginas filtradas de uma seção diária do DOU (ex.: DO3)."""

    data: date
    secao: str
    edicao: str
    extra: bool
    url_edicao: str
    hash_zip: str
    materias_total: int
    materias_tema: int
    paginas_tema: list[PaginaExtraida]
    erros_xml: int = 0


@dataclass
class RelatorioColetaDOU:
    """Contadores e ocorrências de uma execução do coletor DOU/INLABS."""

    dias_verificados: int = 0
    secoes_consultadas: int = 0
    secoes_baixadas: int = 0
    secoes_nao_encontradas: int = 0
    secoes_puladas: int = 0
    secoes_falhas: int = 0
    materias_lidas: int = 0
    materias_do_tema: int = 0
    erros_xml: int = 0
    diarios_novos: int = 0
    diarios_repetidos: int = 0
    paginas_gravadas: int = 0
    trechos_gravados: int = 0
    bloqueio_waf: bool = False
    erros: list[str] = field(default_factory=list)
    simulado: bool = False

    def formatar(self) -> str:
        modo = " (SIMULAÇÃO)" if self.simulado else ""
        linhas = [
            f"Relatório da coleta DOU/INLABS ({TERRITORIO_ID}/{UF}){modo}:",
            f"  dias_verificados: {self.dias_verificados}",
            f"  secoes_consultadas: {self.secoes_consultadas}",
            f"  secoes_baixadas: {self.secoes_baixadas}",
            f"  secoes_nao_encontradas: {self.secoes_nao_encontradas}",
            f"  secoes_puladas: {self.secoes_puladas}",
            f"  secoes_falhas: {self.secoes_falhas}",
            f"  materias_lidas: {self.materias_lidas}",
            f"  materias_do_tema: {self.materias_do_tema}",
            f"  erros_xml: {self.erros_xml}",
            f"  diarios_novos: {self.diarios_novos}",
            f"  diarios_repetidos: {self.diarios_repetidos}",
            f"  paginas_gravadas: {self.paginas_gravadas}",
            f"  trechos_gravados: {self.trechos_gravados}",
            f"  bloqueio_waf: {self.bloqueio_waf}",
        ]
        if self.erros:
            linhas.append("  erros:")
            for erro in self.erros:
                linhas.append(f"    - {erro}")
        return "\n".join(linhas)


def _limpar_texto_linha(texto: str | None) -> str:
    if not texto:
        return ""
    return re.sub(r"\s+", " ", texto.replace("\x00", "")).strip()


def _parsear_data_br(texto: str | None, fallback: date) -> date:
    limpo = _limpar_texto_linha(texto)
    correspondencia = _PADRAO_DATA_BR.match(limpo)
    if not correspondencia:
        return fallback
    dia, mes, ano = (int(parte) for parte in correspondencia.groups())
    try:
        return date(ano, mes, dia)
    except ValueError:
        return fallback


def html_para_texto(conteudo: str | None) -> str:
    """Converte o HTML embutido em `<Texto>` do XML do DOU para texto limpo."""
    if not conteudo:
        return ""
    texto = conteudo.replace("\x00", "")
    texto = _PADRAO_COMENTARIO_HTML.sub(" ", texto)
    texto = _PADRAO_SCRIPT_STYLE.sub(" ", texto)
    texto = _PADRAO_BR.sub("\n", texto)
    texto = _PADRAO_FIM_CELULA.sub(" ", texto)
    texto = _PADRAO_FIM_BLOCO.sub("\n", texto)
    texto = _PADRAO_TAGS.sub(" ", texto)
    texto = html_mod.unescape(texto)
    texto = texto.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")

    linhas: list[str] = []
    for linha in texto.split("\n"):
        limpa = _PADRAO_ESPACOS_LINHA.sub(" ", linha).strip()
        linhas.append(limpa)

    juntado = "\n".join(linhas)
    juntado = _PADRAO_QUEBRAS_MULTIPLAS.sub("\n\n", juntado)
    return juntado.strip()


def normalizar_url_pagina(url_bruta: str | None, *, pagina: int | None = None) -> str:
    """Normaliza a URL `pdfPage` do XML (HTTPS para `pesquisa.in.gov.br` e página opcional)."""
    limpa = _limpar_texto_linha(url_bruta)
    if not limpa:
        return ""
    partes = urlparse(limpa)
    if partes.scheme not in ("http", "https") or not partes.netloc:
        return ""

    esquema = "https" if partes.netloc.lower() == "pesquisa.in.gov.br" else partes.scheme
    query = parse_qsl(partes.query, keep_blank_values=True)
    if pagina is not None:
        novos_params: list[tuple[str, str]] = []
        substituiu = False
        for chave, valor in query:
            if chave.lower() == "pagina":
                novos_params.append((chave, str(pagina)))
                substituiu = True
            else:
                novos_params.append((chave, valor))
        if not substituiu:
            novos_params.append(("pagina", str(pagina)))
        query = novos_params

    return urlunparse(partes._replace(scheme=esquema, query=urlencode(query)))


def url_pdf_inlabs(data_ref: date, secao: str) -> str:
    """Fallback para a URL oficial do PDF assinado no INLABS quando falta `pdfPage`."""
    secao_pdf = secao.strip().lower().rstrip("e")
    if secao_pdf not in ("do1", "do2", "do3"):
        secao_pdf = "do3"
    data_iso = data_ref.isoformat()
    data_sub = data_ref.strftime("%Y_%m_%d")
    return f"{URL_DOWNLOAD_INLABS}?p={data_iso}&dl={data_sub}_ASSINADO_{secao_pdf}.pdf"


def _extrair_numero_pagina(number_page: str | None, url_pagina: str) -> int | None:
    limpo = _limpar_texto_linha(number_page)
    if limpo.isdigit():
        valor = int(limpo)
        if valor > 0:
            return valor

    if url_pagina:
        for chave, valor in parse_qsl(urlparse(url_pagina).query):
            if chave.lower() == "pagina" and valor.isdigit():
                numero = int(valor)
                if numero > 0:
                    return numero
    return None


def _montar_titulo(
    identifica: str,
    titulo: str,
    subtitulo: str,
    ementa: str,
    tipo: str,
) -> str:
    partes: list[str] = []
    vistos: set[str] = set()
    for candidato in (identifica, titulo, subtitulo, ementa):
        limpo = _limpar_texto_linha(candidato)
        if limpo and limpo.casefold() not in vistos:
            partes.append(limpo)
            vistos.add(limpo.casefold())
    if not partes and tipo:
        return _limpar_texto_linha(tipo)
    return " — ".join(partes)


def _montar_texto_materia(orgao: str, titulo: str, corpo: str) -> str:
    blocos: list[str] = []
    if orgao:
        blocos.append(f"Órgão: {orgao}")
    if titulo:
        blocos.append(titulo)
    if corpo:
        blocos.append(corpo)
    return "\n\n".join(blocos).strip()


def parsear_xml_materia(
    conteudo_xml: bytes,
    *,
    secao_esperada: str,
    data_esperada: date,
    nome_arquivo: str = "",
) -> MateriaDOU | None:
    """Lê um arquivo XML individual de matéria do pacote do INLABS.

    Retorna `None` se o XML não tiver `<article>` ou não informar número de página válido.
    """
    if _PADRAO_ENTIDADE_XML_PERIGOSA.search(conteudo_xml):
        raise ET.ParseError("Declaração DOCTYPE/ENTITY não permitida no XML.")

    raiz = ET.fromstring(conteudo_xml)
    artigo = raiz if raiz.tag == "article" else raiz.find(".//article")
    if artigo is None:
        return None

    atributos = artigo.attrib
    url_pagina = normalizar_url_pagina(atributos.get("pdfPage"))
    numero_pagina = _extrair_numero_pagina(atributos.get("numberPage"), url_pagina)
    if numero_pagina is None:
        return None

    secao = _limpar_texto_linha(atributos.get("pubName")).upper() or secao_esperada.upper()
    data_pub = _parsear_data_br(atributos.get("pubDate"), data_esperada)
    edicao = _limpar_texto_linha(atributos.get("editionNumber")) or None
    orgao_bruto = _limpar_texto_linha(atributos.get("artCategory"))
    orgao = " / ".join(parte.strip() for parte in orgao_bruto.split("/") if parte.strip())
    tipo = _limpar_texto_linha(atributos.get("artType"))
    id_materia = (
        _limpar_texto_linha(atributos.get("idMateria"))
        or _limpar_texto_linha(atributos.get("id"))
        or nome_arquivo
    )

    identifica = html_para_texto(artigo.findtext(".//Identifica"))
    titulo_el = html_para_texto(artigo.findtext(".//Titulo"))
    subtitulo = html_para_texto(artigo.findtext(".//SubTitulo"))
    ementa = html_para_texto(artigo.findtext(".//Ementa"))
    corpo = html_para_texto(artigo.findtext(".//Texto"))

    titulo = _montar_titulo(identifica, titulo_el, subtitulo, ementa, tipo)
    texto = _montar_texto_materia(orgao, titulo, corpo)
    if not texto:
        return None

    return MateriaDOU(
        id_materia=id_materia,
        secao=secao,
        data=data_pub,
        edicao=edicao,
        numero_pagina=numero_pagina,
        url_pagina=url_pagina,
        orgao=orgao,
        tipo=tipo,
        titulo=titulo,
        texto=texto,
        nome_arquivo=nome_arquivo,
    )


def _formatar_edicao(numero_edicao: str | None, secao: str) -> str:
    secao_limpa = secao.strip().upper()
    if numero_edicao:
        return f"{numero_edicao.strip()} ({secao_limpa})"
    return secao_limpa


def ler_pacote_zip_dou(
    conteudo_zip: bytes,
    *,
    data: date,
    secao: str,
) -> SecaoDOU:
    """Abre um `.zip` diário do INLABS, filtra matérias do tema e agrupa por página real."""
    secao_limpa = secao.strip().upper()
    try:
        arquivo_zip = zipfile.ZipFile(io.BytesIO(conteudo_zip))
    except zipfile.BadZipFile as erro:
        raise ErroInlabs(
            f"Pacote ZIP inválido recebido para {data.isoformat()} {secao_limpa}."
        ) from erro

    materias_total = 0
    materias_tema = 0
    erros_xml = 0
    numero_edicao: str | None = None
    primeira_url_pdf = ""
    por_pagina: dict[int, list[MateriaDOU]] = defaultdict(list)

    with arquivo_zip:
        nomes_xml = sorted(
            nome
            for nome in arquivo_zip.namelist()
            if not nome.endswith("/") and nome.lower().endswith(".xml")
        )
        for nome in nomes_xml:
            bruto = arquivo_zip.read(nome)
            try:
                materia = parsear_xml_materia(
                    bruto,
                    secao_esperada=secao_limpa,
                    data_esperada=data,
                    nome_arquivo=nome,
                )
            except ET.ParseError:
                erros_xml += 1
                logger.warning("XML inválido ignorado em %s %s: %s", data, secao_limpa, nome)
                continue

            if materia is None:
                continue

            materias_total += 1
            if numero_edicao is None and materia.edicao:
                numero_edicao = materia.edicao
            if not primeira_url_pdf and materia.url_pagina:
                primeira_url_pdf = materia.url_pagina

            if pagina_do_tema(materia.texto):
                materias_tema += 1
                por_pagina[materia.numero_pagina].append(materia)

    paginas_tema: list[PaginaExtraida] = []
    for numero_pagina in sorted(por_pagina):
        materias_pagina = sorted(
            por_pagina[numero_pagina],
            key=lambda m: (m.id_materia, m.nome_arquivo),
        )
        texto_pagina = "\n\n---\n\n".join(m.texto for m in materias_pagina)
        paginas_tema.append(PaginaExtraida(numero=numero_pagina, texto=texto_pagina))

    url_edicao = (
        normalizar_url_pagina(primeira_url_pdf, pagina=1)
        if primeira_url_pdf
        else url_pdf_inlabs(data, secao_limpa)
    )
    return SecaoDOU(
        data=data,
        secao=secao_limpa,
        edicao=_formatar_edicao(numero_edicao, secao_limpa),
        extra=secao_limpa.endswith("E"),
        url_edicao=url_edicao,
        hash_zip=calcular_hash(conteudo_zip),
        materias_total=materias_total,
        materias_tema=materias_tema,
        paginas_tema=paginas_tema,
        erros_xml=erros_xml,
    )


def _parece_bloqueio_waf(resposta: httpx.Response) -> bool:
    if resposta.status_code in STATUS_BLOQUEIO_WAF:
        return True
    if resposta.content[:2] == b"PK":
        return False
    content_type = resposta.headers.get("content-type", "").lower()
    if "html" not in content_type and "text" not in content_type:
        return False
    trecho = resposta.text[:4000].lower()
    return any(marcador in trecho for marcador in _MARCADORES_WAF)


def _limpar_segredos_texto(texto: str, email: str, senha: str) -> str:
    resultado = texto
    if senha:
        resultado = resultado.replace(senha, "[OCULTO]")
    if email:
        resultado = resultado.replace(email, "[EMAIL]")
    return resultado


class ClienteInlabs:
    """Cliente HTTP educado com sessão autenticada para o portal INLABS."""

    def __init__(
        self,
        email: str,
        senha: str,
        *,
        intervalo_minimo_segundos: float = INTERVALO_MINIMO_SEGUNDOS,
        cliente_http: httpx.Client | None = None,
        dormir: Callable[[float], None] = time.sleep,
        relogio: Callable[[], float] = time.monotonic,
        timeout_login_segundos: float = TIMEOUT_LOGIN_SEGUNDOS,
        timeout_download_segundos: float = TIMEOUT_DOWNLOAD_SEGUNDOS,
        max_tentativas: int = MAX_TENTATIVAS_DOWNLOAD,
    ) -> None:
        email_limpo = email.strip()
        senha_limpa = senha.strip()
        if not email_limpo or not senha_limpa:
            raise ErroCredenciaisInlabs(
                "Credenciais INLABS_EMAIL e INLABS_SENHA não configuradas."
            )
        if intervalo_minimo_segundos < 0:
            raise ValueError("intervalo_minimo_segundos não pode ser negativo.")
        if max_tentativas <= 0:
            raise ValueError("max_tentativas deve ser maior que zero.")

        self._email = email_limpo
        self._senha = senha_limpa
        self._intervalo = intervalo_minimo_segundos
        self._dormir = dormir
        self._relogio = relogio
        self._timeout_login = timeout_login_segundos
        self._timeout_download = timeout_download_segundos
        self._max_tentativas = max_tentativas
        self._ultima_requisicao: float | None = None
        self._cookie_sessao: str | None = None

        self._cliente_proprio = cliente_http is None
        self._cliente = cliente_http or httpx.Client(
            timeout=timeout_download_segundos,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT_PADRAO},
        )

    def __enter__(self) -> ClienteInlabs:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        if self._cliente_proprio:
            self._cliente.close()

    def _aguardar_ritmo(self) -> None:
        if self._ultima_requisicao is not None and self._intervalo > 0:
            decorrido = self._relogio() - self._ultima_requisicao
            espera = self._intervalo - decorrido
            if espera > 0:
                self._dormir(espera)
        self._ultima_requisicao = self._relogio()

    def _verificar_waf(self, resposta: httpx.Response, contexto: str) -> None:
        if _parece_bloqueio_waf(resposta):
            raise ErroBloqueioWAF(
                f"Bloqueio WAF/anti-bot detectado no INLABS ({contexto}, "
                f"HTTP {resposta.status_code}). Coleta interrompida."
            )

    def login(self) -> None:
        """Autentica no INLABS e armazena o cookie de sessão em memória."""
        self._aguardar_ritmo()
        headers = {
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "User-Agent": USER_AGENT_PADRAO,
        }
        try:
            resposta = self._cliente.post(
                URL_LOGIN_INLABS,
                data={"email": self._email, "password": self._senha},
                headers=headers,
                timeout=self._timeout_login,
            )
        except (httpx.TimeoutException, httpx.TransportError) as erro:
            mensagem = _limpar_segredos_texto(str(erro), self._email, self._senha)
            raise ErroInlabs(f"Falha de conexão ao autenticar no INLABS: {mensagem}") from erro

        self._verificar_waf(resposta, "login")
        if resposta.status_code >= 400:
            raise ErroInlabs(f"Erro HTTP {resposta.status_code} ao autenticar no INLABS.")

        cookie = self._cliente.cookies.get(COOKIE_SESSAO) or resposta.cookies.get(COOKIE_SESSAO)
        if not cookie:
            raise ErroCredenciaisInlabs(
                "Falha ao obter cookie de sessão do INLABS. Verifique INLABS_EMAIL e INLABS_SENHA."
            )
        self._cookie_sessao = cookie

    def baixar_pacote_xml(self, data_ref: date, secao: str) -> bytes | None:
        """Baixa o pacote `.zip` XML de uma data e seção.

        Retorna `None` quando a seção não existe naquela data (HTTP 404).
        Levanta `ErroBloqueioWAF` imediatamente se detectar bloqueio.
        """
        secao_limpa = secao.strip().upper()
        if secao_limpa not in SECOES_VALIDAS:
            raise ValueError(f"Seção DOU inválida: {secao_limpa!r}")

        if not self._cookie_sessao:
            self.login()

        data_iso = data_ref.isoformat()
        url = f"{URL_DOWNLOAD_INLABS}?p={data_iso}&dl={data_iso}-{secao_limpa}.zip"
        headers: dict[str, str] = {
            "origem": HEADER_ORIGEM_INLABS,
            "User-Agent": USER_AGENT_PADRAO,
        }
        if not self._cliente.cookies.get(COOKIE_SESSAO) and self._cookie_sessao:
            headers["Cookie"] = f"{COOKIE_SESSAO}={self._cookie_sessao}"

        ultimo_erro = "erro desconhecido"
        for tentativa in range(self._max_tentativas):
            self._aguardar_ritmo()
            try:
                resposta = self._cliente.get(
                    url,
                    headers=headers,
                    timeout=self._timeout_download,
                )
            except (httpx.TimeoutException, httpx.TransportError) as erro:
                ultimo_erro = _limpar_segredos_texto(
                    f"{type(erro).__name__}: {erro}", self._email, self._senha
                )
                if tentativa + 1 < self._max_tentativas:
                    self._dormir(ESPERA_BASE_SEGUNDOS * (2**tentativa))
                    continue
                raise ErroInlabs(
                    f"Falha ao baixar {data_iso}-{secao_limpa}.zip: {ultimo_erro}"
                ) from erro

            self._verificar_waf(resposta, f"{data_iso}-{secao_limpa}.zip")

            if resposta.status_code == 404:
                return None

            if resposta.status_code in STATUS_RETENTAVEIS:
                ultimo_erro = f"HTTP {resposta.status_code}"
                if tentativa + 1 < self._max_tentativas:
                    self._dormir(ESPERA_BASE_SEGUNDOS * (2**tentativa))
                    continue
                raise ErroInlabs(
                    f"Falha ao baixar {data_iso}-{secao_limpa}.zip após "
                    f"{self._max_tentativas} tentativa(s): {ultimo_erro}"
                )

            if resposta.status_code >= 400:
                raise ErroInlabs(
                    f"Erro HTTP {resposta.status_code} ao baixar {data_iso}-{secao_limpa}.zip."
                )

            conteudo = resposta.content
            if conteudo[:2] == b"PK":
                return conteudo

            texto_baixo = resposta.text[:1000].lower()
            if not conteudo or "não encontrado" in texto_baixo or "nao encontrado" in texto_baixo:
                return None

            raise ErroInlabs(
                f"Resposta inesperada (não é ZIP) para {data_iso}-{secao_limpa}.zip "
                f"(content-type={resposta.headers.get('content-type', '')!r})."
            )

        raise ErroInlabs(f"Falha ao baixar {data_iso}-{secao_limpa}.zip: {ultimo_erro}")


def _secao_ja_gravada(
    conexao: psycopg.Connection,
    data_ref: date,
    secao: str,
) -> bool:
    linha = conexao.execute(
        """
        SELECT 1
        FROM diarios
        WHERE fonte = %s
          AND territorio_id = %s
          AND data = %s
          AND (edicao = %s OR edicao LIKE %s)
        LIMIT 1
        """,
        (NOME_FONTE, TERRITORIO_ID, data_ref, secao, f"%({secao})"),
    ).fetchone()
    return linha is not None


def _iterar_datas(data_inicio: date, data_fim: date):
    atual = data_inicio
    while atual <= data_fim:
        yield atual
        atual += timedelta(days=1)


def _normalizar_secoes(secoes: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    resultado: list[str] = []
    vistas: set[str] = set()
    for item in secoes:
        limpa = item.strip().upper()
        if not limpa:
            continue
        if limpa not in SECOES_VALIDAS:
            raise ValueError(
                f"Seção inválida: {limpa!r}. Opções aceitas: {', '.join(SECOES_VALIDAS)}."
            )
        if limpa not in vistas:
            resultado.append(limpa)
            vistas.add(limpa)
    if not resultado:
        raise ValueError("Informe ao menos uma seção DOU válida.")
    return tuple(resultado)


def coletar_dou_inlabs(
    data_inicio: date,
    data_fim: date,
    *,
    secoes: tuple[str, ...] | list[str] = SECOES_PADRAO,
    cliente: ClienteInlabs,
    conexao: psycopg.Connection | None = None,
    simular: bool = False,
    forcar: bool = False,
) -> RelatorioColetaDOU:
    """Baixa pacotes XML do DOU por dia/seção, filtra pelo tema e grava no banco."""
    if data_inicio > data_fim:
        raise ValueError("A data inicial não pode ser posterior à data final.")
    if not simular and conexao is None:
        raise ValueError("Uma conexão com o banco é obrigatória quando simular=False.")

    secoes_norm = _normalizar_secoes(secoes)
    relatorio = RelatorioColetaDOU(simulado=simular)

    for data_ref in _iterar_datas(data_inicio, data_fim):
        relatorio.dias_verificados += 1
        for secao in secoes_norm:
            if not forcar and conexao is not None and _secao_ja_gravada(conexao, data_ref, secao):
                relatorio.secoes_puladas += 1
                continue

            relatorio.secoes_consultadas += 1
            try:
                conteudo_zip = cliente.baixar_pacote_xml(data_ref, secao)
            except ErroBloqueioWAF as erro:
                relatorio.bloqueio_waf = True
                relatorio.secoes_falhas += 1
                relatorio.erros.append(str(erro))
                logger.error("%s", erro)
                return relatorio
            except ErroCredenciaisInlabs as erro:
                relatorio.secoes_falhas += 1
                relatorio.erros.append(str(erro))
                logger.error("%s", erro)
                return relatorio
            except ErroInlabs as erro:
                relatorio.secoes_falhas += 1
                relatorio.erros.append(f"{data_ref.isoformat()} {secao}: {erro}")
                logger.warning("Falha em %s %s: %s", data_ref, secao, erro)
                continue

            if conteudo_zip is None:
                relatorio.secoes_nao_encontradas += 1
                continue

            relatorio.secoes_baixadas += 1
            try:
                secao_dou = ler_pacote_zip_dou(conteudo_zip, data=data_ref, secao=secao)
            except ErroInlabs as erro:
                relatorio.secoes_falhas += 1
                relatorio.erros.append(f"{data_ref.isoformat()} {secao}: {erro}")
                continue

            relatorio.materias_lidas += secao_dou.materias_total
            relatorio.materias_do_tema += secao_dou.materias_tema
            relatorio.erros_xml += secao_dou.erros_xml

            if not secao_dou.paginas_tema:
                continue

            if simular or conexao is None:
                relatorio.paginas_gravadas += len(secao_dou.paginas_tema)
                continue

            resultado = gravar_diario(
                conexao,
                fonte=NOME_FONTE,
                territorio_id=TERRITORIO_ID,
                municipio=NOME_MUNICIPIO,
                uf=UF,
                data=secao_dou.data,
                url=secao_dou.url_edicao,
                hash=secao_dou.hash_zip,
                paginas=secao_dou.paginas_tema,
                edicao=secao_dou.edicao,
                extra=secao_dou.extra,
                filtrar_tema=False,
            )
            if resultado.novo:
                relatorio.diarios_novos += 1
            else:
                relatorio.diarios_repetidos += 1
            relatorio.paginas_gravadas += resultado.paginas_gravadas
            relatorio.trechos_gravados += resultado.trechos_gravados

    return relatorio


def _parsear_data_iso(valor: str) -> date:
    try:
        return date.fromisoformat(valor.strip())
    except ValueError as erro:
        raise argparse.ArgumentTypeError(
            f"Data inválida: {valor!r}. Use o formato AAAA-MM-DD."
        ) from erro


def _criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Coleta matérias de concursos do DOU via INLABS (XML)."
    )
    parser.add_argument(
        "--desde",
        required=True,
        type=_parsear_data_iso,
        help="Data inicial (AAAA-MM-DD).",
    )
    parser.add_argument(
        "--ate",
        required=True,
        type=_parsear_data_iso,
        help="Data final (AAAA-MM-DD).",
    )
    parser.add_argument(
        "--secoes",
        default=",".join(SECOES_PADRAO),
        help="Seções separadas por vírgula (padrão: DO1,DO2,DO3).",
    )
    parser.add_argument(
        "--simular",
        action="store_true",
        help="Baixa, filtra e mostra o relatório sem gravar no banco.",
    )
    parser.add_argument(
        "--forcar",
        action="store_true",
        help="Baixa mesmo se a seção já existir para a data no banco.",
    )
    return parser


def _obter_credenciais(config: Configuracoes) -> tuple[str, str]:
    email = config.inlabs_email.get_secret_value() if config.inlabs_email else ""
    senha = config.inlabs_senha.get_secret_value() if config.inlabs_senha else ""
    if not email or not senha:
        raise ErroCredenciaisInlabs(
            "Defina INLABS_EMAIL e INLABS_SENHA no ambiente (ou .env) antes de executar."
        )
    return email, senha


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    args = _criar_parser().parse_args(argv)
    if args.desde > args.ate:
        print("Erro: --desde não pode ser posterior a --ate.")
        return 1

    try:
        secoes = _normalizar_secoes(args.secoes.split(","))
    except ValueError as erro:
        print(f"Erro: {erro}")
        return 1

    config = carregar_configuracoes()
    try:
        email, senha = _obter_credenciais(config)
    except ErroCredenciaisInlabs as erro:
        print(f"Erro: {erro}")
        return 1

    with ClienteInlabs(email, senha) as cliente:
        if args.simular:
            relatorio = coletar_dou_inlabs(
                args.desde,
                args.ate,
                secoes=secoes,
                cliente=cliente,
                simular=True,
                forcar=args.forcar,
            )
        else:
            with obter_conexao(config.DATABASE_URL, registrar_vetor=False) as conexao:
                relatorio = coletar_dou_inlabs(
                    args.desde,
                    args.ate,
                    secoes=secoes,
                    cliente=cliente,
                    conexao=conexao,
                    simular=False,
                    forcar=args.forcar,
                )

    print(relatorio.formatar())
    if relatorio.bloqueio_waf or relatorio.secoes_falhas > 0:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
