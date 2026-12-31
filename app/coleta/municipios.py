"""Consulta, registro e carga oficial de municípios brasileiros (IBGE).

Uso:
    python -m app.coleta.municipios --carregar
"""

import argparse
from dataclasses import dataclass
from typing import Any

import httpx
import psycopg

from app.config import carregar_configuracoes
from app.db import obter_conexao

URL_IBGE_MUNICIPIOS = "https://servicodados.ibge.gov.br/api/v1/localidades/municipios"
USER_AGENT_PADRAO = "diario-aberto/0.1 (coleta educada de dados publicos)"
TIMEOUT_IBGE_SEGUNDOS = 60.0


@dataclass(frozen=True)
class Municipio:
    """Registro de referência de um município brasileiro."""

    codigo_ibge: str
    nome: str
    uf: str
    fonte: str | None = None


def obter_municipio(
    conexao: psycopg.Connection,
    territorio_id: str,
) -> Municipio | None:
    """Busca um município pelo código IBGE de 7 dígitos."""
    linha = conexao.execute(
        """
        SELECT codigo_ibge, nome, uf, fonte
        FROM municipios
        WHERE codigo_ibge = %s
        """,
        (territorio_id.strip(),),
    ).fetchone()
    if linha is None:
        return None
    return Municipio(
        codigo_ibge=str(linha[0]),
        nome=str(linha[1]),
        uf=str(linha[2]),
        fonte=str(linha[3]) if linha[3] is not None else None,
    )


def registrar_municipio(
    conexao: psycopg.Connection,
    territorio_id: str,
    nome: str,
    uf: str,
    fonte: str | None = None,
) -> Municipio:
    """Insere ou atualiza um município na tabela `municipios`.

    Se `fonte` for None numa atualização, mantém a fonte já registrada no banco.
    """
    codigo = territorio_id.strip()
    nome_limpo = nome.strip()
    uf_limpa = uf.strip().upper()
    fonte_limpa = fonte.strip() if fonte and fonte.strip() else None

    linha = conexao.execute(
        """
        INSERT INTO municipios (codigo_ibge, nome, uf, fonte, atualizado_em)
        VALUES (%s, %s, %s, %s, NOW())
        ON CONFLICT (codigo_ibge) DO UPDATE SET
            nome = EXCLUDED.nome,
            uf = EXCLUDED.uf,
            fonte = COALESCE(EXCLUDED.fonte, municipios.fonte),
            atualizado_em = NOW()
        RETURNING codigo_ibge, nome, uf, fonte
        """,
        (codigo, nome_limpo, uf_limpa, fonte_limpa),
    ).fetchone()
    assert linha is not None
    return Municipio(
        codigo_ibge=str(linha[0]),
        nome=str(linha[1]),
        uf=str(linha[2]),
        fonte=str(linha[3]) if linha[3] is not None else None,
    )


def _extrair_uf_item_ibge(item: dict[str, Any]) -> str:
    """Extrai a sigla da UF do item do IBGE, com fallback para região imediata."""
    microrregiao = item.get("microrregiao")
    if isinstance(microrregiao, dict):
        mesorregiao = microrregiao.get("mesorregiao")
        if isinstance(mesorregiao, dict):
            uf = mesorregiao.get("UF")
            if isinstance(uf, dict) and uf.get("sigla"):
                return str(uf["sigla"]).strip().upper()

    regiao_imediata = item.get("regiao-imediata")
    if isinstance(regiao_imediata, dict):
        regiao_intermediaria = regiao_imediata.get("regiao-intermediaria")
        if isinstance(regiao_intermediaria, dict):
            uf = regiao_intermediaria.get("UF")
            if isinstance(uf, dict) and uf.get("sigla"):
                return str(uf["sigla"]).strip().upper()

    raise ValueError(f"Município do IBGE sem UF identificável: {item.get('id')!r}")


def extrair_municipios_ibge(dados: list[dict[str, Any]]) -> list[Municipio]:
    """Converte o JSON da API de localidades do IBGE em objetos `Municipio`."""
    municipios: list[Municipio] = []
    for item in dados:
        if not isinstance(item, dict):
            continue
        codigo = str(item.get("id") or "").strip()
        nome = str(item.get("nome") or "").strip()
        if len(codigo) != 7 or not codigo.isdigit() or not nome:
            raise ValueError(f"Item inválido da API do IBGE: {item!r}")
        uf = _extrair_uf_item_ibge(item)
        municipios.append(Municipio(codigo_ibge=codigo, nome=nome, uf=uf, fonte=None))
    return municipios


def baixar_municipios_ibge(
    url: str = URL_IBGE_MUNICIPIOS,
    *,
    cliente_http: httpx.Client | None = None,
    timeout_segundos: float = TIMEOUT_IBGE_SEGUNDOS,
) -> list[Municipio]:
    """Baixa a lista oficial de municípios brasileiros da API pública do IBGE."""
    cliente_proprio = cliente_http is None
    cliente = cliente_http or httpx.Client(
        timeout=timeout_segundos,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT_PADRAO},
    )
    try:
        resposta = cliente.get(url, timeout=timeout_segundos)
        resposta.raise_for_status()
        dados = resposta.json()
    finally:
        if cliente_proprio:
            cliente.close()

    if not isinstance(dados, list):
        raise ValueError("Resposta inesperada da API do IBGE: esperado uma lista.")
    return extrair_municipios_ibge(dados)


def carregar_municipios_ibge(
    conexao: psycopg.Connection,
    *,
    municipios: list[Municipio] | None = None,
    url: str = URL_IBGE_MUNICIPIOS,
    cliente_http: httpx.Client | None = None,
) -> int:
    """Carrega todos os municípios do IBGE na tabela `municipios` sem apagar fontes salvas."""
    lista = (
        municipios
        if municipios is not None
        else baixar_municipios_ibge(url=url, cliente_http=cliente_http)
    )
    with conexao.transaction():
        with conexao.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO municipios (codigo_ibge, nome, uf, fonte, atualizado_em)
                VALUES (%s, %s, %s, %s, NOW())
                ON CONFLICT (codigo_ibge) DO UPDATE SET
                    nome = EXCLUDED.nome,
                    uf = EXCLUDED.uf,
                    fonte = COALESCE(EXCLUDED.fonte, municipios.fonte),
                    atualizado_em = NOW()
                """,
                [
                    (m.codigo_ibge, m.nome, m.uf, m.fonte)
                    for m in lista
                ],
            )
    return len(lista)


def _criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Gerencia a tabela oficial de municípios do IBGE."
    )
    parser.add_argument(
        "--carregar",
        action="store_true",
        help="Baixa a lista oficial do IBGE e preenche a tabela municipios.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _criar_parser().parse_args(argv)
    if not args.carregar:
        print("Use --carregar para preencher a tabela municipios a partir do IBGE.")
        return 1

    config = carregar_configuracoes()
    with obter_conexao(config.DATABASE_URL, registrar_vetor=False) as conexao:
        processados = carregar_municipios_ibge(conexao)
        total = conexao.execute("SELECT COUNT(*) FROM municipios").fetchone()[0]
    print(f"Municípios processados do IBGE: {processados}. Total na tabela: {total}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
