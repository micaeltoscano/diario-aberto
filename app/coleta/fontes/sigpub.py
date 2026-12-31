"""Coletor SIGPub (www.diariomunicipal.com.br), começando pela Paraíba (FAMUP).

Inspirado na classe-base `BaseSigpubSpider` dos raspadores do Querido Diário
(https://github.com/okfn-brasil/querido-diario, licença MIT), especificamente
no fluxo de descoberta de edições via endpoint de calendário com CSRF token:
  - GET  /{slug}/                         -> obtém cookie de sessão e `calendar[_token]`
  - POST /{slug}/materia/calendario       -> edições ordinárias da data
  - POST /{slug}/materia/calendario/extra -> edições extraordinárias da data
  - PDF em `{url_arquivos}{link_diario}.pdf`

Observações sobre entidades e separação de páginas:
  - Uma mesma edição PDF mistura vários municípios (e às vezes duas colunas).
  - Prefeituras, municípios, câmaras municipais, fundos municipais e institutos
    de previdência municipais são associados ao respectivo código IBGE da tabela
    `municipios` (normalizando acentos, caixa e pontuação).
  - Consórcios intermunicipais, federações e associações (ex.: FAMUP, UNISEG,
    AMCAP) não pertencem a um único município e são pulados (registrados no relatório).
  - A extração usa `app.coleta.pdf.extrair_paginas`, que prefere
    `pdftotext -bbox-layout` (Poppler) para preservar a ordem correta das duas
    colunas e evitar falhas do `pypdf` em PDFs SIGPub com bytes nulos; sem
    `pdftotext`, cai automaticamente em `pypdf`.
  - Sempre mantém o número real da página no PDF (para citações com `#page=N`).

Uso:
    python -m app.coleta.fontes.sigpub --portal famup --desde 2026-12-29 --ate 2026-12-30 --simular
    python -m app.coleta.fontes.sigpub --portal famup --desde 2026-12-29 --ate 2026-12-30
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
import logging
import re
import time
import unicodedata
from urllib.parse import urljoin
from urllib.robotparser import RobotFileParser

import httpx
import psycopg

from app.coleta.gravar import gravar_diario
from app.coleta.municipios import Municipio
from app.coleta.pdf import PaginaExtraida, calcular_hash, extrair_paginas
from app.coleta.tema import pagina_do_tema
from app.config import carregar_configuracoes
from app.db import obter_conexao

logger = logging.getLogger(__name__)

NOME_FONTE = "sigpub"
URL_BASE_SIGPUB = "https://www.diariomunicipal.com.br"
USER_AGENT_PADRAO = "diario-aberto/0.1 (coleta educada de dados publicos)"
INTERVALO_MINIMO_SEGUNDOS = 1.0
TIMEOUT_SEGUNDOS_PADRAO = 60.0
MAX_TENTATIVAS_PADRAO = 3
ESPERA_BASE_SEGUNDOS_PADRAO = 2.0
STATUS_RETENTAVEIS = frozenset({429, 500, 502, 503, 504})


class ErroSigpub(RuntimeError):
    """Erro ao consultar ou processar um portal SIGPub."""


@dataclass(frozen=True)
class PortalSigpub:
    """Configuração estática de um portal estadual/regional da rede SIGPub."""

    slug: str
    uf: str
    nome: str
    estado_por_extenso: str

    @property
    def url_inicial(self) -> str:
        return f"{URL_BASE_SIGPUB}/{self.slug}/"


# Portais mapeados em docs/fontes/agregadores-municipais.md (30/12/2026).
PORTAIS_SIGPUB: dict[str, PortalSigpub] = {
    "famup": PortalSigpub("famup", "PB", "FAMUP (Paraíba)", "PARAÍBA"),
    "ama": PortalSigpub("ama", "AL", "AMA (Alagoas)", "ALAGOAS"),
    "aam": PortalSigpub("aam", "AM", "AAM (Amazonas)", "AMAZONAS"),
    "amurc": PortalSigpub("amurc", "BA", "AMURC (Bahia)", "BAHIA"),
    "aprece": PortalSigpub("aprece", "CE", "APRECE (Ceará)", "CEARÁ"),
    "agm": PortalSigpub("agm", "GO", "AGM (Goiás)", "GOIÁS"),
    "fgm": PortalSigpub("fgm", "GO", "FGM (Goiás)", "GOIÁS"),
    "amm-mt": PortalSigpub("amm-mt", "MT", "AMM-MT (Mato Grosso)", "MATO GROSSO"),
    "ms": PortalSigpub("ms", "MS", "ASSOMASUL (Mato Grosso do Sul)", "MATO GROSSO DO SUL"),
    "amm-mg": PortalSigpub("amm-mg", "MG", "AMM-MG (Minas Gerais)", "MINAS GERAIS"),
    "famep": PortalSigpub("famep", "PA", "FAMEP (Pará)", "PARÁ"),
    "amp": PortalSigpub("amp", "PR", "AMP (Paraná)", "PARANÁ"),
    "amupe": PortalSigpub("amupe", "PE", "AMUPE (Pernambuco)", "PERNAMBUCO"),
    "appm": PortalSigpub("appm", "PI", "APPM (Piauí)", "PIAUÍ"),
    "aemerj": PortalSigpub("aemerj", "RJ", "AEMERJ (Rio de Janeiro)", "RIO DE JANEIRO"),
    "femurn": PortalSigpub("femurn", "RN", "FEMURN (Rio Grande do Norte)", "RIO GRANDE DO NORTE"),
    "famurs": PortalSigpub("famurs", "RS", "FAMURS (Rio Grande do Sul)", "RIO GRANDE DO SUL"),
    "arom": PortalSigpub("arom", "RO", "AROM (Rondônia)", "RONDÔNIA"),
    "amr": PortalSigpub("amr", "RR", "AMR (Roraima)", "RORAIMA"),
    "apm": PortalSigpub("apm", "SP", "APM (São Paulo)", "SÃO PAULO"),
    "sergipe": PortalSigpub("sergipe", "SE", "Sergipe", "SERGIPE"),
}


@dataclass(frozen=True)
class EdicaoSigpub:
    """Metadados de uma edição retornados pelo endpoint de calendário."""

    portal: str
    uf: str
    data: date
    numero_edicao: str | None
    extra: bool
    link_diario: str
    url_pdf: str


@dataclass(frozen=True)
class PaginaNaoIdentificada:
    """Registro de página que não pôde ser atribuída a um município."""

    numero: int
    motivo: str  # "entidade_nao_municipal" ou "sem_cabecalho"
    entidade: str | None = None


@dataclass
class ResultadoSeparacao:
    """Resultado da separação de um PDF SIGPub em páginas por município."""

    total_paginas: int = 0
    paginas_por_municipio: dict[str, list[PaginaExtraida]] = field(default_factory=dict)
    municipios: dict[str, Municipio] = field(default_factory=dict)
    paginas_sem_municipio: list[PaginaNaoIdentificada] = field(default_factory=list)
    entidades_puladas: dict[str, int] = field(default_factory=dict)
    cabecalhos_ignorados: list[tuple[int, str]] = field(default_factory=list)


@dataclass
class RelatorioColetaSigpub:
    """Resumo final de uma execução do coletor SIGPub."""

    portal: str
    uf: str
    edicoes_encontradas: int = 0
    edicoes_processadas: int = 0
    edicoes_falhas: int = 0
    paginas_lidas: int = 0
    paginas_sem_municipio: int = 0
    paginas_entidade_pulada: int = 0
    municipios_vistos: set[str] = field(default_factory=set)
    municipios_com_tema: set[str] = field(default_factory=set)
    diarios_novos: int = 0
    diarios_repetidos: int = 0
    paginas_gravadas: int = 0
    trechos_gravados: int = 0
    entidades_puladas: dict[str, int] = field(default_factory=dict)
    erros: list[str] = field(default_factory=list)
    simulado: bool = False

    def formatar(self) -> str:
        modo = " (SIMULAÇÃO)" if self.simulado else ""
        linhas = [
            f"Relatório da coleta SIGPub — {self.portal}/{self.uf}{modo}:",
            f"  edicoes_encontradas: {self.edicoes_encontradas}",
            f"  edicoes_processadas: {self.edicoes_processadas}",
            f"  edicoes_falhas: {self.edicoes_falhas}",
            f"  paginas_lidas: {self.paginas_lidas}",
            f"  paginas_sem_municipio: {self.paginas_sem_municipio}",
            f"  paginas_entidade_pulada: {self.paginas_entidade_pulada}",
            f"  municipios_vistos: {len(self.municipios_vistos)}",
            f"  municipios_com_tema: {len(self.municipios_com_tema)}",
            f"  diarios_novos: {self.diarios_novos}",
            f"  diarios_repetidos: {self.diarios_repetidos}",
            f"  paginas_gravadas: {self.paginas_gravadas}",
            f"  trechos_gravados: {self.trechos_gravados}",
        ]
        if self.entidades_puladas:
            linhas.append("  entidades_puladas:")
            for nome, qtd in sorted(self.entidades_puladas.items()):
                linhas.append(f"    - {nome}: {qtd} ocorrência(s)")
        if self.erros:
            linhas.append("  erros:")
            for erro in self.erros:
                linhas.append(f"    - {erro}")
        return "\n".join(linhas)


def normalizar_texto_municipio(texto: str, uf: str | None = None) -> str:
    """Remove acentos, converte para minúsculas e remove pontuação/sufixo UF."""
    sem_acentos = "".join(
        caractere
        for caractere in unicodedata.normalize("NFKD", texto)
        if not unicodedata.combining(caractere)
    )
    limpo = sem_acentos.lower()
    if uf:
        sigla = re.escape(uf.strip().lower())
        limpo = re.sub(rf"\s*[/–—-]\s*{sigla}\b", "", limpo)
    limpo = re.sub(r"[^a-z0-9\s]", " ", limpo)
    return re.sub(r"\s+", " ", limpo).strip()


# Prefixos municipais reconhecidos (prefeituras, câmaras, fundos e institutos).
# A ordem vai do mais específico para o mais genérico.
_PADRAO_PREFIXO_MUNICIPAL = re.compile(
    r"^(?:"
    r"prefeitura\s+(?:do\s+)?municipio\s+(?:de|do|da)\s+"
    r"|prefeitura\s+municipal\s+(?:de|do|da)\s+"
    r"|prefeitura\s+municipal\s+"
    r"|prefeitura\s+(?:de|do|da)\s+"
    r"|municipio\s+(?:de|do|da)\s+"
    r"|camara\s+municipal\s+(?:de|do|da)\s+"
    r"|fundo\s+municipal\s+(?:de|do|da)\s+[a-z]+\s+(?:de|do|da)\s+"
    r"|instituto\s+de\s+previdencia\s+(?:do\s+municipio\s+(?:de|do|da)\s+|dos?\s+servidores\s+(?:de|do|da)\s+|de\s+|do\s+|da\s+)"
    r"|autarquia\s+municipal\s+(?:de|do|da)\s+"
    r")"
)

# Entidades supramunicipais puladas intencionalmente (sem código IBGE único).
_PADRAO_ENTIDADE_NAO_MUNICIPAL = re.compile(
    r"^(?:federacao|associacao|consorcio)\b"
)


class IndiceMunicipios:
    """Resolve nomes de entidades do PDF SIGPub para códigos IBGE de uma UF."""

    def __init__(self, municipios: list[Municipio], uf: str) -> None:
        self.uf = uf.strip().upper()
        self._por_nome: dict[str, Municipio] = {}
        for municipio in municipios:
            if municipio.uf.strip().upper() != self.uf:
                continue
            chave = normalizar_texto_municipio(municipio.nome, self.uf)
            self._por_nome[chave] = municipio

    @classmethod
    def carregar_do_banco(
        cls,
        conexao: psycopg.Connection,
        uf: str,
    ) -> "IndiceMunicipios":
        """Carrega os municípios da UF a partir da tabela `municipios`."""
        uf_limpa = uf.strip().upper()
        linhas = conexao.execute(
            """
            SELECT codigo_ibge, nome, uf, fonte
            FROM municipios
            WHERE uf = %s
            ORDER BY codigo_ibge
            """,
            (uf_limpa,),
        ).fetchall()
        municipios = [
            Municipio(
                codigo_ibge=str(linha[0]),
                nome=str(linha[1]),
                uf=str(linha[2]),
                fonte=str(linha[3]) if linha[3] is not None else None,
            )
            for linha in linhas
        ]
        if not municipios:
            raise ErroSigpub(
                f"Nenhum município encontrado para UF={uf_limpa} na tabela 'municipios'. "
                "Execute 'python -m app.coleta.municipios --carregar' primeiro."
            )
        return cls(municipios, uf_limpa)

    def resolver_cabecalho(
        self,
        linhas: list[str],
        indice_inicio: int,
    ) -> tuple[str, Municipio | None, str]:
        """Tenta resolver 1 ou 2 linhas após `ESTADO DA <UF>`.

        Retorna `(tipo, municipio, texto_cabecalho)`:
          - tipo == "municipio": `municipio` preenchido.
          - tipo == "nao_municipal": federação, associação ou consórcio (deve pular).
          - tipo == "ignorar": não é cabeçalho de seção (ex.: conselho interno, número de pág.).
        """
        if indice_inicio >= len(linhas):
            return ("ignorar", None, "")

        # Tenta juntar 2 linhas primeiro apenas para nomes quebrados (ex.: "... SÃO JOSÉ DE\nCAIANA").
        for quantidade in (1, 2):
            if indice_inicio + quantidade > len(linhas):
                break
            bruto = " ".join(linhas[indice_inicio : indice_inicio + quantidade]).strip()
            normalizado = normalizar_texto_municipio(bruto, self.uf)
            if not normalizado:
                continue

            if _PADRAO_ENTIDADE_NAO_MUNICIPAL.search(normalizado):
                # Inclui a segunda linha quando o nome da entidade quebrou no meio.
                if quantidade == 1 and indice_inicio + 1 < len(linhas):
                    proxima = linhas[indice_inicio + 1].strip()
                    if proxima and (
                        bruto.upper().endswith((" DA", " DE", " DO", " DOS", " DAS"))
                        or "-" in proxima
                    ):
                        continue
                return ("nao_municipal", None, bruto)

            sem_prefixo = _PADRAO_PREFIXO_MUNICIPAL.sub("", normalizado).strip()
            municipio = self._por_nome.get(sem_prefixo)
            if municipio is not None:
                return ("municipio", municipio, bruto)

        # Fallback: remove sufixo de secretaria/setor separado por "-" (ex.: "... - PB").
        bruto_simples = linhas[indice_inicio].strip()
        if "-" in bruto_simples:
            antes_hifen = bruto_simples.split("-", 1)[0].strip()
            norm_simples = normalizar_texto_municipio(antes_hifen, self.uf)
            if _PADRAO_ENTIDADE_NAO_MUNICIPAL.search(norm_simples):
                return ("nao_municipal", None, bruto_simples)
            sem_prefixo = _PADRAO_PREFIXO_MUNICIPAL.sub("", norm_simples).strip()
            municipio = self._por_nome.get(sem_prefixo)
            if municipio is not None:
                return ("municipio", municipio, bruto_simples)

        return ("ignorar", None, bruto_simples)


def _padrao_linha_estado(estado_por_extenso: str) -> re.Pattern[str]:
    normalizado = re.escape(normalizar_texto_municipio(estado_por_extenso))
    return re.compile(rf"^estado\s+d[aeio]\s+{normalizado}$")


def _eh_ruido_pagina(linha: str) -> bool:
    """Identifica cabeçalho/rodapé corrido repetido em todas as páginas do SIGPub."""
    limpa = linha.strip()
    if not limpa:
        return True
    if re.match(r"^\d{1,5}$", limpa):
        return True
    baixa = limpa.lower()
    if "www.diariomunicipal.com.br/" in baixa:
        return True
    if "diário oficial dos municípios do estado" in baixa and "ano " in baixa:
        return True
    return False


def separar_paginas_por_municipio(
    paginas: list[PaginaExtraida],
    indice_municipios: IndiceMunicipios,
    estado_por_extenso: str,
    *,
    filtrar_tema: bool = True,
) -> ResultadoSeparacao:
    """Separa cada página do PDF SIGPub pelos municípios nela presentes.

    Regras:
      - O município ativo (`municipio_atual`) continua nas páginas seguintes até
        surgir um novo cabeçalho válido `ESTADO DA/DE/DO <UF>` + entidade.
      - Em páginas compartilhadas (um município termina na coluna 1 e outro começa
        na coluna 2), cada município recebe APENAS o seu próprio trecho da página,
        mantendo o número real da página no PDF (`#page=N`).
      - Quando `filtrar_tema=True`, o filtro de tema é aplicado no trecho de cada
        município separadamente, evitando atribuir o concurso da coluna 2 ao
        município da coluna 1.
      - Entidades supramunicipais (federações, associações, consórcios) são puladas
        e contabilizadas em `paginas_sem_municipio` e `entidades_puladas`.
    """
    padrao_estado = _padrao_linha_estado(estado_por_extenso)
    resultado = ResultadoSeparacao(total_paginas=len(paginas))

    municipio_atual: Municipio | None = None
    entidade_pulada_atual: str | None = None

    for pagina in paginas:
        linhas = [linha.strip() for linha in pagina.texto.splitlines() if linha.strip()]
        segmentos: list[tuple[str, Municipio | None, str | None, list[str]]] = []

        def _estado_corrente() -> tuple[str, Municipio | None, str | None]:
            if municipio_atual is not None:
                return ("municipio", municipio_atual, None)
            if entidade_pulada_atual is not None:
                return ("nao_municipal", None, entidade_pulada_atual)
            return ("sem_cabecalho", None, None)

        tipo_atual, mun_seg, ent_seg = _estado_corrente()
        linhas_seg: list[str] = []

        def _fechar_segmento() -> None:
            if not linhas_seg:
                return
            conteudo_util = [ln for ln in linhas_seg if not _eh_ruido_pagina(ln)]
            if conteudo_util:
                segmentos.append((tipo_atual, mun_seg, ent_seg, list(linhas_seg)))
            linhas_seg.clear()

        for i, linha in enumerate(linhas):
            norm_linha = normalizar_texto_municipio(linha)
            if padrao_estado.match(norm_linha):
                tipo_cab, mun_cab, texto_cab = indice_municipios.resolver_cabecalho(
                    linhas, i + 1
                )
                if tipo_cab == "municipio" and mun_cab is not None:
                    if municipio_atual is None or mun_cab.codigo_ibge != municipio_atual.codigo_ibge:
                        _fechar_segmento()
                        municipio_atual = mun_cab
                        entidade_pulada_atual = None
                        tipo_atual, mun_seg, ent_seg = ("municipio", mun_cab, None)
                elif tipo_cab == "nao_municipal":
                    _fechar_segmento()
                    municipio_atual = None
                    entidade_pulada_atual = texto_cab
                    tipo_atual, mun_seg, ent_seg = ("nao_municipal", None, texto_cab)
                    resultado.entidades_puladas[texto_cab] = (
                        resultado.entidades_puladas.get(texto_cab, 0) + 1
                    )
                else:
                    if texto_cab:
                        resultado.cabecalhos_ignorados.append((pagina.numero, texto_cab))

            linhas_seg.append(linha)

        _fechar_segmento()

        # Agrupa segmentos do mesmo município dentro da mesma página.
        textos_por_mun: dict[str, list[str]] = {}
        tem_nao_municipal = False
        entidade_nao_mun_pagina: str | None = None

        for tipo_seg, mun_seg, ent_seg, linhas_bloco in segmentos:
            if tipo_seg == "municipio" and mun_seg is not None:
                codigo = mun_seg.codigo_ibge
                resultado.municipios[codigo] = mun_seg
                textos_por_mun.setdefault(codigo, []).append("\n".join(linhas_bloco))
            elif tipo_seg == "nao_municipal":
                tem_nao_municipal = True
                if entidade_nao_mun_pagina is None:
                    entidade_nao_mun_pagina = ent_seg

        if not textos_por_mun:
            motivo = "entidade_nao_municipal" if tem_nao_municipal else "sem_cabecalho"
            resultado.paginas_sem_municipio.append(
                PaginaNaoIdentificada(
                    numero=pagina.numero,
                    motivo=motivo,
                    entidade=entidade_nao_mun_pagina,
                )
            )
            continue

        for codigo, partes in textos_por_mun.items():
            texto_combinado = "\n\n".join(partes).strip()
            if not texto_combinado:
                continue
            if filtrar_tema and not pagina_do_tema(texto_combinado):
                continue
            resultado.paginas_por_municipio.setdefault(codigo, []).append(
                PaginaExtraida(numero=pagina.numero, texto=texto_combinado)
            )

    return resultado


def extrair_token_csrf(html: str) -> str:
    """Extrai o valor de `calendar[_token]` da página inicial do portal SIGPub."""
    padroes = (
        r'name="calendar\[_token\]"[^>]*value="([^"]+)"',
        r'value="([^"]+)"[^>]*name="calendar\[_token\]"',
        r'id="calendar__token"[^>]*value="([^"]+)"',
        r'value="([^"]+)"[^>]*id="calendar__token"',
    )
    for padrao in padroes:
        encontrado = re.search(padrao, html)
        if encontrado:
            return encontrado.group(1)
    raise ErroSigpub("Token CSRF 'calendar[_token]' não encontrado na página do portal.")


def _iterar_datas(data_inicio: date, data_fim: date):
    atual = data_inicio
    while atual <= data_fim:
        yield atual
        atual += timedelta(days=1)


class ClienteSigpub:
    """Cliente educado para portais SIGPub (robots.txt, <= 1 req/s, CSRF e retentativas)."""

    def __init__(
        self,
        portal: PortalSigpub,
        *,
        url_base: str = URL_BASE_SIGPUB,
        intervalo_minimo_segundos: float = INTERVALO_MINIMO_SEGUNDOS,
        timeout_segundos: float = TIMEOUT_SEGUNDOS_PADRAO,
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

        self.portal = portal
        self.url_base = url_base.rstrip("/")
        self.intervalo_minimo = max(intervalo_minimo_segundos, 0.0)
        self.timeout_segundos = timeout_segundos
        self.max_tentativas = max_tentativas
        self.espera_base_segundos = espera_base_segundos
        self.user_agent = user_agent
        self.verificar_robots = verificar_robots
        self._dormir = dormir
        self._relogio = relogio
        self._ultima_requisicao: float | None = None
        self._robots: RobotFileParser | None = None
        self._token_csrf: str | None = None

        self._cliente_proprio = cliente_http is None
        self._cliente = cliente_http or httpx.Client(
            timeout=timeout_segundos,
            follow_redirects=True,
            headers={"User-Agent": user_agent},
        )

    def __enter__(self) -> "ClienteSigpub":
        return self

    def __exit__(self, *_args: object) -> None:
        self.fechar()

    def fechar(self) -> None:
        if self._cliente_proprio:
            self._cliente.close()

    def _respeitar_limite_ritmo(self) -> None:
        agora = self._relogio()
        if self._ultima_requisicao is not None:
            falta = self.intervalo_minimo - (agora - self._ultima_requisicao)
            if falta > 0:
                self._dormir(falta)
        self._ultima_requisicao = self._relogio()

    def _requisitar(
        self,
        metodo: str,
        url: str,
        **kwargs: object,
    ) -> httpx.Response:
        ultimo_erro = "erro desconhecido"
        for tentativa in range(self.max_tentativas):
            self._respeitar_limite_ritmo()
            try:
                resposta = self._cliente.request(
                    metodo,
                    url,
                    timeout=self.timeout_segundos,
                    **kwargs,
                )
            except (httpx.TimeoutException, httpx.TransportError) as erro:
                ultimo_erro = f"{type(erro).__name__}: {erro}"
                if tentativa + 1 < self.max_tentativas:
                    self._dormir(self.espera_base_segundos * (2**tentativa))
                    continue
                raise ErroSigpub(
                    f"Falha em {metodo} {url} após {self.max_tentativas} tentativa(s): {ultimo_erro}"
                ) from erro

            if resposta.status_code in STATUS_RETENTAVEIS:
                ultimo_erro = f"HTTP {resposta.status_code}"
                if tentativa + 1 < self.max_tentativas:
                    self._dormir(self.espera_base_segundos * (2**tentativa))
                    continue
                raise ErroSigpub(
                    f"Falha em {metodo} {url} após {self.max_tentativas} tentativa(s): {ultimo_erro}"
                )

            if resposta.status_code >= 400:
                raise ErroSigpub(f"Erro HTTP {resposta.status_code} em {metodo} {url}")

            return resposta

        raise ErroSigpub(f"Falha em {metodo} {url}: {ultimo_erro}")

    def _carregar_robots(self) -> None:
        if not self.verificar_robots or self._robots is not None:
            return
        url_robots = f"{self.url_base}/robots.txt"
        resposta = self._requisitar("GET", url_robots)
        parser = RobotFileParser()
        parser.set_url(url_robots)
        parser.parse(resposta.text.splitlines())
        self._robots = parser

        crawl_delay = parser.crawl_delay(self.user_agent) or parser.crawl_delay("*")
        if crawl_delay is not None and crawl_delay > self.intervalo_minimo:
            self.intervalo_minimo = float(crawl_delay)

    def _checar_permissao(self, url: str) -> None:
        if not self.verificar_robots:
            return
        self._carregar_robots()
        if self._robots is not None and not self._robots.can_fetch(self.user_agent, url):
            raise ErroSigpub(f"Acesso bloqueado por robots.txt: {url}")

    def _garantir_csrf(self) -> str:
        if self._token_csrf is not None:
            return self._token_csrf
        url_home = f"{self.url_base}/{self.portal.slug}/"
        self._checar_permissao(url_home)
        resposta = self._requisitar("GET", url_home)
        self._token_csrf = extrair_token_csrf(resposta.text)
        return self._token_csrf

    def buscar_edicoes(self, data_inicio: date, data_fim: date) -> list[EdicaoSigpub]:
        """Consulta o calendário (edições ordinárias e extras) para o período."""
        if data_inicio > data_fim:
            raise ValueError("data_inicio não pode ser maior que data_fim.")

        token = self._garantir_csrf()
        url_base_portal = f"{self.url_base}/{self.portal.slug}/"
        edicoes: list[EdicaoSigpub] = []

        for dia in _iterar_datas(data_inicio, data_fim):
            for extra, caminho in (
                (False, "materia/calendario"),
                (True, "materia/calendario/extra"),
            ):
                url = urljoin(url_base_portal, caminho)
                self._checar_permissao(url)
                resposta = self._requisitar(
                    "POST",
                    url,
                    data={
                        "calendar[day]": str(dia.day),
                        "calendar[month]": str(dia.month),
                        "calendar[year]": str(dia.year),
                        "calendar[_token]": token,
                    },
                    headers={"X-Requested-With": "XMLHttpRequest"},
                )
                try:
                    corpo = resposta.json()
                except ValueError as erro:
                    raise ErroSigpub(f"Resposta JSON inválida de {url}.") from erro

                if not isinstance(corpo, dict):
                    raise ErroSigpub(f"Formato inesperado em {url}: esperado objeto JSON.")
                if "error" in corpo:
                    continue

                lista = corpo.get("edicao")
                if not isinstance(lista, list):
                    continue

                url_arquivos_padrao = str(corpo.get("url_arquivos") or "").strip()
                for item in lista:
                    if not isinstance(item, dict):
                        continue
                    link_diario = str(item.get("link_diario") or "").strip()
                    if not link_diario:
                        continue
                    base_arquivo = str(item.get("url_arquivo") or url_arquivos_padrao).strip()
                    if not base_arquivo:
                        continue
                    data_str = str(item.get("data_circulacao") or dia.isoformat()).strip()
                    edicao_bruta = item.get("numero_edicao")
                    numero_edicao = str(edicao_bruta).strip() if edicao_bruta is not None else None
                    edicoes.append(
                        EdicaoSigpub(
                            portal=self.portal.slug,
                            uf=self.portal.uf,
                            data=date.fromisoformat(data_str),
                            numero_edicao=numero_edicao or None,
                            extra=extra,
                            link_diario=link_diario,
                            url_pdf=f"{base_arquivo}{link_diario}.pdf",
                        )
                    )

        return edicoes

    def baixar_pdf(self, url_pdf: str) -> bytes:
        """Baixa o PDF respeitando o mesmo limite de 1 req/s."""
        resposta = self._requisitar("GET", url_pdf)
        conteudo = resposta.content
        if not conteudo:
            raise ErroSigpub(f"PDF vazio recebido de {url_pdf}.")
        return conteudo


def coletar_portal_sigpub(
    portal_slug: str,
    data_inicio: date,
    data_fim: date,
    *,
    simular: bool = False,
    database_url: str | None = None,
    cliente: ClienteSigpub | None = None,
    indice_municipios: IndiceMunicipios | None = None,
    extrair_paginas_fn: Callable[[bytes], list[PaginaExtraida]] = extrair_paginas,
) -> RelatorioColetaSigpub:
    """Coleta edições de um portal SIGPub, separa por município e grava páginas do tema."""
    slug = portal_slug.strip().lower()
    portal = PORTAIS_SIGPUB.get(slug)
    if portal is None:
        validos = ", ".join(sorted(PORTAIS_SIGPUB))
        raise ValueError(f"Portal SIGPub desconhecido: '{portal_slug}'. Válidos: {validos}.")
    if data_inicio > data_fim:
        raise ValueError("data_inicio não pode ser maior que data_fim.")

    config = carregar_configuracoes()
    url_banco = database_url or config.DATABASE_URL
    relatorio = RelatorioColetaSigpub(portal=portal.slug, uf=portal.uf, simulado=simular)

    def _executar(
        cliente_ativo: ClienteSigpub,
        conexao: psycopg.Connection | None,
        indice: IndiceMunicipios,
    ) -> RelatorioColetaSigpub:
        edicoes = cliente_ativo.buscar_edicoes(data_inicio, data_fim)
        relatorio.edicoes_encontradas = len(edicoes)
        if not edicoes:
            return relatorio

        for edicao in edicoes:
            try:
                logger.info(
                    "Processando edição SIGPub %s/%s nº %s (%s, extra=%s)",
                    edicao.portal,
                    edicao.uf,
                    edicao.numero_edicao or "?",
                    edicao.data.isoformat(),
                    edicao.extra,
                )
                conteudo_pdf = cliente_ativo.baixar_pdf(edicao.url_pdf)
                hash_pdf = calcular_hash(conteudo_pdf)
                paginas = extrair_paginas_fn(conteudo_pdf)

                separacao = separar_paginas_por_municipio(
                    paginas,
                    indice,
                    portal.estado_por_extenso,
                    filtrar_tema=True,
                )

                relatorio.paginas_lidas += separacao.total_paginas
                relatorio.paginas_sem_municipio += len(separacao.paginas_sem_municipio)
                relatorio.paginas_entidade_pulada += sum(
                    1
                    for p in separacao.paginas_sem_municipio
                    if p.motivo == "entidade_nao_municipal"
                )
                for nome_entidade, qtd in separacao.entidades_puladas.items():
                    relatorio.entidades_puladas[nome_entidade] = (
                        relatorio.entidades_puladas.get(nome_entidade, 0) + qtd
                    )

                relatorio.municipios_vistos.update(separacao.municipios.keys())
                relatorio.municipios_com_tema.update(separacao.paginas_por_municipio.keys())

                for codigo_ibge, paginas_mun in sorted(
                    separacao.paginas_por_municipio.items()
                ):
                    municipio = separacao.municipios[codigo_ibge]
                    if simular:
                        relatorio.diarios_novos += 1
                        relatorio.paginas_gravadas += len(paginas_mun)
                        continue

                    assert conexao is not None
                    res = gravar_diario(
                        conexao,
                        fonte=NOME_FONTE,
                        territorio_id=municipio.codigo_ibge,
                        municipio=municipio.nome,
                        uf=municipio.uf,
                        data=edicao.data,
                        url=edicao.url_pdf,
                        hash=hash_pdf,
                        paginas=paginas_mun,
                        edicao=edicao.numero_edicao,
                        extra=edicao.extra,
                        filtrar_tema=True,
                    )
                    conexao.commit()
                    if res.novo:
                        relatorio.diarios_novos += 1
                    else:
                        relatorio.diarios_repetidos += 1
                    relatorio.paginas_gravadas += res.paginas_gravadas
                    relatorio.trechos_gravados += res.trechos_gravados

                relatorio.edicoes_processadas += 1
            except Exception as erro:
                relatorio.edicoes_falhas += 1
                mensagem = (
                    f"{edicao.data.isoformat()} ed.{edicao.numero_edicao or '?'} "
                    f"({edicao.url_pdf}): {type(erro).__name__}: {erro}"
                )
                relatorio.erros.append(mensagem)
                logger.warning("Falha na edição SIGPub: %s", mensagem)

        return relatorio

    precisa_banco = (not simular) or (indice_municipios is None)
    if precisa_banco:
        with obter_conexao(url_banco, registrar_vetor=False) as conexao:
            indice = indice_municipios or IndiceMunicipios.carregar_do_banco(
                conexao, portal.uf
            )
            if cliente is not None:
                return _executar(cliente, None if simular else conexao, indice)
            with ClienteSigpub(portal) as cliente_proprio:
                return _executar(cliente_proprio, None if simular else conexao, indice)

    assert indice_municipios is not None
    if cliente is not None:
        return _executar(cliente, None, indice_municipios)
    with ClienteSigpub(portal) as cliente_proprio:
        return _executar(cliente_proprio, None, indice_municipios)


def _criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Coleta edições de portais SIGPub (diariomunicipal.com.br) separando por município."
    )
    parser.add_argument(
        "--portal",
        required=True,
        help=f"Slug do portal SIGPub (ex.: famup). Válidos: {', '.join(sorted(PORTAIS_SIGPUB))}.",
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
        help="Não grava no banco; apenas lista e contabiliza o que seria coletado.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = _criar_parser().parse_args(argv)
    relatorio = coletar_portal_sigpub(
        args.portal,
        args.desde,
        args.ate,
        simular=args.simular,
    )
    print(relatorio.formatar())
    return 0 if relatorio.edicoes_falhas == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
