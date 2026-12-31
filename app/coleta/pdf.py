"""Download de PDF, cálculo de hash SHA-256 e extração de texto por página.

Não usamos `txt_url` do Querido Diário porque ela não marca os números de página,
essenciais para citar a fonte corretamente. Na extração, preferimos `pdftotext
-bbox-layout` (Poppler) porque o `pypdf` corrompe texto (bytes nulos e espaços)
em parte dos PDFs de diários oficiais e não separa colunas corretamente; sem o
binário `pdftotext`, há fallback automático para `pypdf` com um aviso único no log.
"""

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import io
import logging
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET

import httpx
from pypdf import PdfReader
from pypdf.errors import PdfReadError

logger = logging.getLogger(__name__)

TIMEOUT_SEGUNDOS_PADRAO = 60.0
TIMEOUT_PDFTOTEXT_SEGUNDOS_PADRAO = 60.0
MAX_TENTATIVAS_PADRAO = 3
ESPERA_BASE_SEGUNDOS_PADRAO = 2.0
STATUS_RETENTAVEIS = frozenset({429, 500, 502, 503, 504, 520, 521, 522, 523, 524})

_avisou_sem_pdftotext = False


class ErroPDF(RuntimeError):
    """Erro ao baixar ou extrair texto de um PDF."""


@dataclass(frozen=True)
class PaginaExtraida:
    """Texto extraído de uma página específica do PDF (numeração inicia em 1)."""

    numero: int
    texto: str


def calcular_hash(conteudo: bytes) -> str:
    """Retorna o hash SHA-256 hexadecimal do conteúdo do PDF."""
    return hashlib.sha256(conteudo).hexdigest()


def baixar_pdf(
    url: str,
    *,
    cliente_http: httpx.Client | None = None,
    timeout_segundos: float = TIMEOUT_SEGUNDOS_PADRAO,
    max_tentativas: int = MAX_TENTATIVAS_PADRAO,
    espera_base_segundos: float = ESPERA_BASE_SEGUNDOS_PADRAO,
    dormir: Callable[[float], None] = time.sleep,
) -> bytes:
    """Baixa os bytes de um PDF com timeout e retentativas em falhas temporárias."""
    if max_tentativas <= 0:
        raise ValueError("max_tentativas deve ser maior que zero.")

    cliente_proprio = cliente_http is None
    cliente = cliente_http or httpx.Client(
        timeout=timeout_segundos,
        follow_redirects=True,
    )

    try:
        ultimo_erro = "erro desconhecido"
        for tentativa in range(max_tentativas):
            try:
                resposta = cliente.get(url, timeout=timeout_segundos)
            except (httpx.TimeoutException, httpx.TransportError) as erro:
                ultimo_erro = f"{type(erro).__name__}: {erro}"
                if tentativa + 1 < max_tentativas:
                    dormir(espera_base_segundos * (2**tentativa))
                    continue
                raise ErroPDF(
                    f"Falha ao baixar PDF {url} após {max_tentativas} tentativa(s): "
                    f"{ultimo_erro}"
                ) from erro

            if resposta.status_code in STATUS_RETENTAVEIS:
                ultimo_erro = f"HTTP {resposta.status_code}"
                if tentativa + 1 < max_tentativas:
                    dormir(espera_base_segundos * (2**tentativa))
                    continue
                raise ErroPDF(
                    f"Falha ao baixar PDF {url} após {max_tentativas} tentativa(s): "
                    f"{ultimo_erro}"
                )

            if resposta.status_code >= 400:
                raise ErroPDF(f"Erro ao baixar PDF {url}: HTTP {resposta.status_code}")

            conteudo = resposta.content
            if not conteudo:
                raise ErroPDF(f"PDF vazio recebido de {url}.")
            return conteudo

        raise ErroPDF(f"Falha ao baixar PDF {url}: {ultimo_erro}")
    finally:
        if cliente_proprio:
            cliente.close()


def _extrair_paginas_com_bbox_pdftotext(
    caminho_pdf: str,
    *,
    timeout_segundos: float = TIMEOUT_PDFTOTEXT_SEGUNDOS_PADRAO,
) -> list[PaginaExtraida]:
    """Extrai páginas via `pdftotext -bbox-layout` respeitando ordem de 2 colunas."""
    resultado = subprocess.run(
        ["pdftotext", "-bbox-layout", caminho_pdf, "-"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_segundos,
        check=True,
    )
    # Remove namespace padrão e caracteres de controle inválidos em XML.
    xml_limpo = re.sub(r'\sxmlns="[^"]+"', "", resultado.stdout, count=1)
    xml_limpo = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", xml_limpo)
    raiz = ET.fromstring(xml_limpo)

    paginas: list[PaginaExtraida] = []
    for numero, page in enumerate(raiz.findall(".//page"), start=1):
        largura = float(page.attrib["width"])
        altura = float(page.attrib["height"])
        meio = largura / 2.0

        linhas: list[tuple[float, float, float, float, str]] = []
        for line in page.findall(".//line"):
            palavras = [word.text or "" for word in line.findall("word")]
            texto = " ".join(p for p in palavras if p).strip()
            if not texto:
                continue
            linhas.append(
                (
                    float(line.attrib["xMin"]),
                    float(line.attrib["yMin"]),
                    float(line.attrib["xMax"]),
                    float(line.attrib["yMax"]),
                    texto,
                )
            )

        corpo = [ln for ln in linhas if ln[1] > 35 and ln[3] < altura - 35]
        cruzam_meio = [ln for ln in corpo if ln[0] < meio - 20 and ln[2] > meio + 20]

        if len(cruzam_meio) >= 2:
            ordenadas = sorted(linhas, key=lambda ln: (round(ln[1], 1), ln[0]))
        else:
            topo = sorted(
                [ln for ln in linhas if ln[1] <= 35],
                key=lambda ln: (ln[1], ln[0]),
            )
            rodape = sorted(
                [ln for ln in linhas if ln[1] > 35 and ln[3] >= altura - 35],
                key=lambda ln: (ln[1], ln[0]),
            )
            esquerda = sorted(
                [ln for ln in corpo if (ln[0] + ln[2]) / 2.0 < meio],
                key=lambda ln: (round(ln[1], 1), ln[0]),
            )
            direita = sorted(
                [ln for ln in corpo if (ln[0] + ln[2]) / 2.0 >= meio],
                key=lambda ln: (round(ln[1], 1), ln[0]),
            )
            ordenadas = topo + esquerda + direita + rodape

        texto_pagina = "\n".join(ln[4] for ln in ordenadas).replace("\x00", "").strip()
        paginas.append(PaginaExtraida(numero=numero, texto=texto_pagina))

    return paginas


def _extrair_paginas_com_pypdf(conteudo_pdf: bytes) -> list[PaginaExtraida]:
    """Extrai o texto de cada página do PDF usando pypdf (fallback)."""
    try:
        leitor = PdfReader(io.BytesIO(conteudo_pdf))
        if leitor.is_encrypted:
            resultado_decrypt = leitor.decrypt("")
            if resultado_decrypt == 0:
                raise ErroPDF("PDF protegido por senha; não foi possível extrair texto.")

        paginas: list[PaginaExtraida] = []
        for numero, pagina in enumerate(leitor.pages, start=1):
            texto_bruto = pagina.extract_text() or ""
            # O PostgreSQL não aceita byte nulo (0x00) em colunas TEXT.
            texto_limpo = texto_bruto.replace("\x00", "").strip()
            paginas.append(PaginaExtraida(numero=numero, texto=texto_limpo))
        return paginas
    except ErroPDF:
        raise
    except (PdfReadError, ValueError, OSError) as erro:
        raise ErroPDF(f"Falha ao ler PDF com pypdf: {erro}") from erro


def extrair_paginas(
    conteudo_pdf: bytes,
    *,
    timeout_segundos: float = TIMEOUT_PDFTOTEXT_SEGUNDOS_PADRAO,
) -> list[PaginaExtraida]:
    """Extrai o texto de cada página preservando o número real e ordem de colunas.

    Usa `pdftotext -bbox-layout` (Poppler) quando o binário está disponível no PATH.
    Se `pdftotext` não estiver instalado, avisa no log uma única vez e usa `pypdf`.
    """
    global _avisou_sem_pdftotext

    if not conteudo_pdf:
        raise ErroPDF("Conteúdo do PDF está vazio.")
    if timeout_segundos <= 0:
        raise ValueError("timeout_segundos deve ser maior que zero.")

    if shutil.which("pdftotext"):
        try:
            with tempfile.NamedTemporaryFile(suffix=".pdf") as arquivo:
                arquivo.write(conteudo_pdf)
                arquivo.flush()
                return _extrair_paginas_com_bbox_pdftotext(
                    arquivo.name,
                    timeout_segundos=timeout_segundos,
                )
        except subprocess.TimeoutExpired as erro:
            raise ErroPDF(
                f"Tempo esgotado ao extrair texto com pdftotext após {timeout_segundos}s."
            ) from erro
        except (subprocess.SubprocessError, ET.ParseError, OSError, ValueError) as erro:
            logger.warning(
                "Falha no pdftotext -bbox-layout (%s); usando pypdf como fallback.",
                erro,
            )
    elif not _avisou_sem_pdftotext:
        _avisou_sem_pdftotext = True
        logger.warning(
            "pdftotext (poppler) não encontrado; usando pypdf como fallback para extração de PDF."
        )

    return _extrair_paginas_com_pypdf(conteudo_pdf)
