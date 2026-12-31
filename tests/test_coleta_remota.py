"""Testes sem rede da coleta diária remota (`app.coleta.remota`)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import psycopg
import pytest
from psycopg import sql

from app.coleta import remota
from app.coleta.diaria import hoje_fortaleza
from app.coleta.municipios import registrar_municipio
from app.coleta.pedidos import registrar_pedido_municipio
from app.coleta.remota import (
    CIDADES_PB_POR_DIA,
    CIDADES_REVEZAMENTO_POR_DIA,
    DIAS_RETROATIVO_FAMUP,
    INICIO_REVEZAMENTO,
    JANELA_DIAS,
    LIMITE_BYTES_PADRAO,
    MINIMO_DIAS,
    ORIGEM,
    REVEZAMENTO,
    REVEZAMENTO_PB,
    ResultadoRemoto,
    _fatia,
    calcular_inicio,
    cidades_do_dia,
    coletar_fonte,
    copiar_novos,
    ler_producao,
    main,
    periodo_retroativo_famup,
    registrar_execucao,
)
from app.db import obter_conexao
from app.migrar import aplicar_migracoes


@pytest.fixture
def dois_bancos(url_banco_teste: str) -> Iterator[tuple[str, str]]:
    """Prepara `(url_local, url_producao)` com migrações aplicadas e apaga o segundo no fim."""
    partes = urlparse(url_banco_teste)
    banco_local = partes.path.lstrip("/")
    banco_prod = f"{banco_local}_producao"
    url_producao = urlunparse(partes._replace(path=f"/{banco_prod}"))
    url_admin = urlunparse(partes._replace(path="/postgres"))

    with psycopg.connect(url_admin, autocommit=True, connect_timeout=5) as conexao:
        conexao.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                sql.Identifier(banco_prod)
            )
        )
        conexao.execute(
            sql.SQL("CREATE DATABASE {}").format(sql.Identifier(banco_prod))
        )

    try:
        aplicar_migracoes(url_banco_teste)
        aplicar_migracoes(url_producao)
        yield url_banco_teste, url_producao
    finally:
        with psycopg.connect(url_admin, autocommit=True, connect_timeout=5) as conexao:
            conexao.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(
                    sql.Identifier(banco_prod)
                )
            )


def _vetor_256(indice_destaque: int, valor: float = 0.5) -> list[float]:
    vetor = [0.0] * 256
    vetor[indice_destaque] = valor
    vetor[(indice_destaque + 1) % 256] = -0.25
    return vetor


def _halfvec_literal(vetor: list[float]) -> str:
    return "[" + ",".join(str(v) for v in vetor) + "]"


# ---------------------------------------------------------------------------
# 1. calcular_inicio


def test_calcular_inicio_regras_de_janela() -> None:
    hoje = date(2026, 12, 31)

    # Sem histórico -> hoje - 2 (mínimo de 3 dias).
    assert calcular_inicio(None, hoje) == hoje - timedelta(days=2)

    # Última boa muito recente continua garantindo no mínimo hoje - 2.
    assert calcular_inicio(hoje, hoje) == hoje - timedelta(days=2)
    assert calcular_inicio(hoje - timedelta(days=1), hoje) == hoje - timedelta(days=2)

    # Última boa antiga (ex.: 10 dias) -> essa data.
    dez_dias_atras = hoje - timedelta(days=10)
    assert calcular_inicio(dez_dias_atras, hoje) == dez_dias_atras

    # Nunca antes do começo da janela.
    limite_janela = hoje - timedelta(days=JANELA_DIAS - 1)
    assert calcular_inicio(limite_janela, hoje) == limite_janela
    assert calcular_inicio(hoje - timedelta(days=JANELA_DIAS), hoje) == limite_janela
    assert calcular_inicio(hoje - timedelta(days=120), hoje) == limite_janela


# ---------------------------------------------------------------------------
# 2. _fatia / cidades_do_dia


def test_fatia_e_cidades_do_dia(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)

    fatia_pb_d0 = _fatia(REVEZAMENTO_PB, 0, CIDADES_PB_POR_DIA)
    fatia_br_d0 = _fatia(REVEZAMENTO, 0, CIDADES_REVEZAMENTO_POR_DIA)
    assert fatia_pb_d0[:2] == ["Mamanguape/PB", "São Vicente do Seridó/PB"]
    assert fatia_br_d0[0] == "Guarulhos/SP"

    fatia_pb_d1 = _fatia(REVEZAMENTO_PB, 1, CIDADES_PB_POR_DIA)
    fatia_br_d1 = _fatia(REVEZAMENTO, 1, CIDADES_REVEZAMENTO_POR_DIA)
    assert fatia_pb_d1 != fatia_pb_d0
    assert fatia_br_d1 != fatia_br_d0

    # Verifica também a volta completa (wrap-around) ao fim da tupla.
    assert _fatia(("A", "B", "C"), 2, 2) == ["B", "C"]
    assert _fatia(("A", "B", "C"), 1, 2) == ["C", "A"]

    cidades_d0 = [
        ("2508901", "Mamanguape", "PB"),
        ("2515401", "São Vicente do Seridó", "PB"),
        ("2504009", "Campina Grande", "PB"),
        ("2513703", "Santa Rita", "PB"),
        ("3518800", "Guarulhos", "SP"),
        ("2910800", "Feira de Santana", "BA"),
        ("3170206", "Uberlândia", "MG"),
        ("4113700", "Londrina", "PR"),
    ]
    cidades_d1 = [
        ("2510808", "Patos", "PB"),
        ("2501807", "Bayeux", "PB"),
        ("2516201", "Sousa", "PB"),
        ("2503209", "Cabedelo", "PB"),
        ("4305108", "Caxias do Sul", "RS"),
        ("4209102", "Joinville", "SC"),
        ("3304904", "São Gonçalo", "RJ"),
        ("2607901", "Jaboatão dos Guararapes", "PE"),
    ]

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conn:
        for codigo, nome, uf in cidades_d0 + cidades_d1:
            registrar_municipio(conn, codigo, nome, uf, "querido_diario")
        conn.commit()

    dia_inicio = date(2026, 12, 31)
    dia_seguinte = date(2027, 1, 1)

    codigos_d0 = cidades_do_dia(url_banco_teste, dia_inicio)
    assert len(codigos_d0) == 8
    assert codigos_d0 == [c[0] for c in cidades_d0]
    assert codigos_d0[0] == "2508901"  # Mamanguape/PB
    assert codigos_d0[1] == "2515401"  # São Vicente do Seridó/PB
    assert codigos_d0[4] == "3518800"  # Guarulhos/SP

    codigos_d1 = cidades_do_dia(url_banco_teste, dia_seguinte)
    assert len(codigos_d1) == 8
    assert codigos_d1 == [c[0] for c in cidades_d1]
    assert codigos_d1 != codigos_d0


# ---------------------------------------------------------------------------
# 3. periodo_retroativo_famup


def test_periodo_retroativo_famup_blocos_janela_e_reinicio() -> None:
    blocos = (JANELA_DIAS - MINIMO_DIAS) // DIAS_RETROATIVO_FAMUP
    assert blocos == 12

    afastamentos_fim: list[int] = []
    for deslocamento in range(blocos * 2 + 2):
        hoje = INICIO_REVEZAMENTO + timedelta(days=deslocamento)
        inicio, fim = periodo_retroativo_famup(hoje)

        # Sempre blocos de 7 dias inclusivos.
        assert (fim - inicio).days + 1 == 7
        # Sempre terminando no máximo em hoje - 3.
        assert fim <= hoje - timedelta(days=3)
        # Nunca antes do começo da janela.
        assert inicio >= hoje - timedelta(days=JANELA_DIAS - 1)

        afastamentos_fim.append((hoje - fim).days)

    # Nos primeiros `blocos` dias, avança de 7 em 7 dias para trás (3, 10, 17, ...).
    assert afastamentos_fim[:blocos] == [3 + 7 * k for k in range(blocos)]
    # Após cobrir a janela inteira, recomeça em hoje - 3.
    assert afastamentos_fim[blocos : 2 * blocos] == afastamentos_fim[:blocos]


# ---------------------------------------------------------------------------
# 4. ler_producao + copiar_novos com dois bancos


def test_ler_producao_e_copiar_novos_dois_bancos(
    dois_bancos: tuple[str, str],
) -> None:
    url_local, url_producao = dois_bancos
    hoje = hoje_fortaleza()
    ontem = hoje - timedelta(days=1)
    inicio_minimo = hoje - timedelta(days=JANELA_DIAS - 1)

    # Semeia a produção: municípios, 1 diário já existente e 1 pedido pendente.
    with obter_conexao(url_producao, registrar_vetor=False) as prod:
        registrar_municipio(prod, "2508901", "Mamanguape", "PB", "querido_diario")
        registrar_municipio(prod, "2510808", "Patos", "PB", "sigpub")

        id_existente_prod = prod.execute(
            """
            INSERT INTO diarios
                (territorio_id, municipio, uf, fonte, data, edicao, extra, url, hash, situacao)
            VALUES
                ('2508901', 'Mamanguape', 'PB', 'querido_diario', %s, '10', FALSE,
                 'https://exemplo.org/existente.pdf', 'hash-existente', 'processado')
            RETURNING id
            """,
            (ontem,),
        ).fetchone()[0]
        prod.execute(
            "INSERT INTO paginas (diario_id, numero, texto) VALUES (%s, 1, 'Página original')",
            (id_existente_prod,),
        )
        registrar_pedido_municipio(prod, "2510808")
        prod.commit()

    # 1. Leitura da produção -> cria o marcador no banco local.
    snap = ler_producao(url_producao, url_local, inicio_minimo)
    assert snap.max_id_marcador >= 1

    with obter_conexao(url_local, registrar_vetor=False) as local:
        marcadores = local.execute(
            "SELECT id, territorio_id, data, hash FROM diarios"
        ).fetchall()
        assert marcadores == [(snap.max_id_marcador, "2508901", ontem, "hash-existente")]
        # Marcador entra sem páginas.
        assert local.execute("SELECT COUNT(*) FROM paginas").fetchone()[0] == 0
        # Pedido pendente veio com prioridade alta (+1000).
        pedido_local = local.execute(
            "SELECT pedidos FROM pedidos_municipio WHERE territorio_id = '2510808'"
        ).fetchone()
        assert pedido_local == (1001,)

        # Coletor tentando gravar o mesmo diário no banco local bate no marcador por conflito.
        conflito_local = local.execute(
            """
            INSERT INTO diarios
                (territorio_id, municipio, uf, fonte, data, edicao, extra, url, hash, situacao)
            VALUES
                ('2508901', 'Mamanguape', 'PB', 'querido_diario', %s, '10', FALSE,
                 'https://exemplo.org/existente.pdf', 'hash-existente', 'processado')
            ON CONFLICT (territorio_id, data, hash) DO NOTHING
            RETURNING id
            """,
            (ontem,),
        ).fetchone()
        assert conflito_local is None

        # Para exercitar também o conflito em `copiar_novos` e a contagem de repetidos via
        # `faixas`, removemos o marcador local e inserimos o diário repetido com id > marcador
        # (simulando diário sem marcador local que já existe na produção).
        local.execute("DELETE FROM diarios WHERE id = %s", (snap.max_id_marcador,))
        id_repetido_local = int(
            local.execute(
                """
                INSERT INTO diarios
                    (territorio_id, municipio, uf, fonte, data, edicao, extra, url, hash, situacao)
                VALUES
                    ('2508901', 'Mamanguape', 'PB', 'querido_diario', %s, '10', FALSE,
                     'https://exemplo.org/existente.pdf', 'hash-existente', 'processado')
                RETURNING id
                """,
                (ontem,),
            ).fetchone()[0]
        )
        assert id_repetido_local > snap.max_id_marcador

        # Insere 1 diário novo com 2 páginas e 3 trechos com embedding_256 (halfvec(256)).
        id_novo_local = int(
            local.execute(
                """
                INSERT INTO diarios
                    (territorio_id, municipio, uf, fonte, data, edicao, extra, url, hash, situacao)
                VALUES
                    ('2510808', 'Patos', 'PB', 'sigpub', %s, '200', FALSE,
                     'https://exemplo.org/novo.pdf', 'hash-novo', 'processado')
                RETURNING id
                """,
                (hoje,),
            ).fetchone()[0]
        )
        pag1 = int(
            local.execute(
                """
                INSERT INTO paginas (diario_id, numero, texto)
                VALUES (%s, 1, 'Edital de concurso público página 1')
                RETURNING id
                """,
                (id_novo_local,),
            ).fetchone()[0]
        )
        pag2 = int(
            local.execute(
                """
                INSERT INTO paginas (diario_id, numero, texto)
                VALUES (%s, 2, 'Cronograma do concurso página 2')
                RETURNING id
                """,
                (id_novo_local,),
            ).fetchone()[0]
        )

        vetores_esperados = [_vetor_256(0), _vetor_256(10), _vetor_256(25)]
        for (pagina_id, ordem, texto), vet in zip(
            [
                (pag1, 0, "Trecho 1 da página 1"),
                (pag1, 1, "Trecho 2 da página 1"),
                (pag2, 0, "Trecho 1 da página 2"),
            ],
            vetores_esperados,
            strict=True,
        ):
            local.execute(
                """
                INSERT INTO trechos (pagina_id, ordem, texto, embedding_256, modelo_embedding)
                VALUES (%s, %s, %s, %s::halfvec(256), 'modelo-falso-256')
                """,
                (pagina_id, ordem, texto, _halfvec_literal(vet)),
            )
        local.commit()

    # Faixas atribuem ids a fontes lógicas diferentes da coluna `diarios.fonte`
    # (`querido_diario` -> `rotacao`; `sigpub` -> `famup_retroativo`).
    faixas = [("rotacao", id_repetido_local), ("famup_retroativo", id_novo_local)]
    resultados = {
        "rotacao": ResultadoRemoto(fonte="rotacao", inicio=ontem, fim=hoje),
        "famup_retroativo": ResultadoRemoto(fonte="famup_retroativo", inicio=ontem, fim=hoje),
    }

    # Proteção de tamanho do Neon: acima do limite não grava nada e levanta RuntimeError.
    with pytest.raises(RuntimeError, match="acima do limite"):
        copiar_novos(
            url_local,
            url_producao,
            snap.max_id_marcador,
            resultados,
            limite_bytes=1,
            faixas=faixas,
        )

    with obter_conexao(url_producao, registrar_vetor=False) as prod:
        assert prod.execute("SELECT COUNT(*) FROM diarios").fetchone()[0] == 1
        assert prod.execute("SELECT COUNT(*) FROM trechos").fetchone()[0] == 0
        assert (
            prod.execute(
                "SELECT atendido_em FROM pedidos_municipio WHERE territorio_id = '2510808'"
            ).fetchone()
            == (None,)
        )
    assert resultados["rotacao"].repetidos_producao == 0
    assert resultados["famup_retroativo"].gravados_producao == 0

    # Cópia dentro do limite: grava só o novo, ignora o repetido e conta por `faixas`.
    resumo = copiar_novos(
        url_local,
        url_producao,
        snap.max_id_marcador,
        resultados,
        limite_bytes=LIMITE_BYTES_PADRAO,
        faixas=faixas,
    )

    assert resultados["rotacao"].repetidos_producao == 1
    assert resultados["rotacao"].gravados_producao == 0
    assert resultados["famup_retroativo"].gravados_producao == 1
    assert resultados["famup_retroativo"].repetidos_producao == 0
    assert resumo["pedidos_atendidos"] == ["2510808"]

    with obter_conexao(url_producao, registrar_vetor=False) as prod:
        hashes = [
            linha[0]
            for linha in prod.execute("SELECT hash FROM diarios ORDER BY id").fetchall()
        ]
        assert hashes == ["hash-existente", "hash-novo"]

        id_novo_prod = prod.execute(
            "SELECT id FROM diarios WHERE hash = 'hash-novo'"
        ).fetchone()[0]
        paginas_prod = prod.execute(
            "SELECT numero, texto FROM paginas WHERE diario_id = %s ORDER BY numero",
            (id_novo_prod,),
        ).fetchall()
        assert paginas_prod == [
            (1, "Edital de concurso público página 1"),
            (2, "Cronograma do concurso página 2"),
        ]

        trechos_prod = prod.execute(
            """
            SELECT p.numero, t.ordem, t.texto, t.embedding_256::text, t.modelo_embedding
            FROM trechos t
            JOIN paginas p ON p.id = t.pagina_id
            WHERE p.diario_id = %s
            ORDER BY p.numero, t.ordem
            """,
            (id_novo_prod,),
        ).fetchall()
        assert len(trechos_prod) == 3

        trechos_local = None
        with obter_conexao(url_local, registrar_vetor=False) as local:
            trechos_local = local.execute(
                """
                SELECT p.numero, t.ordem, t.texto, t.embedding_256::text, t.modelo_embedding
                FROM trechos t
                JOIN paginas p ON p.id = t.pagina_id
                WHERE p.diario_id = %s
                ORDER BY p.numero, t.ordem
                """,
                (id_novo_local,),
            ).fetchall()
        assert trechos_prod == trechos_local
        for (_num, _ordem, _txt, emb_txt, _modelo), esperado in zip(
            trechos_prod, vetores_esperados, strict=True
        ):
            valores_vetor = [float(x) for x in emb_txt.strip("[]").split(",")]
            assert len(valores_vetor) == 256
            assert valores_vetor == esperado

        atendido_em = prod.execute(
            "SELECT atendido_em FROM pedidos_municipio WHERE territorio_id = '2510808'"
        ).fetchone()[0]
        assert atendido_em is not None


# ---------------------------------------------------------------------------
# 5. registrar_execucao + ler_producao seguinte


def test_registrar_execucao_e_ultima_boa_apenas_fontes_ok(
    dois_bancos: tuple[str, str],
) -> None:
    url_local, url_producao = dois_bancos

    resultados = {
        "querido_diario": ResultadoRemoto(
            fonte="querido_diario",
            inicio=date(2026, 12, 28),
            fim=date(2026, 12, 30),
            ok=True,
            novos_coletados=3,
            gravados_producao=3,
        ),
        "sigpub": ResultadoRemoto(
            fonte="sigpub",
            inicio=date(2026, 12, 29),
            fim=date(2026, 12, 31),
            ok=True,
            novos_coletados=1,
            gravados_producao=1,
        ),
        "dou": ResultadoRemoto(
            fonte="dou",
            inicio=date(2026, 12, 29),
            fim=date(2026, 12, 31),
            ok=False,
            falhas=1,
            erro="bloqueio do INLABS (fonte desativada até revisão)",
        ),
    }

    registrar_execucao(
        url_producao,
        resultados,
        {"tamanho_depois_bytes": 123456, "pedidos_atendidos": ["2510808"]},
        erro_geral=None,
    )

    with obter_conexao(url_producao, registrar_vetor=False) as prod:
        linha = prod.execute(
            """
            SELECT status, busca, relatorio->>'origem', relatorio, finalizado_em
            FROM execucoes_coleta
            """
        ).fetchone()
    assert linha is not None
    status, busca, origem, relatorio_json, finalizado_em = linha
    assert status == "erro"  # uma das fontes falhou
    assert busca == ORIGEM
    assert origem == "github-actions"
    assert "pedidos_atendidos" not in relatorio_json
    assert finalizado_em is not None

    # Uma execução posterior em que a gravação na produção falhou (`erro_geral` preenchido)
    # não pode avançar `ultima_boa` de fontes não gravadas.
    registrar_execucao(
        url_producao,
        {
            "querido_diario": ResultadoRemoto(
                fonte="querido_diario",
                inicio=date(2026, 12, 31),
                fim=date(2027, 1, 1),
                ok=True,
                novos_coletados=2,
            )
        },
        {},
        erro_geral="RuntimeError: acima do limite",
    )

    snap = ler_producao(url_producao, url_local, date(2026, 11, 2))
    assert snap.ultima_boa == {
        "querido_diario": date(2026, 12, 30),
        "sigpub": date(2026, 12, 31),
    }
    assert "dou" not in snap.ultima_boa


# ---------------------------------------------------------------------------
# 6. main (falha parcial, sucesso total e proteção das URLs na saída)


def _afirmar_sem_url(texto: str, *urls: str) -> None:
    for url in urls:
        assert url not in texto
        partes = urlparse(url)
        nome_banco = partes.path.lstrip("/")
        if nome_banco:
            assert nome_banco not in texto
        if partes.netloc:
            assert partes.netloc not in texto
        if partes.hostname:
            assert partes.hostname not in texto


def test_main_continua_apos_falha_retorna_codigo_e_oculta_urls(
    dois_bancos: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
) -> None:
    url_local, url_producao = dois_bancos
    resumo_gh = tmp_path / "step_summary.md"

    monkeypatch.setenv("PRODUCAO_DATABASE_URL", url_producao)
    monkeypatch.setenv("DATABASE_URL", url_local)
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(resumo_gh))
    monkeypatch.setattr(remota, "indexar_pendentes", lambda _conn, **_kw: 0)

    # Caso 1: uma fonte falha, as seguintes continuam e `main` retorna 1.
    chamadas_parcial: list[str] = []

    def _coletar_com_falha(
        fonte: str, inicio: date, fim: date, url_destino: str
    ) -> ResultadoRemoto:
        assert url_destino == url_local
        chamadas_parcial.append(fonte)
        if fonte == "dom_sc":
            return ResultadoRemoto(
                fonte=fonte,
                inicio=inicio,
                fim=fim,
                ok=False,
                falhas=1,
                erro="RuntimeError: portal indisponível",
            )
        return ResultadoRemoto(
            fonte=fonte,
            inicio=inicio,
            fim=fim,
            ok=True,
            novos_coletados=1,
        )

    monkeypatch.setattr(remota, "coletar_fonte", _coletar_com_falha)
    capsys.readouterr()
    caplog.clear()

    codigo_falha = main(["--fontes", "querido_diario,dom_sc,joao_pessoa"])
    saida_falha = capsys.readouterr()

    assert codigo_falha == 1
    assert chamadas_parcial == ["querido_diario", "dom_sc", "joao_pessoa"]
    assert "| querido_diario |" in saida_falha.out
    assert "| dom_sc |" in saida_falha.out
    assert "| joao_pessoa |" in saida_falha.out
    _afirmar_sem_url(saida_falha.out, url_producao, url_local)
    _afirmar_sem_url(saida_falha.err, url_producao, url_local)
    _afirmar_sem_url(caplog.text, url_producao, url_local)
    _afirmar_sem_url(resumo_gh.read_text(encoding="utf-8"), url_producao, url_local)

    # Caso 2: todas as fontes ok -> `main` retorna 0.
    chamadas_ok: list[str] = []

    def _coletar_tudo_ok(
        fonte: str, inicio: date, fim: date, _url_destino: str
    ) -> ResultadoRemoto:
        chamadas_ok.append(fonte)
        return ResultadoRemoto(fonte=fonte, inicio=inicio, fim=fim, ok=True, novos_coletados=2)

    monkeypatch.setattr(remota, "coletar_fonte", _coletar_tudo_ok)
    caplog.clear()

    codigo_ok = main(["--fontes", "querido_diario,sigpub,dou", "--desativadas", "dou"])
    saida_ok = capsys.readouterr()

    assert codigo_ok == 0
    assert chamadas_ok == ["querido_diario", "sigpub"]
    _afirmar_sem_url(saida_ok.out, url_producao, url_local)
    _afirmar_sem_url(saida_ok.err, url_producao, url_local)
    _afirmar_sem_url(caplog.text, url_producao, url_local)
    _afirmar_sem_url(resumo_gh.read_text(encoding="utf-8"), url_producao, url_local)

    # Caso 3: mesmo se `ler_producao` falhar com erro contendo a URL do banco, nada vaza.
    def _ler_falhando(*_args: object) -> None:
        raise psycopg.OperationalError(f"falha ao conectar em {url_producao}")

    monkeypatch.setattr(remota, "ler_producao", _ler_falhando)
    caplog.clear()

    codigo_erro_leitura = main(["--fontes", "querido_diario"])
    saida_erro_leitura = capsys.readouterr()

    assert codigo_erro_leitura == 1
    assert "OperationalError" in saida_erro_leitura.out
    _afirmar_sem_url(saida_erro_leitura.out, url_producao, url_local)
    _afirmar_sem_url(saida_erro_leitura.err, url_producao, url_local)
    _afirmar_sem_url(caplog.text, url_producao, url_local)


def test_coletar_fonte_sem_rede_trata_dou_sem_login_e_rotacao(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.delenv("INLABS_EMAIL", raising=False)
    monkeypatch.delenv("INLABS_SENHA", raising=False)

    inicio = date(2026, 12, 29)
    fim = date(2026, 12, 31)

    res_dou = coletar_fonte("dou", inicio, fim, url_banco_teste)
    assert not res_dou.ok
    assert res_dou.erro == "RuntimeError: login do INLABS ausente"

    chamou_rotacao: list[list[str]] = []

    def _falso_qd_territorios(
        territorios: list[str],
        _i: date,
        _f: date,
        *,
        database_url: str,
        simular: bool,
        resultado: object,
    ) -> None:
        assert database_url == url_banco_teste
        assert not simular
        chamou_rotacao.append(territorios)
        resultado.novos = 3  # type: ignore[attr-defined]

    monkeypatch.setattr(remota, "cidades_do_dia", lambda _u, _d: ["2508901", "3518800"])
    monkeypatch.setattr(
        "app.coleta.diaria._coletar_qd_por_territorios",
        _falso_qd_territorios,
    )
    res_rot = coletar_fonte("rotacao", inicio, fim, url_banco_teste)
    assert res_rot.ok
    assert res_rot.novos_coletados == 3
    assert chamou_rotacao == [["2508901", "3518800"]]

    # `famup_retroativo` delega ao coletor SIGPub do portal `famup` sem rede.
    from app.coleta.fontes import sigpub
    from app.coleta.fontes.dou_inlabs import RelatorioColetaDOU

    monkeypatch.setattr(
        sigpub,
        "coletar_portal_sigpub",
        lambda portal, _i, _f, *, database_url: sigpub.RelatorioColetaSigpub(
            portal=portal, uf="PB", diarios_novos=4, edicoes_falhas=0
        )
        if (portal == "famup" and database_url == url_banco_teste)
        else pytest.fail("parâmetros inesperados em famup_retroativo"),
    )
    res_famup = coletar_fonte("famup_retroativo", inicio, fim, url_banco_teste)
    assert res_famup.ok
    assert res_famup.novos_coletados == 4

    # `dou` com bloqueio WAF marca erro sem vazar credenciais.
    class _ClienteInlabsFalso:
        def __init__(self, email: str, senha: str) -> None:
            assert email == "teste@exemplo.org"
            assert senha == "segredo-inlabs"

        def __enter__(self) -> _ClienteInlabsFalso:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    monkeypatch.setenv("INLABS_EMAIL", "teste@exemplo.org")
    monkeypatch.setenv("INLABS_SENHA", "segredo-inlabs")
    monkeypatch.setattr(remota.dou_inlabs, "ClienteInlabs", _ClienteInlabsFalso)
    monkeypatch.setattr(
        remota.dou_inlabs,
        "coletar_dou_inlabs",
        lambda _i, _f, **_kw: RelatorioColetaDOU(secoes_falhas=1, bloqueio_waf=True),
    )
    res_waf = coletar_fonte("dou", inicio, fim, url_banco_teste)
    assert not res_waf.ok
    assert res_waf.erro == "bloqueio do INLABS (fonte desativada até revisão)"
    assert "segredo-inlabs" not in (res_waf.erro or "")


def test_tempo_esgotado_grava_so_diarios_prontos_e_completa_vetores(
    url_banco_teste: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setattr(
        remota.embeddings, "gerar_documentos", lambda ts, dimensoes=None: [[1.0] + [0.0] * 255] * len(ts)
    )
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        conexao.execute(
            "INSERT INTO municipios (codigo_ibge, nome, uf) VALUES ('2704302', 'Maceió', 'AL') "
            "ON CONFLICT DO NOTHING"
        )
        diario = conexao.execute(
            "INSERT INTO diarios (territorio_id, municipio, uf, fonte, data, url, hash, situacao) VALUES "
            "('2704302', 'Maceió', 'AL', 't', '2026-12-20', 'https://e.org/d.pdf', 'h', 'processado') "
            "RETURNING id"
        ).fetchone()[0]
        pagina = conexao.execute(
            "INSERT INTO paginas (diario_id, numero, texto) VALUES (%s, 1, 'x') RETURNING id", (diario,)
        ).fetchone()[0]
        conexao.execute(
            "INSERT INTO trechos (pagina_id, ordem, texto) VALUES (%s, 0, 'edital')", (pagina,)
        )
        # Prazo já vencido: nada é indexado e o diário fica de fora da gravação.
        assert remota.indexar_pendentes(conexao, parar_em=0.0) == 0
        assert remota.diarios_sem_vetor(conexao) == {diario}
    assert remota.completar_vetores_producao(url_banco_teste, float("inf")) == 1
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        assert remota.diarios_sem_vetor(conexao) == frozenset()


def test_historico_anda_para_tras_ate_completar_a_janela() -> None:
    hoje = date(2026, 12, 31)
    assert remota.bloco_historico(None, hoje) == (date(2026, 12, 24), date(2026, 12, 28))
    desde, blocos = None, 0
    while (bloco := remota.bloco_historico(desde, hoje)) is not None:
        desde, blocos = bloco[0], blocos + 1
    assert desde == hoje - timedelta(days=remota.JANELA_DIAS - 1) and blocos == 18


def test_execucao_agendada_faz_a_diaria_uma_vez_e_depois_o_historico() -> None:
    hoje = date(2026, 12, 31)
    assert remota.fontes_da_vez(remota.Snapshot(), hoje) == list(remota.FONTES)
    assert remota.fontes_da_vez(remota.Snapshot(diaria_feita=True), hoje) == ["historico"]
    cheio = remota.Snapshot(diaria_feita=True, tamanho_bytes=remota.LIMITE_BYTES_HISTORICO)
    assert remota.fontes_da_vez(cheio, hoje) == []
    completo = remota.Snapshot(diaria_feita=True, historico_desde=hoje - timedelta(days=89))
    assert remota.fontes_da_vez(completo, hoje) == []
