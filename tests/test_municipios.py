"""Testes sem rede do módulo de municípios (registro, consulta e carga IBGE)."""

import httpx

from app.coleta.municipios import (
    Municipio,
    baixar_municipios_ibge,
    carregar_municipios_ibge,
    extrair_municipios_ibge,
    obter_municipio,
    registrar_municipio,
)
from app.db import obter_conexao
from app.migrar import aplicar_migracoes


def test_extrair_municipios_ibge_aceita_fallback_regiao_imediata() -> None:
    payload = [
        {
            "id": 2704302,
            "nome": "Maceió",
            "microrregiao": {
                "mesorregiao": {
                    "UF": {"sigla": "AL"},
                }
            },
        },
        {
            "id": 5101837,
            "nome": "Boa Esperança do Norte",
            "microrregiao": None,
            "regiao-imediata": {
                "regiao-intermediaria": {
                    "UF": {"sigla": "MT"},
                }
            },
        },
    ]

    municipios = extrair_municipios_ibge(payload)
    assert municipios == [
        Municipio(codigo_ibge="2704302", nome="Maceió", uf="AL", fonte=None),
        Municipio(codigo_ibge="5101837", nome="Boa Esperança do Norte", uf="MT", fonte=None),
    ]


def test_baixar_municipios_ibge_usa_user_agent_e_cliente_injetado() -> None:
    cabecalho_ua = ""

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal cabecalho_ua
        cabecalho_ua = request.headers.get("User-Agent", "")
        return httpx.Response(
            200,
            json=[
                {
                    "id": 2507507,
                    "nome": "João Pessoa",
                    "microrregiao": {"mesorregiao": {"UF": {"sigla": "PB"}}},
                }
            ],
        )

    http = httpx.Client(
        transport=httpx.MockTransport(handler),
        headers={"User-Agent": "diario-aberto/teste"},
    )
    try:
        resultado = baixar_municipios_ibge(cliente_http=http)
    finally:
        http.close()

    assert cabecalho_ua == "diario-aberto/teste"
    assert resultado == [Municipio(codigo_ibge="2507507", nome="João Pessoa", uf="PB")]


def test_registrar_obter_e_carregar_preserva_fonte_existente(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        assert obter_municipio(conexao, "2704302") is None

        salvo = registrar_municipio(conexao, "2704302", "Maceió", "al", "querido_diario")
        assert salvo == Municipio(
            codigo_ibge="2704302",
            nome="Maceió",
            uf="AL",
            fonte="querido_diario",
        )
        assert obter_municipio(conexao, "2704302") == salvo

        total = carregar_municipios_ibge(
            conexao,
            municipios=[
                Municipio(codigo_ibge="2704302", nome="Maceió", uf="AL", fonte=None),
                Municipio(codigo_ibge="2507507", nome="João Pessoa", uf="PB", fonte=None),
            ],
        )
        assert total == 2

        maceio = obter_municipio(conexao, "2704302")
        jp = obter_municipio(conexao, "2507507")
        assert maceio is not None and maceio.fonte == "querido_diario"
        assert jp == Municipio(codigo_ibge="2507507", nome="João Pessoa", uf="PB", fonte=None)
