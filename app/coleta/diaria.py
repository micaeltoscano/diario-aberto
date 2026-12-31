"""Coleta diária unificada do Brasil (roda no computador local com IP brasileiro).

Executa em sequência, tolerando falha de uma fonte:
  1. Coletores configurados (`querido_diario`, `sigpub`, `dom_sc`, `joao_pessoa`)
     para os últimos N dias (diários costumam entrar atrasados), priorizando
     os municípios mais pedidos em `pedidos_municipio` quando a fonte permite.
  2. Indexação dos trechos pendentes (`app.busca.indexar.indexar_pendentes`).
  3. Limpeza de diários fora da janela (`app.coleta.limpar_antigos`).
  4. Marcação de pedidos atendidos (`app.coleta.pedidos.marcar_pedidos_atendidos`).

Usa `pg_try_advisory_lock` para impedir duas coletas simultâneas (compartilhando
a mesma chave com `POST /interno/coletas`) e registra a execução em
`execucoes_coleta`.

Uso:
    python -m app.coleta.diaria
    python -m app.coleta.diaria --dias 3 --fontes querido_diario,sigpub,dom_sc,joao_pessoa --portais famup
    python -m app.coleta.diaria --dias 2 --simular
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
import json
import logging
import sys
import time
from typing import Any

import httpx
import psycopg

from app.agente.datas import hoje_fortaleza
from app.busca.indexar import indexar_pendentes
from app.coleta.fonte import ClienteQueridoDiario, USER_AGENT_PADRAO
from app.coleta.fontes import dom_sc, joao_pessoa, querido_diario_nacional, sigpub
from app.coleta.gravar import gravar_diario
from app.coleta.limpar_antigos import RelatorioLimpeza, limpar_diarios_antigos
from app.coleta.municipios import obter_municipio, registrar_municipio
from app.coleta.pdf import calcular_hash, extrair_paginas
from app.coleta.pedidos import marcar_pedidos_atendidos
from app.coleta.tema import consulta_querido_diario
from app.config import carregar_configuracoes
from app.db import obter_conexao, obter_url_banco_direta

logger = logging.getLogger(__name__)

# Chave compartilhada com app/api/interno.py (distinta da chave de migrações em app/migrar.py).
CHAVE_BLOQUEIO_COLETA = 742910385

FONTES_PADRAO: tuple[str, ...] = ("querido_diario", "sigpub", "dom_sc", "joao_pessoa")
FONTES_VALIDAS = frozenset(FONTES_PADRAO)
PORTAIS_PADRAO: tuple[str, ...] = ("famup",)


class ErroColetaEmAndamento(RuntimeError):
    """Lançada quando já existe outra coleta segurando o advisory lock."""


@dataclass
class ResultadoFonte:
    """Contadores consolidados de uma fonte dentro da coleta diária."""

    fonte: str
    novos: int = 0
    pulados: int = 0
    sem_texto: int = 0
    falhas: int = 0
    paginas: int = 0
    trechos: int = 0
    erros: list[str] = field(default_factory=list)
    erro_fatal: str | None = None

    def para_dict(self) -> dict[str, Any]:
        return {
            "fonte": self.fonte,
            "novos": self.novos,
            "pulados": self.pulados,
            "sem_texto": self.sem_texto,
            "falhas": self.falhas,
            "paginas": self.paginas,
            "trechos": self.trechos,
            "erros": list(self.erros),
            "erro_fatal": self.erro_fatal,
        }


@dataclass
class RelatorioDiaria:
    """Resumo completo de uma execução da coleta diária unificada."""

    data_inicio: date
    data_fim: date
    dias: int
    janela_dias: int
    fontes: list[str]
    portais: list[str]
    simulado: bool = False
    execucao_id: int | None = None
    resultados_fontes: list[ResultadoFonte] = field(default_factory=list)
    trechos_indexados: int = 0
    erro_indexacao: str | None = None
    limpeza: RelatorioLimpeza | None = None
    erro_limpeza: str | None = None
    pedidos_priorizados: list[str] = field(default_factory=list)
    pedidos_atendidos: list[str] = field(default_factory=list)
    erro_pedidos: str | None = None
    tamanho_banco_bytes: int | None = None
    tamanho_banco: str | None = None

    @property
    def novos(self) -> int:
        return sum(r.novos for r in self.resultados_fontes)

    @property
    def pulados(self) -> int:
        return sum(r.pulados for r in self.resultados_fontes)

    @property
    def sem_texto(self) -> int:
        return sum(r.sem_texto for r in self.resultados_fontes)

    @property
    def falhas(self) -> int:
        return sum(r.falhas for r in self.resultados_fontes)

    @property
    def paginas_gravadas(self) -> int:
        return sum(r.paginas for r in self.resultados_fontes)

    @property
    def trechos_gravados(self) -> int:
        return sum(r.trechos for r in self.resultados_fontes)

    @property
    def todas_fontes_falharam(self) -> bool:
        return bool(self.resultados_fontes) and all(
            r.erro_fatal is not None for r in self.resultados_fontes
        )

    def para_dict(self) -> dict[str, Any]:
        limpeza_dict: dict[str, Any] | None = None
        if self.limpeza is not None:
            limpeza_dict = {
                "data_corte": self.limpeza.data_corte.isoformat(),
                "dias": self.limpeza.dias,
                "simulacao": self.limpeza.simulacao,
                "diarios": self.limpeza.diarios,
                "paginas": self.limpeza.paginas,
                "trechos": self.limpeza.trechos,
            }

        return {
            "execucao_id": self.execucao_id,
            "data_inicio": self.data_inicio.isoformat(),
            "data_fim": self.data_fim.isoformat(),
            "dias": self.dias,
            "janela_dias": self.janela_dias,
            "simulado": self.simulado,
            "portais_sigpub": list(self.portais),
            "encontrados": self.novos + self.pulados + self.sem_texto + self.falhas,
            "novos": self.novos,
            "pulados": self.pulados,
            "repetidos": self.pulados,
            "sem_texto": self.sem_texto,
            "falhas": self.falhas,
            "paginas_gravadas": self.paginas_gravadas,
            "trechos_gravados": self.trechos_gravados,
            "fontes": {r.fonte: r.para_dict() for r in self.resultados_fontes},
            "indexacao": {
                "trechos_indexados": self.trechos_indexados,
                "erro": self.erro_indexacao,
            },
            "limpeza": limpeza_dict,
            "erro_limpeza": self.erro_limpeza,
            "pedidos": {
                "priorizados": list(self.pedidos_priorizados),
                "atendidos": list(self.pedidos_atendidos),
                "erro": self.erro_pedidos,
            },
            "tamanho_banco_bytes": self.tamanho_banco_bytes,
            "tamanho_banco": self.tamanho_banco,
        }

    def formatar(self) -> str:
        modo = " (SIMULAÇÃO)" if self.simulado else ""
        linhas = [
            f"Relatório da coleta diária{modo} "
            f"({self.data_inicio.isoformat()} a {self.data_fim.isoformat()}, {self.dias} dia(s)):"
        ]
        if self.execucao_id is not None:
            linhas.append(f"  execucao_id: {self.execucao_id}")
        if self.pedidos_priorizados:
            linhas.append(
                f"  municipios_priorizados ({len(self.pedidos_priorizados)}): "
                + ", ".join(self.pedidos_priorizados[:15])
            )

        linhas.append("  fontes:")
        for res in self.resultados_fontes:
            sufixo_fatal = f" [ERRO: {res.erro_fatal}]" if res.erro_fatal else ""
            linhas.append(
                f"    - {res.fonte}: novos={res.novos} pulados={res.pulados} "
                f"sem_texto={res.sem_texto} falhas={res.falhas} "
                f"paginas={res.paginas} trechos={res.trechos}{sufixo_fatal}"
            )
            for erro in res.erros[:5]:
                linhas.append(f"        * {erro}")
            if len(res.erros) > 5:
                linhas.append(f"        * (+{len(res.erros) - 5} erro(s))")

        linhas.append(
            f"  total: novos={self.novos} pulados={self.pulados} "
            f"sem_texto={self.sem_texto} falhas={self.falhas} "
            f"paginas={self.paginas_gravadas} trechos={self.trechos_gravados}"
        )

        if self.erro_indexacao:
            linhas.append(f"  indexacao: ERRO ({self.erro_indexacao})")
        else:
            linhas.append(f"  indexacao: {self.trechos_indexados} trecho(s) indexado(s)")

        if self.erro_limpeza:
            linhas.append(f"  limpeza ({self.janela_dias}d): ERRO ({self.erro_limpeza})")
        elif self.limpeza is not None:
            acao = "seriam removidos" if self.limpeza.simulacao else "removidos"
            linhas.append(
                f"  limpeza ({self.limpeza.dias}d, < {self.limpeza.data_corte.isoformat()}): "
                f"{acao} diarios={self.limpeza.diarios} paginas={self.limpeza.paginas} "
                f"trechos={self.limpeza.trechos}"
            )

        if self.erro_pedidos:
            linhas.append(f"  pedidos_atendidos: ERRO ({self.erro_pedidos})")
        else:
            detalhe = f" ({', '.join(self.pedidos_atendidos)})" if self.pedidos_atendidos else ""
            linhas.append(f"  pedidos_atendidos: {len(self.pedidos_atendidos)}{detalhe}")

        if self.tamanho_banco is not None:
            bytes_txt = (
                f" ({self.tamanho_banco_bytes} bytes)"
                if self.tamanho_banco_bytes is not None
                else ""
            )
            linhas.append(f"  tamanho_banco: {self.tamanho_banco}{bytes_txt}")

        return "\n".join(linhas)


def _analisar_lista_fontes(texto: str) -> list[str]:
    itens = [parte.strip().lower() for parte in texto.split(",") if parte.strip()]
    if not itens:
        raise ValueError("Informe ao menos uma fonte em --fontes.")
    invalidas = [item for item in itens if item not in FONTES_VALIDAS]
    if invalidas:
        validas_txt = ", ".join(FONTES_PADRAO)
        raise ValueError(
            f"Fonte(s) desconhecida(s): {', '.join(invalidas)}. Válidas: {validas_txt}."
        )
    # Preserva a ordem e remove duplicadas.
    return list(dict.fromkeys(itens))


def _analisar_lista_portais(texto: str) -> list[str]:
    itens = [parte.strip().lower() for parte in texto.split(",") if parte.strip()]
    if not itens:
        raise ValueError("Informe ao menos um portal em --portais.")
    invalidos = [item for item in itens if item not in sigpub.PORTAIS_SIGPUB]
    if invalidos:
        validos_txt = ", ".join(sorted(sigpub.PORTAIS_SIGPUB))
        raise ValueError(
            f"Portal(is) SIGPub desconhecido(s): {', '.join(invalidos)}. Válidos: {validos_txt}."
        )
    return list(dict.fromkeys(itens))


def _carregar_pedidos_prioritarios(database_url: str) -> list[tuple[str, str, int]]:
    """Retorna `(territorio_id, uf, pedidos)` dos pedidos pendentes, mais pedidos primeiro."""
    try:
        with obter_conexao(database_url, registrar_vetor=False, timeout_segundos=5) as conn:
            linhas = conn.execute(
                """
                SELECT p.territorio_id, m.uf, p.pedidos
                FROM pedidos_municipio AS p
                JOIN municipios AS m ON m.codigo_ibge = p.territorio_id
                WHERE p.atendido_em IS NULL
                ORDER BY p.pedidos DESC, p.primeiro_em ASC, p.territorio_id ASC
                """
            ).fetchall()
    except (psycopg.Error, OSError) as erro:
        logger.warning("Não foi possível consultar pedidos_municipio: %s", erro)
        return []
    return [(str(t), str(u).strip().upper(), int(total)) for t, u, total in linhas]


def ordenar_portais_por_pedidos(
    portais: list[str],
    pedidos: list[tuple[str, str, int]],
) -> list[str]:
    """Coloca primeiro os portais SIGPub das UFs com mais pedidos pendentes."""
    peso_por_uf: dict[str, int] = defaultdict(int)
    for _territorio_id, uf, total in pedidos:
        peso_por_uf[uf.upper()] += total

    # `sorted` em Python é estável: empates preservam a ordem original.
    return sorted(
        portais,
        key=lambda slug: -peso_por_uf.get(sigpub.PORTAIS_SIGPUB[slug].uf.upper(), 0),
    )


def _coletar_qd_por_territorios(
    territorios: list[str],
    data_inicio: date,
    data_fim: date,
    *,
    database_url: str,
    simular: bool,
    resultado: ResultadoFonte,
    dormir: Callable[[float], None] = time.sleep,
) -> None:
    """Coleta primeiro os territórios mais pedidos no Querido Diário (antes da varredura geral)."""
    if not territorios:
        return

    config = carregar_configuracoes()
    consulta = consulta_querido_diario()

    with ClienteQueridoDiario(
        url_base=config.QUERIDO_DIARIO_URL,
        max_requisicoes_por_minuto=querido_diario_nacional.MAX_REQUISICOES_API_POR_MINUTO,
        timeout_segundos=querido_diario_nacional.TIMEOUT_API_SEGUNDOS,
        max_tentativas=querido_diario_nacional.MAX_TENTATIVAS_API,
        espera_base_segundos=querido_diario_nacional.ESPERA_BASE_API_SEGUNDOS,
        dormir=dormir,
    ) as cliente_api:
        with obter_conexao(database_url, registrar_vetor=False) as conexao:
            with httpx.Client(
                timeout=querido_diario_nacional.TIMEOUT_API_SEGUNDOS,
                follow_redirects=True,
                headers={"User-Agent": USER_AGENT_PADRAO},
            ) as cliente_pdf:
                baixar = querido_diario_nacional._criar_downloader_padrao(
                    cliente_pdf, dormir=dormir
                )
                for territorio_id in territorios:
                    try:
                        diarios = cliente_api.buscar_diarios(
                            territorio_id,
                            data_inicio,
                            data_fim,
                            busca=consulta,
                        )
                    except Exception as erro:
                        msg = f"QD prioridade {territorio_id}: {type(erro).__name__}: {erro}"
                        resultado.falhas += 1
                        resultado.erros.append(msg)
                        logger.warning("%s", msg)
                        continue

                    for diario in diarios:
                        sigla_uf = querido_diario_nacional._resolver_uf(diario)
                        if simular:
                            resultado.novos += 1
                            continue
                        try:
                            if querido_diario_nacional._diario_ja_gravado(
                                conexao,
                                diario.territorio_id,
                                diario.data,
                                diario.url,
                            ):
                                resultado.pulados += 1
                                continue

                            conteudo_pdf = baixar(diario.url)
                            hash_pdf = calcular_hash(conteudo_pdf)
                            paginas = extrair_paginas(conteudo_pdf)
                            tem_texto = any(p.texto.strip() for p in paginas)

                            with conexao.transaction():
                                if obter_municipio(conexao, diario.territorio_id) is None:
                                    registrar_municipio(
                                        conexao,
                                        diario.territorio_id,
                                        diario.municipio,
                                        sigla_uf,
                                        querido_diario_nacional.NOME_FONTE,
                                    )
                                gravacao = gravar_diario(
                                    conexao,
                                    fonte=querido_diario_nacional.NOME_FONTE,
                                    territorio_id=diario.territorio_id,
                                    municipio=diario.municipio,
                                    uf=sigla_uf,
                                    data=diario.data,
                                    url=diario.url,
                                    hash=hash_pdf,
                                    paginas=paginas,
                                    edicao=diario.edicao,
                                    extra=diario.extra,
                                    filtrar_tema=True,
                                )

                            if not gravacao.novo:
                                resultado.pulados += 1
                            elif not tem_texto:
                                resultado.sem_texto += 1
                            else:
                                resultado.novos += 1
                                resultado.paginas += gravacao.paginas_gravadas
                                resultado.trechos += gravacao.trechos_gravados
                        except Exception as erro:
                            msg = (
                                f"QD prioridade {diario.territorio_id} "
                                f"{diario.data.isoformat()}: {type(erro).__name__}: {erro}"
                            )
                            resultado.falhas += 1
                            resultado.erros.append(msg)
                            logger.warning("%s", msg)


def _obter_tamanho_banco(database_url: str) -> tuple[int | None, str | None]:
    try:
        with obter_conexao(database_url, registrar_vetor=False, timeout_segundos=5) as conn:
            linha = conn.execute(
                "SELECT pg_database_size(current_database()), "
                "pg_size_pretty(pg_database_size(current_database()))"
            ).fetchone()
        if linha is None:
            return (None, None)
        return (int(linha[0]), str(linha[1]))
    except (psycopg.Error, OSError) as erro:
        logger.warning("Não foi possível medir o tamanho do banco: %s", erro)
        return (None, None)


def _registrar_inicio_execucao(
    conn_lock: psycopg.Connection,
    data_inicio: date,
    data_fim: date,
    busca: str,
) -> int:
    linha = conn_lock.execute(
        """
        INSERT INTO execucoes_coleta (status, data_inicio, data_fim, busca)
        VALUES ('em_andamento', %s, %s, %s)
        RETURNING id
        """,
        (data_inicio, data_fim, busca),
    ).fetchone()
    assert linha is not None
    return int(linha[0])


def _registrar_fim_execucao(
    database_url: str,
    execucao_id: int,
    *,
    status: str,
    relatorio: dict[str, Any],
    erro: str | None = None,
) -> None:
    try:
        with obter_conexao(database_url, registrar_vetor=False, timeout_segundos=5) as conn:
            conn.execute(
                """
                UPDATE execucoes_coleta
                SET status = %s,
                    relatorio = %s::jsonb,
                    erro = %s,
                    finalizado_em = NOW()
                WHERE id = %s
                """,
                (status, json.dumps(relatorio, ensure_ascii=False), erro, execucao_id),
            )
            conn.commit()
    except (psycopg.Error, OSError) as erro_db:
        logger.warning(
            "Falha ao atualizar execucoes_coleta id=%s: %s",
            execucao_id,
            erro_db.__class__.__name__,
        )


def executar_coleta_diaria(
    *,
    dias: int = 3,
    data_inicio: date | None = None,
    data_fim: date | None = None,
    fontes: list[str] | tuple[str, ...] = FONTES_PADRAO,
    portais: list[str] | tuple[str, ...] = PORTAIS_PADRAO,
    simular: bool = False,
    janela_dias: int | None = None,
    busca: str | None = None,
    database_url: str | None = None,
    adquirir_lock: bool = True,
    registrar_execucao: bool = True,
    execucao_id: int | None = None,
    executar_indexacao: bool = True,
    coletar_qd_fn: Callable[..., querido_diario_nacional.RelatorioColetaNacional] | None = None,
    coletar_qd_territorio_fn: Callable[..., None] | None = None,
    coletar_sigpub_fn: Callable[..., sigpub.RelatorioColetaSigpub] | None = None,
    coletar_dom_sc_fn: Callable[..., dom_sc.RelatorioDomSC] | None = None,
    coletar_jp_fn: Callable[..., joao_pessoa.RelatorioColetaJoaoPessoa] | None = None,
    indexar_fn: Callable[[psycopg.Connection], int] | None = None,
    limpar_fn: Callable[..., RelatorioLimpeza] | None = None,
    marcar_pedidos_fn: Callable[[psycopg.Connection], list[str]] | None = None,
) -> RelatorioDiaria:
    """Executa a rotina diária completa e devolve um relatório consolidado."""
    if dias < 1:
        raise ValueError("dias deve ser maior ou igual a 1.")

    config = carregar_configuracoes()
    url_banco = obter_url_banco_direta(database_url)
    janela = janela_dias if janela_dias is not None else config.JANELA_DIAS

    fim = data_fim or hoje_fortaleza()
    inicio = data_inicio or (fim - timedelta(days=dias - 1))
    if inicio > fim:
        raise ValueError("data_inicio não pode ser maior que data_fim.")

    fontes_lista = list(dict.fromkeys(f.strip().lower() for f in fontes if f.strip()))
    portais_lista = list(dict.fromkeys(p.strip().lower() for p in portais if p.strip()))
    for f in fontes_lista:
        if f not in FONTES_VALIDAS:
            raise ValueError(f"Fonte desconhecida: '{f}'.")
    for p in portais_lista:
        if p not in sigpub.PORTAIS_SIGPUB:
            raise ValueError(f"Portal SIGPub desconhecido: '{p}'.")

    relatorio = RelatorioDiaria(
        data_inicio=inicio,
        data_fim=fim,
        dias=(fim - inicio).days + 1,
        janela_dias=janela,
        fontes=fontes_lista,
        portais=portais_lista,
        simulado=simular,
        execucao_id=execucao_id,
    )

    conn_lock: psycopg.Connection | None = None
    try:
        if not simular and adquirir_lock:
            conn_lock = psycopg.connect(url_banco, autocommit=True, connect_timeout=5)
            adquiriu = bool(
                conn_lock.execute(
                    "SELECT pg_try_advisory_lock(%s)",
                    (CHAVE_BLOQUEIO_COLETA,),
                ).fetchone()[0]
            )
            if not adquiriu:
                conn_lock.close()
                conn_lock = None
                raise ErroColetaEmAndamento("Já existe uma coleta em andamento.")

        if not simular and registrar_execucao and relatorio.execucao_id is None:
            descricao_busca = busca or f"diaria:{','.join(fontes_lista)}"
            if conn_lock is not None:
                relatorio.execucao_id = _registrar_inicio_execucao(
                    conn_lock, inicio, fim, descricao_busca
                )
            else:
                with psycopg.connect(url_banco, autocommit=True, connect_timeout=5) as conn_exec:
                    relatorio.execucao_id = _registrar_inicio_execucao(
                        conn_exec, inicio, fim, descricao_busca
                    )

        # Carrega pedidos pendentes para priorizar na coleta (sem impedir o restante).
        pedidos = _carregar_pedidos_prioritarios(url_banco)
        relatorio.pedidos_priorizados = [tid for tid, _uf, _total in pedidos]
        portais_ordenados = ordenar_portais_por_pedidos(portais_lista, pedidos)
        relatorio.portais = portais_ordenados

        # 1. Executa cada fonte em sequência, tolerando falhas individuais.
        for nome_fonte in fontes_lista:
            res = ResultadoFonte(fonte=nome_fonte)
            logger.info("Iniciando fonte '%s' (%s a %s)...", nome_fonte, inicio, fim)
            try:
                if nome_fonte == "querido_diario":
                    if coletar_qd_territorio_fn is not None and relatorio.pedidos_priorizados:
                        coletar_qd_territorio_fn(
                            relatorio.pedidos_priorizados,
                            inicio,
                            fim,
                            database_url=url_banco,
                            simular=simular,
                            resultado=res,
                        )
                    elif coletar_qd_fn is None and relatorio.pedidos_priorizados:
                        _coletar_qd_por_territorios(
                            relatorio.pedidos_priorizados,
                            inicio,
                            fim,
                            database_url=url_banco,
                            simular=simular,
                            resultado=res,
                        )

                    fn_qd = coletar_qd_fn or querido_diario_nacional.coletar_nacional
                    rel_qd = fn_qd(
                        inicio,
                        fim,
                        simular=simular,
                        database_url=url_banco,
                    )
                    res.novos += rel_qd.novos
                    res.pulados += rel_qd.pulados
                    res.sem_texto += rel_qd.sem_texto
                    res.falhas += rel_qd.falhas
                    res.paginas += rel_qd.paginas_gravadas
                    res.trechos += rel_qd.trechos_gravados
                    res.erros.extend(rel_qd.erros)

                elif nome_fonte == "sigpub":
                    fn_sigpub = coletar_sigpub_fn or sigpub.coletar_portal_sigpub
                    falhas_portais = 0
                    for portal_slug in portais_ordenados:
                        try:
                            rel_sp = fn_sigpub(
                                portal_slug,
                                inicio,
                                fim,
                                simular=simular,
                                database_url=url_banco,
                            )
                            res.novos += rel_sp.diarios_novos
                            res.pulados += rel_sp.diarios_repetidos
                            res.falhas += rel_sp.edicoes_falhas
                            res.paginas += rel_sp.paginas_gravadas
                            res.trechos += rel_sp.trechos_gravados
                            res.erros.extend(rel_sp.erros)
                        except Exception as erro_portal:
                            falhas_portais += 1
                            res.falhas += 1
                            msg = f"portal {portal_slug}: {type(erro_portal).__name__}: {erro_portal}"
                            res.erros.append(msg)
                            logger.warning("Falha no portal SIGPub: %s", msg)
                    if portais_ordenados and falhas_portais == len(portais_ordenados):
                        res.erro_fatal = "todos os portais SIGPub falharam"

                elif nome_fonte == "dom_sc":
                    fn_dom = coletar_dom_sc_fn or dom_sc.coletar_dom_sc
                    rel_dom = fn_dom(
                        inicio,
                        fim,
                        simular=simular,
                        database_url=url_banco,
                    )
                    res.novos += rel_dom.diarios_novos
                    res.pulados += rel_dom.diarios_repetidos
                    res.falhas += rel_dom.falhas
                    res.paginas += rel_dom.paginas_gravadas
                    res.trechos += rel_dom.trechos_gravados
                    res.erros.extend(rel_dom.erros)

                elif nome_fonte == "joao_pessoa":
                    fn_jp = coletar_jp_fn or joao_pessoa.coletar_joao_pessoa
                    rel_jp = fn_jp(
                        inicio,
                        fim,
                        simular=simular,
                        database_url=url_banco,
                    )
                    res.novos += rel_jp.diarios_novos
                    res.pulados += rel_jp.edicoes_puladas + rel_jp.diarios_repetidos
                    res.falhas += rel_jp.edicoes_falhas
                    res.paginas += rel_jp.paginas_gravadas
                    res.trechos += rel_jp.trechos_gravados
                    res.erros.extend(rel_jp.erros)

            except Exception as erro:
                res.falhas += 1
                res.erro_fatal = f"{type(erro).__name__}: {erro}"
                res.erros.append(res.erro_fatal)
                logger.warning("Fonte '%s' falhou: %s", nome_fonte, res.erro_fatal)

            relatorio.resultados_fontes.append(res)

        # 2. Indexação dos trechos pendentes (pula em simulação).
        if not simular and executar_indexacao:
            try:
                fn_indexar = indexar_fn or indexar_pendentes
                with obter_conexao(url_banco, timeout_segundos=5) as conn:
                    relatorio.trechos_indexados = int(fn_indexar(conn))
            except Exception as erro:
                relatorio.erro_indexacao = f"{type(erro).__name__}: {erro}"
                logger.warning("Falha na indexação: %s", relatorio.erro_indexacao)

        # 3. Janela de retenção (em simulação apenas conta o que sairia).
        try:
            fn_limpar = limpar_fn or limpar_diarios_antigos
            with obter_conexao(url_banco, registrar_vetor=False, timeout_segundos=5) as conn:
                relatorio.limpeza = fn_limpar(conn, dias=janela, simular=simular)
        except Exception as erro:
            relatorio.erro_limpeza = f"{type(erro).__name__}: {erro}"
            logger.warning("Falha na limpeza de antigos: %s", relatorio.erro_limpeza)

        # 4. Marca pedidos atendidos (pula em simulação).
        if not simular:
            try:
                fn_pedidos = marcar_pedidos_fn or marcar_pedidos_atendidos
                with obter_conexao(url_banco, registrar_vetor=False, timeout_segundos=5) as conn:
                    relatorio.pedidos_atendidos = list(fn_pedidos(conn))
            except Exception as erro:
                relatorio.erro_pedidos = f"{type(erro).__name__}: {erro}"
                logger.warning("Falha ao marcar pedidos atendidos: %s", relatorio.erro_pedidos)

        # 5. Mede o tamanho atual do banco.
        relatorio.tamanho_banco_bytes, relatorio.tamanho_banco = _obter_tamanho_banco(url_banco)

        if not simular and registrar_execucao and relatorio.execucao_id is not None:
            status_final = "erro" if relatorio.todas_fontes_falharam else "concluida"
            erro_final = (
                "Todas as fontes falharam." if relatorio.todas_fontes_falharam else None
            )
            _registrar_fim_execucao(
                url_banco,
                relatorio.execucao_id,
                status=status_final,
                relatorio=relatorio.para_dict(),
                erro=erro_final,
            )

        return relatorio
    except ErroColetaEmAndamento:
        raise
    except Exception as erro:
        if not simular and registrar_execucao and relatorio.execucao_id is not None:
            _registrar_fim_execucao(
                url_banco,
                relatorio.execucao_id,
                status="erro",
                relatorio=relatorio.para_dict(),
                erro=f"{type(erro).__name__}: {erro}",
            )
        raise
    finally:
        if conn_lock is not None:
            try:
                if not conn_lock.closed and not conn_lock.broken:
                    conn_lock.execute(
                        "SELECT pg_advisory_unlock(%s)",
                        (CHAVE_BLOQUEIO_COLETA,),
                    )
            except (psycopg.Error, OSError):
                logger.warning("Falha ao liberar advisory lock da coleta diária.")
            finally:
                try:
                    conn_lock.close()
                except (psycopg.Error, OSError):
                    pass


def _criar_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Coleta diária unificada: fontes selecionadas -> indexação -> "
            "limpeza pela janela de dias -> marcação de pedidos atendidos."
        )
    )
    parser.add_argument(
        "--dias",
        type=int,
        default=3,
        help="Quantidade de dias recentes para coletar (padrão: 3).",
    )
    parser.add_argument(
        "--fontes",
        default=",".join(FONTES_PADRAO),
        help=(
            "Lista separada por vírgula das fontes a executar "
            f"(padrão: {','.join(FONTES_PADRAO)})."
        ),
    )
    parser.add_argument(
        "--portais",
        default=",".join(PORTAIS_PADRAO),
        help=(
            "Portais SIGPub separados por vírgula "
            f"(padrão: {','.join(PORTAIS_PADRAO)})."
        ),
    )
    parser.add_argument(
        "--simular",
        action="store_true",
        help="Simula coleta e limpeza sem gravar no banco nem indexar.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    args = _criar_parser().parse_args(argv)
    if args.dias < 1:
        print("Erro: --dias deve ser maior ou igual a 1.", file=sys.stderr)
        return 2

    try:
        fontes = _analisar_lista_fontes(args.fontes)
        portais = _analisar_lista_portais(args.portais)
    except ValueError as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 2

    try:
        relatorio = executar_coleta_diaria(
            dias=args.dias,
            fontes=fontes,
            portais=portais,
            simular=args.simular,
        )
    except ErroColetaEmAndamento as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 2

    print(relatorio.formatar())
    return 1 if relatorio.todas_fontes_falharam else 0


if __name__ == "__main__":
    raise SystemExit(main())
