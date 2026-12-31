"""Testes sem rede da coleta: cliente HTTP, PDF, idempotência, sem_texto e falha isolada."""

from datetime import date
import hashlib
import io

import httpx
from pypdf import PdfWriter
import pytest

from app.coleta.coletar import coletar_periodo
from app.coleta.fonte import ClienteQueridoDiario, DiarioEncontrado, ErroFonte
from app.coleta.pdf import ErroPDF, PaginaExtraida, baixar_pdf, calcular_hash, extrair_paginas
from app.db import obter_conexao
from app.migrar import aplicar_migracoes


class FonteFalsa:
    """Fonte em memória para testar a coleta sem acessar a rede."""

    def __init__(self, diarios: list[DiarioEncontrado]) -> None:
        self.diarios = diarios
        self.chamadas: list[tuple[str, date, date, str | None]] = []

    def buscar_diarios(
        self,
        territorio_id: str,
        data_inicio: date,
        data_fim: date,
        *,
        busca: str | None = None,
    ) -> list[DiarioEncontrado]:
        self.chamadas.append((territorio_id, data_inicio, data_fim, busca))
        return list(self.diarios)


def _criar_pdf_em_branco(num_paginas: int = 1) -> bytes:
    writer = PdfWriter()
    for _ in range(num_paginas):
        writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _criar_pdf_com_texto(paginas_texto: list[str]) -> bytes:
    """Monta um PDF mínimo válido com fonte Helvetica e texto selecionável por página."""
    objetos: list[bytes] = []

    def adicionar_objeto(corpo: bytes) -> int:
        objetos.append(corpo)
        return len(objetos)

    id_catalogo = adicionar_objeto(b"<< /Type /Catalog /Pages 2 0 R >>")
    assert id_catalogo == 1
    id_arvore = adicionar_objeto(b"")  # preenchido depois
    assert id_arvore == 2
    id_fonte = adicionar_objeto(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    )

    ids_paginas: list[int] = []
    for texto in paginas_texto:
        escapado = texto.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = f"BT /F1 12 Tf 72 720 Td ({escapado}) Tj ET".encode("latin-1")
        id_conteudo = adicionar_objeto(
            f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
            + stream
            + b"\nendstream"
        )
        id_pagina = adicionar_objeto(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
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


def _diario(numero: int, dia: str = "2026-10-15") -> DiarioEncontrado:
    return DiarioEncontrado(
        territorio_id="2704302",
        municipio="Maceió",
        data=date.fromisoformat(dia),
        edicao=str(numero),
        extra=False,
        url=f"https://exemplo.org/diario-{numero}.pdf",
    )


# --- Testes de fonte.py ---


def test_fonte_pagina_todos_resultados_e_respeita_ritmo() -> None:
    chamadas_url: list[httpx.URL] = []
    esperas: list[float] = []
    agora = 0.0

    def relogio() -> float:
        return agora

    def dormir(segundos: float) -> None:
        nonlocal agora
        esperas.append(segundos)
        agora += segundos

    def handler(request: httpx.Request) -> httpx.Response:
        chamadas_url.append(request.url)
        offset = int(request.url.params["offset"])
        if offset == 0:
            payload = {
                "total_gazettes": 3,
                "gazettes": [
                    {
                        "territory_id": "2704302",
                        "territory_name": "Maceió",
                        "date": "2026-10-01",
                        "edition": "100",
                        "is_extra_edition": False,
                        "url": "https://exemplo.org/d1.pdf",
                    },
                    {
                        "territory_id": "2704302",
                        "territory_name": "Maceió",
                        "date": "2026-10-02",
                        "edition": "101",
                        "is_extra_edition": True,
                        "url": "https://exemplo.org/d2.pdf",
                    },
                ],
            }
        else:
            payload = {
                "total_gazettes": 3,
                "gazettes": [
                    {
                        "territory_id": "2704302",
                        "territory_name": "Maceió",
                        "date": "2026-10-03",
                        "edition": None,
                        "url": "https://exemplo.org/d3.pdf",
                    }
                ],
            }
        return httpx.Response(200, json=payload)

    http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        cliente = ClienteQueridoDiario(
            max_requisicoes_por_minuto=30,
            cliente_http=http,
            dormir=dormir,
            relogio=relogio,
        )
        diarios = cliente.buscar_diarios(
            "2704302",
            date(2026, 10, 1),
            date(2026, 10, 31),
            busca="concurso público",
            tamanho_pagina=2,
        )
    finally:
        http.close()

    assert len(diarios) == 3
    assert [d.edicao for d in diarios] == ["100", "101", None]
    assert [d.extra for d in diarios] == [False, True, False]
    assert len(chamadas_url) == 2
    assert chamadas_url[0].params["querystring"] == "concurso público"
    assert chamadas_url[0].params["offset"] == "0"
    assert chamadas_url[1].params["offset"] == "2"
    # 30 req/min => pelo menos 2.0 s entre a 1ª e a 2ª requisição.
    assert esperas == [pytest.approx(2.0)]


def test_fonte_retenta_timeout_e_erro_503_com_espera_crescente() -> None:
    tentativas = 0
    esperas: list[float] = []
    agora = 100.0

    def dormir(segundos: float) -> None:
        nonlocal agora
        esperas.append(segundos)
        agora += segundos

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal tentativas
        tentativas += 1
        if tentativas == 1:
            raise httpx.ReadTimeout("timeout simulado", request=request)
        if tentativas == 2:
            return httpx.Response(503, text="indisponível")
        return httpx.Response(
            200,
            json={
                "total_gazettes": 1,
                "gazettes": [
                    {
                        "territory_id": "2704302",
                        "territory_name": "Maceió",
                        "date": "2026-10-10",
                        "url": "https://exemplo.org/ok.pdf",
                    }
                ],
            },
        )

    http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        cliente = ClienteQueridoDiario(
            max_tentativas=3,
            espera_base_segundos=2.0,
            cliente_http=http,
            dormir=dormir,
            relogio=lambda: agora,
        )
        diarios = cliente.buscar_diarios("2704302", date(2026, 10, 1), date(2026, 10, 31))
    finally:
        http.close()

    assert len(diarios) == 1
    assert tentativas == 3
    # Espera crescente: 2 s após a 1ª falha, 4 s após a 2ª falha.
    assert esperas == [2.0, 4.0]


def test_fonte_erro_400_nao_retenta() -> None:
    tentativas = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal tentativas
        tentativas += 1
        return httpx.Response(400, json={"detail": "bad request"})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        cliente = ClienteQueridoDiario(
            max_tentativas=3,
            cliente_http=http,
            dormir=lambda _s: None,
            relogio=lambda: 0.0,
        )
        with pytest.raises(ErroFonte):
            cliente.buscar_diarios("2704302", date(2026, 10, 1), date(2026, 10, 31))
    finally:
        http.close()

    assert tentativas == 1


def test_fonte_respeita_retry_after_em_429() -> None:
    tentativas = 0
    esperas: list[float] = []
    agora = 100.0

    def dormir(segundos: float) -> None:
        nonlocal agora
        esperas.append(segundos)
        agora += segundos

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal tentativas
        tentativas += 1
        if tentativas == 1:
            return httpx.Response(429, headers={"Retry-After": "10"})
        return httpx.Response(200, json={"total_gazettes": 0, "gazettes": []})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        cliente = ClienteQueridoDiario(
            max_tentativas=3,
            espera_base_segundos=2.0,
            cliente_http=http,
            dormir=dormir,
            relogio=lambda: agora,
        )
        assert cliente.buscar_diarios("2704302", date(2026, 10, 1), date(2026, 10, 31)) == []
    finally:
        http.close()

    assert esperas == [10.0]


# --- Testes de pdf.py ---


def test_calcular_hash_sha256() -> None:
    conteudo = b"diario oficial teste"
    assert calcular_hash(conteudo) == hashlib.sha256(conteudo).hexdigest()


def test_baixar_pdf_retenta_e_rejeita_vazio() -> None:
    tentativas = 0
    esperas: list[float] = []

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal tentativas
        tentativas += 1
        if tentativas == 1:
            return httpx.Response(502)
        return httpx.Response(200, content=b"%PDF-1.4 exemplo")

    http = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        conteudo = baixar_pdf(
            "https://exemplo.org/d.pdf",
            cliente_http=http,
            espera_base_segundos=1.0,
            dormir=esperas.append,
        )
    finally:
        http.close()

    assert conteudo == b"%PDF-1.4 exemplo"
    assert esperas == [1.0]

    http_vazio = httpx.Client(
        transport=httpx.MockTransport(lambda _req: httpx.Response(200, content=b""))
    )
    try:
        with pytest.raises(ErroPDF):
            baixar_pdf("https://exemplo.org/vazio.pdf", cliente_http=http_vazio)
    finally:
        http_vazio.close()


def test_extrair_paginas_preserva_numero_e_detecta_pdf_sem_texto() -> None:
    pdf_texto = _criar_pdf_com_texto(["Primeira pagina", "Segunda pagina"])
    paginas = extrair_paginas(pdf_texto)
    assert len(paginas) == 2
    assert paginas[0].numero == 1
    assert "Primeira pagina" in paginas[0].texto
    assert paginas[1].numero == 2
    assert "Segunda pagina" in paginas[1].texto

    pdf_branco = _criar_pdf_em_branco(num_paginas=2)
    paginas_brancas = extrair_paginas(pdf_branco)
    assert paginas_brancas == [
        PaginaExtraida(numero=1, texto=""),
        PaginaExtraida(numero=2, texto=""),
    ]

    with pytest.raises(ErroPDF):
        extrair_paginas(b"nao sou um pdf")


# --- Testes de coletar.py com banco de teste separado ---


def test_coleta_repetida_nao_duplica_e_grava_trechos_sem_embedding(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    d1 = _diario(1, "2026-10-05")
    d2 = _diario(2, "2026-10-06")
    fonte = FonteFalsa([d1, d2])
    pdfs = {
        d1.url: b"pdf-1",
        d2.url: b"pdf-2",
    }
    paginas_por_pdf = {
        b"pdf-1": [
            PaginaExtraida(numero=1, texto=""),  # capa sem texto
            PaginaExtraida(numero=2, texto="Edital de concurso público.\n\n" + ("Texto " * 400)),
        ],
        b"pdf-2": [
            PaginaExtraida(numero=1, texto="Resultado preliminar do processo seletivo."),
        ],
    }

    rel1 = coletar_periodo(
        date(2026, 10, 1),
        date(2026, 10, 31),
        busca="concurso público",
        database_url=url_banco_teste,
        fonte=fonte,
        baixar_pdf_fn=pdfs.__getitem__,
        extrair_paginas_fn=paginas_por_pdf.__getitem__,
    )
    rel2 = coletar_periodo(
        date(2026, 10, 1),
        date(2026, 10, 31),
        busca="concurso público",
        database_url=url_banco_teste,
        fonte=fonte,
        baixar_pdf_fn=pdfs.__getitem__,
        extrair_paginas_fn=paginas_por_pdf.__getitem__,
    )

    assert rel1.encontrados == 2
    assert rel1.novos == 2
    assert rel1.repetidos == 0
    assert rel1.sem_texto == 0
    assert rel1.falhas == 0
    assert rel1.paginas_gravadas == 2
    assert rel1.trechos_gravados >= 3

    assert rel2.encontrados == 2
    assert rel2.novos == 0
    assert rel2.repetidos == 2
    assert rel2.sem_texto == 0
    assert rel2.falhas == 0
    assert rel2.paginas_gravadas == 0
    assert rel2.trechos_gravados == 0

    with obter_conexao(url_banco_teste) as conexao:
        total_diarios = conexao.execute("SELECT COUNT(*) FROM diarios").fetchone()[0]
        total_paginas = conexao.execute("SELECT COUNT(*) FROM paginas").fetchone()[0]
        total_trechos = conexao.execute("SELECT COUNT(*) FROM trechos").fetchone()[0]
        com_embedding = conexao.execute(
            "SELECT COUNT(*) FROM trechos WHERE embedding_256 IS NOT NULL"
        ).fetchone()[0]
        numeros_d1 = [
            linha[0]
            for linha in conexao.execute(
                """
                SELECT p.numero
                FROM paginas p
                JOIN diarios d ON d.id = p.diario_id
                WHERE d.url = %s
                ORDER BY p.numero
                """,
                (d1.url,),
            ).fetchall()
        ]

    assert total_diarios == 2
    assert total_paginas == 2
    assert total_trechos == rel1.trechos_gravados
    assert com_embedding == 0
    # A capa em branco foi ignorada, preservando o número real da página 2.
    assert numeros_d1 == [2]


def test_coleta_registra_sem_texto_e_nao_duplica_na_segunda_vez(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    d_escaneado = _diario(1, "2026-10-12")
    fonte = FonteFalsa([d_escaneado])

    rel1 = coletar_periodo(
        date(2026, 10, 1),
        date(2026, 10, 31),
        database_url=url_banco_teste,
        fonte=fonte,
        baixar_pdf_fn=lambda _url: b"pdf-imagem",
        extrair_paginas_fn=lambda _conteudo: [
            PaginaExtraida(numero=1, texto=""),
            PaginaExtraida(numero=2, texto="   "),
        ],
    )
    rel2 = coletar_periodo(
        date(2026, 10, 1),
        date(2026, 10, 31),
        database_url=url_banco_teste,
        fonte=fonte,
        baixar_pdf_fn=lambda _url: b"pdf-imagem",
        extrair_paginas_fn=lambda _conteudo: [PaginaExtraida(numero=1, texto="")],
    )

    assert rel1.novos == 0
    assert rel1.sem_texto == 1
    assert rel1.falhas == 0
    assert rel2.sem_texto == 0
    assert rel2.repetidos == 1

    with obter_conexao(url_banco_teste) as conexao:
        situacoes = conexao.execute("SELECT situacao FROM diarios").fetchall()
        total_paginas = conexao.execute("SELECT COUNT(*) FROM paginas").fetchone()[0]
        total_trechos = conexao.execute("SELECT COUNT(*) FROM trechos").fetchone()[0]

    assert situacoes == [("sem_texto",)]
    assert total_paginas == 0
    assert total_trechos == 0


def test_falha_em_um_diario_nao_para_os_demais_e_desfaz_transacao(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    d1 = _diario(1, "2026-10-01")
    d2 = _diario(2, "2026-10-02")
    d3 = _diario(3, "2026-10-03")
    fonte = FonteFalsa([d1, d2, d3])

    def baixar(url: str) -> bytes:
        if url == d2.url:
            raise ErroPDF("503 simulado")
        return url.encode("utf-8")

    rel = coletar_periodo(
        date(2026, 10, 1),
        date(2026, 10, 31),
        database_url=url_banco_teste,
        fonte=fonte,
        baixar_pdf_fn=baixar,
        extrair_paginas_fn=lambda conteudo: [
            PaginaExtraida(numero=1, texto=f"Conteúdo de {conteudo.decode('utf-8')}")
        ],
    )

    assert rel.encontrados == 3
    assert rel.novos == 2
    assert rel.falhas == 1
    assert len(rel.erros) == 1
    assert d2.url in rel.erros[0]

    with obter_conexao(url_banco_teste) as conexao:
        urls_salvas = [
            linha[0]
            for linha in conexao.execute("SELECT url FROM diarios ORDER BY data").fetchall()
        ]
    assert urls_salvas == [d1.url, d3.url]


def test_falha_no_meio_do_salvamento_desfaz_apenas_o_diario_com_erro(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    d1 = _diario(1, "2026-10-01")
    d2 = _diario(2, "2026-10-02")
    fonte = FonteFalsa([d1, d2])

    def extrair(conteudo: bytes) -> list[PaginaExtraida]:
        if conteudo == b"ruim":
            # Número de página inválido (0) viola CHECK (numero > 0) dentro da transação.
            return [PaginaExtraida(numero=0, texto="Texto que deve sofrer rollback")]
        return [PaginaExtraida(numero=1, texto="Diário válido.")]

    rel = coletar_periodo(
        date(2026, 10, 1),
        date(2026, 10, 31),
        database_url=url_banco_teste,
        fonte=fonte,
        baixar_pdf_fn=lambda url: b"ruim" if url == d2.url else b"bom",
        extrair_paginas_fn=extrair,
    )

    assert rel.novos == 1
    assert rel.falhas == 1

    with obter_conexao(url_banco_teste) as conexao:
        urls = [linha[0] for linha in conexao.execute("SELECT url FROM diarios").fetchall()]
        paginas = conexao.execute("SELECT COUNT(*) FROM paginas").fetchone()[0]
    assert urls == [d1.url]
    assert paginas == 1


def test_mesmo_hash_na_mesma_execucao_conta_como_repetido(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    d1 = _diario(1, "2026-10-10")
    d2 = _diario(2, "2026-10-10")
    fonte = FonteFalsa([d1, d2])

    rel = coletar_periodo(
        date(2026, 10, 1),
        date(2026, 10, 31),
        database_url=url_banco_teste,
        fonte=fonte,
        baixar_pdf_fn=lambda _url: b"mesmo-conteudo-pdf",
        extrair_paginas_fn=lambda _conteudo: [PaginaExtraida(numero=1, texto="Mesmo diário.")],
    )

    assert rel.encontrados == 2
    assert rel.novos == 1
    assert rel.repetidos == 1
    assert rel.falhas == 0


def test_coleta_com_filtrar_tema_salva_apenas_paginas_relevantes(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    d1 = _diario(1, "2026-10-10")
    d2 = _diario(2, "2026-10-11")
    fonte = FonteFalsa([d1, d2])
    pdfs = {d1.url: b"pdf-misto", d2.url: b"pdf-sem-tema"}
    paginas = {
        b"pdf-misto": [
            PaginaExtraida(numero=1, texto="Extrato de contrato."),
            PaginaExtraida(numero=3, texto="Edital de abertura de concurso público."),
        ],
        b"pdf-sem-tema": [
            PaginaExtraida(numero=1, texto="Aviso de licitação e compras."),
        ],
    }

    rel = coletar_periodo(
        date(2026, 10, 1),
        date(2026, 10, 31),
        database_url=url_banco_teste,
        fonte=fonte,
        filtrar_tema=True,
        baixar_pdf_fn=pdfs.__getitem__,
        extrair_paginas_fn=paginas.__getitem__,
    )

    assert rel.novos == 1
    assert rel.sem_tema == 1
    assert rel.sem_texto == 0
    assert rel.paginas_gravadas == 1
    assert rel.trechos_gravados == 1

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        numeros = [
            linha[0]
            for linha in conexao.execute("SELECT numero FROM paginas ORDER BY numero").fetchall()
        ]
        uf_fonte = conexao.execute(
            "SELECT uf, fonte, situacao FROM diarios ORDER BY data"
        ).fetchall()
    assert numeros == [3]
    assert uf_fonte == [
        ("AL", "querido_diario", "processado"),
        ("AL", "querido_diario", "sem_tema"),
    ]
