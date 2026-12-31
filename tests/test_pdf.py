"""Testes da extração de PDF com pdftotext (poppler) e fallback para pypdf."""

from __future__ import annotations

import io
import logging
import shutil
import subprocess

from pypdf import PdfWriter
import pytest

import app.coleta.pdf as pdf_mod
from app.coleta.pdf import ErroPDF, PaginaExtraida, extrair_paginas


def _montar_pdf(
    paginas_comandos: list[bytes],
    *,
    largura: int = 612,
    altura: int = 792,
) -> bytes:
    """Monta um PDF mínimo válido com fonte Helvetica e comandos de texto por página."""
    objetos: list[bytes] = []

    def adicionar_objeto(corpo: bytes) -> int:
        objetos.append(corpo)
        return len(objetos)

    id_catalogo = adicionar_objeto(b"<< /Type /Catalog /Pages 2 0 R >>")
    assert id_catalogo == 1
    id_arvore = adicionar_objeto(b"")
    assert id_arvore == 2
    id_fonte = adicionar_objeto(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    )

    ids_paginas: list[int] = []
    for stream in paginas_comandos:
        id_conteudo = adicionar_objeto(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream"
        )
        id_pagina = adicionar_objeto(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {largura} {altura}] "
            f"/Resources << /Font << /F1 {id_fonte} 0 R >> >> "
            f"/Contents {id_conteudo} 0 R >>".encode("ascii")
        )
        ids_paginas.append(id_pagina)

    kids = " ".join(f"{pid} 0 R" for pid in ids_paginas)
    objetos[id_arvore - 1] = (
        f"<< /Type /Pages /Kids [{kids}] /Count {len(ids_paginas)} >>".encode("ascii")
    )

    saida = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for indice, corpo in enumerate(objetos, start=1):
        offsets.append(len(saida))
        saida.extend(f"{indice} 0 obj\n".encode("ascii"))
        saida.extend(corpo)
        saida.extend(b"\nendobj\n")

    xref_pos = len(saida)
    saida.extend(f"xref\n0 {len(objetos) + 1}\n".encode("ascii"))
    saida.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        saida.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    saida.extend(
        f"trailer\n<< /Size {len(objetos) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    return bytes(saida)


def _escapar_pdf(texto: str) -> str:
    return texto.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _criar_pdf_simples(paginas_texto: list[str]) -> bytes:
    comandos = [
        f"BT /F1 12 Tf 72 720 Td ({_escapar_pdf(texto)}) Tj ET".encode("latin-1")
        for texto in paginas_texto
    ]
    return _montar_pdf(comandos)


def _criar_pdf_duas_colunas() -> bytes:
    """Cria uma página A4 com cabeçalho, 2 colunas independentes e rodapé."""
    stream = "\n".join(
        [
            "BT /F1 11 Tf 40 770 Td (CABECALHO DA EDICAO) Tj ET",
            "BT /F1 11 Tf 40 690 Td (ESQUERDA LINHA 1) Tj ET",
            "BT /F1 11 Tf 40 660 Td (ESQUERDA LINHA 2) Tj ET",
            "BT /F1 11 Tf 330 690 Td (DIREITA LINHA 1) Tj ET",
            "BT /F1 11 Tf 330 660 Td (DIREITA LINHA 2) Tj ET",
            "BT /F1 11 Tf 40 20 Td (RODAPE DA EDICAO) Tj ET",
        ]
    ).encode("latin-1")
    return _montar_pdf([stream], largura=612, altura=792)


def _criar_pdf_em_branco(num_paginas: int = 2) -> bytes:
    writer = PdfWriter()
    for _ in range(num_paginas):
        writer.add_blank_page(width=612, height=792)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def test_extrair_paginas_rejeita_vazio_e_timeout_invalido() -> None:
    with pytest.raises(ErroPDF, match="vazio"):
        extrair_paginas(b"")
    with pytest.raises(ValueError, match="timeout_segundos"):
        extrair_paginas(b"%PDF-1.4", timeout_segundos=0)


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext não instalado")
def test_extrair_paginas_com_pdftotext_simples_e_branco() -> None:
    pdf = _criar_pdf_simples(["Primeira pagina", "Segunda pagina"])
    paginas = extrair_paginas(pdf)
    assert paginas == [
        PaginaExtraida(numero=1, texto="Primeira pagina"),
        PaginaExtraida(numero=2, texto="Segunda pagina"),
    ]

    paginas_brancas = extrair_paginas(_criar_pdf_em_branco(2))
    assert paginas_brancas == [
        PaginaExtraida(numero=1, texto=""),
        PaginaExtraida(numero=2, texto=""),
    ]


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext não instalado")
def test_extrair_paginas_com_pdftotext_respeita_ordem_de_colunas() -> None:
    pdf = _criar_pdf_duas_colunas()
    paginas = extrair_paginas(pdf)
    assert len(paginas) == 1
    linhas = paginas[0].texto.splitlines()
    assert linhas == [
        "CABECALHO DA EDICAO",
        "ESQUERDA LINHA 1",
        "ESQUERDA LINHA 2",
        "DIREITA LINHA 1",
        "DIREITA LINHA 2",
        "RODAPE DA EDICAO",
    ]


@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="pdftotext não instalado")
def test_extrair_paginas_corrompido_levanta_erro_pdf() -> None:
    with pytest.raises(ErroPDF):
        extrair_paginas(b"nao sou um pdf")


def test_extrair_paginas_sem_pdftotext_cai_no_pypdf_e_avisa_uma_vez(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(pdf_mod.shutil, "which", lambda _cmd: None)
    monkeypatch.setattr(pdf_mod, "_avisou_sem_pdftotext", False)

    pdf = _criar_pdf_simples(["Texto fallback 1", "Texto fallback 2"])
    with caplog.at_level(logging.WARNING, logger="app.coleta.pdf"):
        paginas_1 = extrair_paginas(pdf)
        paginas_2 = extrair_paginas(pdf)

    assert len(paginas_1) == 2
    assert paginas_1[0].numero == 1
    assert "Texto fallback 1" in paginas_1[0].texto
    assert paginas_1[1].numero == 2
    assert "Texto fallback 2" in paginas_1[1].texto
    assert paginas_2 == paginas_1

    avisos = [r for r in caplog.records if "pdftotext" in r.getMessage()]
    assert len(avisos) == 1


def test_extrair_paginas_timeout_no_pdftotext_levanta_erro_pdf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pdf_mod.shutil, "which", lambda _cmd: "/usr/bin/pdftotext")

    def run_lento(*_args: object, **_kwargs: object) -> None:
        raise subprocess.TimeoutExpired(cmd=["pdftotext"], timeout=0.01)

    monkeypatch.setattr(pdf_mod.subprocess, "run", run_lento)

    with pytest.raises(ErroPDF, match="Tempo esgotado"):
        extrair_paginas(_criar_pdf_simples(["Teste"]), timeout_segundos=0.01)


def test_extrair_paginas_falha_no_pdftotext_faz_fallback_para_pypdf(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(pdf_mod.shutil, "which", lambda _cmd: "/usr/bin/pdftotext")

    def run_falho(*_args: object, **_kwargs: object) -> None:
        raise subprocess.CalledProcessError(returncode=1, cmd=["pdftotext"])

    monkeypatch.setattr(pdf_mod.subprocess, "run", run_falho)

    pdf = _criar_pdf_simples(["Recuperado pelo pypdf"])
    with caplog.at_level(logging.WARNING, logger="app.coleta.pdf"):
        paginas = extrair_paginas(pdf)

    assert len(paginas) == 1
    assert "Recuperado pelo pypdf" in paginas[0].texto
    assert any("fallback" in r.getMessage() for r in caplog.records)


def test_extrair_paginas_pagina_baixa_nao_duplica_linha(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    xml_pagina_baixa = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<doc><page width="200" height="50">'
        '<line xMin="10" yMin="10" xMax="80" yMax="45"><word xMin="10" yMin="10" xMax="80" yMax="45">UNICA</word></line>'
        "</page></doc>"
    )
    monkeypatch.setattr(pdf_mod.shutil, "which", lambda _cmd: "/usr/bin/pdftotext")
    monkeypatch.setattr(
        pdf_mod.subprocess,
        "run",
        lambda *_args, **_kwargs: subprocess.CompletedProcess(
            args=["pdftotext"], returncode=0, stdout=xml_pagina_baixa, stderr=""
        ),
    )

    paginas = extrair_paginas(b"%PDF-1.4-ficticio")
    assert paginas == [PaginaExtraida(numero=1, texto="UNICA")]
