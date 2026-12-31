"""Testes da fila de pedidos de municípios (`pedidos_municipio` e `app.coleta.pedidos`)."""

from concurrent.futures import ThreadPoolExecutor

import httpx

from app.coleta.municipios import registrar_municipio
from app.coleta.pedidos import (
    FONTE_DOM_SC,
    FONTE_INDISPONIVEL,
    FONTE_QUERIDO_DIARIO,
    FONTE_SIGPUB,
    extrair_municipios_sigpub_html,
    listar_pedidos,
    main,
    marcar_pedidos_atendidos,
    registrar_pedido_municipio,
)
from app.db import obter_conexao
from app.migrar import aplicar_migracoes


def _semear_municipios(conexao) -> None:  # type: ignore[no-untyped-def]
    for codigo, nome, uf in (
        ("2507507", "João Pessoa", "PB"),
        ("2510808", "Patos", "PB"),
        ("4205456", "Forquilhinha", "SC"),
        ("1200401", "Rio Branco", "AC"),
    ):
        registrar_municipio(conexao, codigo, nome, uf, None)


def test_tabela_pedidos_nao_guarda_ip_nem_pergunta(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        colunas = {
            linha[0]
            for linha in conexao.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_name = 'pedidos_municipio'
                """
            ).fetchall()
        }
    assert colunas == {
        "territorio_id",
        "pedidos",
        "primeiro_em",
        "ultimo_em",
        "atendido_em",
    }


def test_upsert_concorrente_pedidos_municipio(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)

    total_requisicoes = 20

    def _incrementar(_indice: int) -> int:
        with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
            return registrar_pedido_municipio(conexao, "2507507")

    with ThreadPoolExecutor(max_workers=8) as executor:
        resultados = list(executor.map(_incrementar, range(total_requisicoes)))

    assert sorted(resultados) == list(range(1, total_requisicoes + 1))

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        linha = conexao.execute(
            "SELECT territorio_id, pedidos, atendido_em FROM pedidos_municipio"
        ).fetchone()
    assert linha == ("2507507", total_requisicoes, None)


def test_extrair_municipios_sigpub_html() -> None:
    html = """
    <html><body>
      <select id="busca_avancada_entidade">
        <option value="">Todas</option>
        <option value="1">Prefeitura Municipal de Patos - PB</option>
        <option value="2">Município de São José de Piranhas</option>
        <option value="3">Câmara Municipal de Patos</option>
        <option value="4">FAMUP - Federação das Associações</option>
      </select>
    </body></html>
    """
    nomes = extrair_municipios_sigpub_html(html, "PB")
    assert nomes == {"patos", "sao jose de piranhas"}


def test_listar_ordena_e_identifica_fontes_sem_acessar_internet(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)
        registrar_pedido_municipio(conexao, "1200401")  # AC: sem fonte (1 pedido)
        for _ in range(3):
            registrar_pedido_municipio(conexao, "2510808")  # PB: sigpub (3 pedidos)
        for _ in range(2):
            registrar_pedido_municipio(conexao, "4205456")  # SC: dom_sc (2 pedidos)
        for _ in range(5):
            registrar_pedido_municipio(conexao, "2507507")  # PB: querido_diario (5 pedidos)

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/cities":
            return httpx.Response(
                200,
                json={
                    "cities": [
                        {"territory_id": "2507507", "level": 3},
                        {"territory_id": "2510808", "level": 1},  # nível 1 não conta
                    ]
                },
            )
        if request.url.path == "/famup/pesquisar":
            return httpx.Response(
                200,
                text=(
                    '<select id="busca_avancada_entidade">'
                    "<option>Prefeitura Municipal de Patos</option>"
                    "</select>"
                ),
            )
        return httpx.Response(404, text="nao encontrado")

    with httpx.Client(transport=httpx.MockTransport(_handler)) as cliente:
        with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
            pedidos = listar_pedidos(conexao, cliente_http=cliente)

    assert [(p.territorio_id, p.pedidos, p.fonte_disponivel) for p in pedidos] == [
        ("2507507", 5, FONTE_QUERIDO_DIARIO),
        ("2510808", 3, FONTE_SIGPUB),
        ("4205456", 2, FONTE_DOM_SC),
        ("1200401", 1, FONTE_INDISPONIVEL),
    ]


def test_marcar_atendidos_e_reabrir_se_voltar_a_faltar(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)
        registrar_pedido_municipio(conexao, "2510808")
        registrar_pedido_municipio(conexao, "1200401")

        # Só Patos passa a ter diário.
        conexao.execute(
            """
            INSERT INTO diarios (territorio_id, municipio, uf, fonte, data, url, hash, situacao)
            VALUES ('2510808', 'Patos', 'PB', 'sigpub', '2026-12-29', 'https://ex.org/p.pdf', 'hp1', 'processado')
            """
        )
        marcados = marcar_pedidos_atendidos(conexao)
        assert marcados == ["2510808"]
        assert marcar_pedidos_atendidos(conexao) == []

        pendentes = listar_pedidos(conexao, consultar_fontes_remotas=False)
        assert [p.territorio_id for p in pendentes] == ["1200401"]

        # Novo pedido reabre o item (atendido_em volta a NULL).
        total = registrar_pedido_municipio(conexao, "2510808")
        assert total == 2
        linha = conexao.execute(
            "SELECT atendido_em FROM pedidos_municipio WHERE territorio_id = '2510808'"
        ).fetchone()
        assert linha == (None,)


def test_cli_listar_e_marcar_atendidos(
    url_banco_teste: str,
    monkeypatch,  # type: ignore[no-untyped-def]
    capsys,  # type: ignore[no-untyped-def]
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)
        registrar_pedido_municipio(conexao, "4205456")
        registrar_pedido_municipio(conexao, "4205456")
        registrar_pedido_municipio(conexao, "1200401")
        conexao.execute(
            """
            INSERT INTO diarios (territorio_id, municipio, uf, fonte, data, url, hash, situacao)
            VALUES ('1200401', 'Rio Branco', 'AC', 'teste', '2026-12-29', 'https://ex.org/r.pdf', 'hr1', 'processado')
            """
        )

    assert main(["--marcar-atendidos", "--listar", "--sem-consulta-externa"]) == 0
    saida = capsys.readouterr().out
    assert "Pedidos marcados como atendidos: 1" in saida
    assert "1200401" in saida
    assert "Forquilhinha/SC" in saida
    assert FONTE_DOM_SC in saida
