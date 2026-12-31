"""Fila de pedidos de municípios ainda sem diários no banco.

Uso:
    python -m app.coleta.pedidos --listar
    python -m app.coleta.pedidos --listar --sem-consulta-externa
    python -m app.coleta.pedidos --marcar-atendidos
"""

from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser

import httpx
import psycopg

from app.coleta.fontes.sigpub import (
    PORTAIS_SIGPUB,
    URL_BASE_SIGPUB,
    PortalSigpub,
    normalizar_texto_municipio,
)
from app.coleta.municipios import USER_AGENT_PADRAO
from app.config import carregar_configuracoes
from app.db import obter_conexao

TIMEOUT_FONTES_SEGUNDOS = 20.0
INTERVALO_SIGPUB_SEGUNDOS = 1.0
FONTE_QUERIDO_DIARIO = "querido_diario"
FONTE_SIGPUB = "sigpub"
FONTE_DOM_SC = "dom_sc"
FONTE_INDISPONIVEL = "sem fonte"


@dataclass(frozen=True)
class PedidoMunicipio:
    """Linha pendente da tabela `pedidos_municipio` enriquecida com nome, UF e fonte."""

    territorio_id: str
    nome: str
    uf: str
    pedidos: int
    primeiro_em: datetime
    ultimo_em: datetime
    fonte_disponivel: str = FONTE_INDISPONIVEL


class _ParserSelectEntidades(HTMLParser):
    """Extrai opções de `<select id="busca_avancada_entidade">` de uma página SIGPub."""

    def __init__(self) -> None:
        super().__init__()
        self._em_select = False
        self._em_option = False
        self._buffer: list[str] = []
        self.opcoes: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        if tag_l == "select":
            attrs_dict = {k.lower(): (v or "") for k, v in attrs}
            if attrs_dict.get("id") == "busca_avancada_entidade":
                self._em_select = True
        elif tag_l == "option" and self._em_select:
            self._em_option = True
            self._buffer = []

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l == "option" and self._em_option:
            texto = " ".join("".join(self._buffer).split())
            if texto:
                self.opcoes.append(texto)
            self._em_option = False
            self._buffer = []
        elif tag_l == "select" and self._em_select:
            self._em_select = False

    def handle_data(self, data: str) -> None:
        if self._em_option:
            self._buffer.append(data)


def extrair_municipios_sigpub_html(html: str, uf: str) -> set[str]:
    """Extrai nomes normalizados de prefeituras/municípios do HTML `/pesquisar` do SIGPub."""
    parser = _ParserSelectEntidades()
    parser.feed(html)

    nomes: set[str] = set()
    for opcao in parser.opcoes:
        norm = normalizar_texto_municipio(opcao, uf)
        for prefixo in (
            "prefeitura do municipio de ",
            "prefeitura do municipio do ",
            "prefeitura do municipio da ",
            "prefeitura municipal de ",
            "prefeitura municipal do ",
            "prefeitura municipal da ",
            "prefeitura de ",
            "prefeitura do ",
            "prefeitura da ",
            "municipio de ",
            "municipio do ",
            "municipio da ",
        ):
            if norm.startswith(prefixo):
                nome_limpo = norm[len(prefixo) :].strip()
                if nome_limpo:
                    nomes.add(nome_limpo)
                break
    return nomes


def registrar_pedido_municipio(
    conexao: psycopg.Connection,
    territorio_id: str,
) -> int:
    """Incrementa de forma atômica o contador de pedidos para um município sem diários.

    Não grava IP nem texto da pergunta. Seguro para requisições simultâneas.
    """
    codigo = territorio_id.strip()
    with conexao.transaction():
        linha = conexao.execute(
            """
            INSERT INTO pedidos_municipio (
                territorio_id, pedidos, primeiro_em, ultimo_em, atendido_em
            )
            VALUES (%s, 1, NOW(), NOW(), NULL)
            ON CONFLICT (territorio_id) DO UPDATE SET
                pedidos = pedidos_municipio.pedidos + 1,
                ultimo_em = NOW(),
                atendido_em = NULL
            RETURNING pedidos
            """,
            (codigo,),
        ).fetchone()
    assert linha is not None
    return int(linha[0])


def marcar_pedidos_atendidos(conexao: psycopg.Connection) -> list[str]:
    """Marca como atendidos os pedidos de municípios que passaram a ter diários no banco."""
    with conexao.transaction():
        linhas = conexao.execute(
            """
            UPDATE pedidos_municipio AS p
            SET atendido_em = NOW()
            WHERE p.atendido_em IS NULL
              AND EXISTS (
                  SELECT 1
                  FROM diarios AS d
                  WHERE d.territorio_id = p.territorio_id
              )
            RETURNING p.territorio_id
            """
        ).fetchall()
    return sorted(str(linha[0]) for linha in linhas)


def buscar_codigos_querido_diario_nivel_3(
    url_base: str | None = None,
    *,
    cliente_http: httpx.Client | None = None,
    timeout_segundos: float = TIMEOUT_FONTES_SEGUNDOS,
) -> set[str]:
    """Consulta `/cities?levels=3` no Querido Diário e devolve os códigos IBGE suportados."""
    base = (url_base or carregar_configuracoes().QUERIDO_DIARIO_URL).rstrip("/")
    cliente_proprio = cliente_http is None
    cliente = cliente_http or httpx.Client(
        timeout=timeout_segundos,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT_PADRAO},
    )
    try:
        resposta = cliente.get(
            f"{base}/cities",
            params={"levels": 3},
            timeout=timeout_segundos,
        )
        resposta.raise_for_status()
        dados = resposta.json()
    finally:
        if cliente_proprio:
            cliente.close()

    itens = dados.get("cities", []) if isinstance(dados, dict) else []
    codigos: set[str] = set()
    for item in itens:
        if not isinstance(item, dict):
            continue
        nivel = item.get("level")
        if nivel is not None and int(nivel) != 3:
            continue
        codigo = str(item.get("territory_id") or "").strip()
        if codigo:
            codigos.add(codigo)
    return codigos


def _portais_por_uf(ufs: set[str]) -> list[PortalSigpub]:
    return [
        portal
        for portal in PORTAIS_SIGPUB.values()
        if portal.uf in ufs
    ]


def buscar_municipios_sigpub_por_uf(
    ufs: set[str],
    *,
    cliente_http: httpx.Client | None = None,
    timeout_segundos: float = TIMEOUT_FONTES_SEGUNDOS,
    dormir: Callable[[float], None] = time.sleep,
) -> dict[str, set[str]]:
    """Consulta os portais SIGPub das UFs informadas e mapeia UF -> nomes normalizados."""
    portais = _portais_por_uf(ufs)
    if not portais:
        return {}

    resultado: dict[str, set[str]] = {}
    cliente_proprio = cliente_http is None
    cliente = cliente_http or httpx.Client(
        timeout=timeout_segundos,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT_PADRAO},
    )
    try:
        for idx, portal in enumerate(portais):
            if idx > 0:
                dormir(INTERVALO_SIGPUB_SEGUNDOS)
            url = f"{URL_BASE_SIGPUB}/{portal.slug}/pesquisar"
            try:
                resposta = cliente.get(url, timeout=timeout_segundos)
                resposta.raise_for_status()
                nomes = extrair_municipios_sigpub_html(resposta.text, portal.uf)
                resultado.setdefault(portal.uf, set()).update(nomes)
            except httpx.HTTPError as erro:
                print(
                    f"Aviso: falha ao consultar portal SIGPub {portal.slug}: {erro}",
                    file=sys.stderr,
                )
    finally:
        if cliente_proprio:
            cliente.close()
    return resultado


def determinar_fonte_disponivel(
    territorio_id: str,
    nome: str,
    uf: str,
    *,
    codigos_querido_diario: set[str],
    municipios_sigpub: dict[str, set[str]],
) -> str:
    """Indica a fonte disponível para um município na ordem de prioridade do projeto."""
    if territorio_id in codigos_querido_diario:
        return FONTE_QUERIDO_DIARIO

    uf_limpa = uf.strip().upper()
    nome_norm = normalizar_texto_municipio(nome, uf_limpa)
    if nome_norm in municipios_sigpub.get(uf_limpa, set()):
        return FONTE_SIGPUB

    if uf_limpa == "SC":
        return FONTE_DOM_SC

    return FONTE_INDISPONIVEL


def listar_pedidos(
    conexao: psycopg.Connection,
    *,
    incluir_atendidos: bool = False,
    codigos_querido_diario: set[str] | None = None,
    municipios_sigpub: dict[str, set[str]] | None = None,
    consultar_fontes_remotas: bool = True,
    cliente_http: httpx.Client | None = None,
) -> list[PedidoMunicipio]:
    """Lista os pedidos de municípios (mais pedidos primeiro) com a fonte disponível."""
    filtro = "" if incluir_atendidos else "WHERE p.atendido_em IS NULL"
    linhas = conexao.execute(
        f"""
        SELECT p.territorio_id, m.nome, m.uf, p.pedidos, p.primeiro_em, p.ultimo_em
        FROM pedidos_municipio AS p
        JOIN municipios AS m ON m.codigo_ibge = p.territorio_id
        {filtro}
        ORDER BY p.pedidos DESC, p.primeiro_em ASC, p.territorio_id ASC
        """
    ).fetchall()

    if not linhas:
        return []

    qd = set(codigos_querido_diario) if codigos_querido_diario is not None else set()
    sigpub = (
        {k: set(v) for k, v in municipios_sigpub.items()}
        if municipios_sigpub is not None
        else {}
    )

    if consultar_fontes_remotas:
        if codigos_querido_diario is None:
            try:
                qd = buscar_codigos_querido_diario_nivel_3(cliente_http=cliente_http)
            except (httpx.HTTPError, ValueError) as erro:
                print(
                    f"Aviso: falha ao consultar Querido Diário /cities: {erro}",
                    file=sys.stderr,
                )
        if municipios_sigpub is None:
            ufs_pendentes = {
                str(linha[2]).strip().upper()
                for linha in linhas
                if str(linha[0]) not in qd
            }
            sigpub = buscar_municipios_sigpub_por_uf(
                ufs_pendentes,
                cliente_http=cliente_http,
            )

    pedidos: list[PedidoMunicipio] = []
    for territorio_id, nome, uf, total, primeiro_em, ultimo_em in linhas:
        codigo = str(territorio_id)
        nome_str = str(nome)
        uf_str = str(uf).strip().upper()
        fonte = determinar_fonte_disponivel(
            codigo,
            nome_str,
            uf_str,
            codigos_querido_diario=qd,
            municipios_sigpub=sigpub,
        )
        pedidos.append(
            PedidoMunicipio(
                territorio_id=codigo,
                nome=nome_str,
                uf=uf_str,
                pedidos=int(total),
                primeiro_em=primeiro_em,
                ultimo_em=ultimo_em,
                fonte_disponivel=fonte,
            )
        )
    return pedidos


def _criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Gerencia a fila de pedidos de municípios sem diários no banco."
    )
    parser.add_argument(
        "--listar",
        action="store_true",
        help="Lista municípios pedidos (mais pedidos primeiro) com a fonte disponível.",
    )
    parser.add_argument(
        "--marcar-atendidos",
        action="store_true",
        help="Marca como atendidos os municípios que passaram a ter diários no banco.",
    )
    parser.add_argument(
        "--sem-consulta-externa",
        action="store_true",
        help="Não consulta Querido Diário nem SIGPub ao listar (mostra apenas dom_sc/sem fonte).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _criar_parser().parse_args(argv)
    if not args.listar and not args.marcar_atendidos:
        print("Use --listar ou --marcar-atendidos.", file=sys.stderr)
        return 1

    config = carregar_configuracoes()
    with obter_conexao(config.DATABASE_URL, registrar_vetor=False) as conexao:
        if args.marcar_atendidos:
            marcados = marcar_pedidos_atendidos(conexao)
            print(f"Pedidos marcados como atendidos: {len(marcados)}")
            for codigo in marcados:
                print(f"  - {codigo}")

        if args.listar:
            pedidos = listar_pedidos(
                conexao,
                consultar_fontes_remotas=not args.sem_consulta_externa,
            )
            if not pedidos:
                print("Nenhum pedido pendente.")
                return 0
            print(f"{'IBGE':<9} {'MUNICÍPIO/UF':<34} {'PEDIDOS':>7}  {'FONTE'}")
            for p in pedidos:
                local = f"{p.nome}/{p.uf}"
                print(f"{p.territorio_id:<9} {local:<34} {p.pedidos:>7}  {p.fonte_disponivel}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
