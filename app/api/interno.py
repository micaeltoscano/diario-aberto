"""Rotas internas protegidas por token Bearer para o fluxo de alertas com n8n."""

from __future__ import annotations

import hmac
import json
import logging
import threading
from collections.abc import Callable
from datetime import date, timedelta
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Body, Depends, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.agente.datas import hoje_fortaleza
from app.alertas.gerar import (
    AlertaPendente,
    gerar_alertas,
    listar_alertas_pendentes,
    marcar_alerta_enviado,
)
from app.busca.indexar import indexar_pendentes
from app.coleta.diaria import (
    CHAVE_BLOQUEIO_COLETA,
    FONTES_PADRAO,
    FONTES_VALIDAS,
    PORTAIS_PADRAO,
    RelatorioDiaria,
    executar_coleta_diaria,
)
from app.coleta.fontes import sigpub
from app.config import Configuracoes, carregar_configuracoes
from app.db import obter_conexao
from app.llm import LLM, criar_llm

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/interno", tags=["interno"])

FuncaoColetaDiaria = Callable[..., RelatorioDiaria]
FuncaoIndexar = Callable[..., int]
FuncaoGerarEmbedding = Callable[[str], list[float]]


class PedidoColeta(BaseModel):
    """Parâmetros opcionais de POST /interno/coletas."""

    dias: int = Field(default=7, ge=1, le=90)
    busca: str | None = None
    fontes: list[str] | None = None
    portais: list[str] | None = None


class RespostaAlertasPendentes(BaseModel):
    """Lista de alertas aguardando envio pelo n8n."""

    total: int
    alertas: list[AlertaPendente]


def obter_configuracoes_internas() -> Configuracoes:
    return carregar_configuracoes()


def obter_llm_interno(
    config: Annotated[Configuracoes, Depends(obter_configuracoes_internas)],
) -> LLM:
    return criar_llm(config)


def obter_funcao_coleta_diaria() -> FuncaoColetaDiaria:
    return executar_coleta_diaria


def obter_funcao_indexar() -> FuncaoIndexar:
    return indexar_pendentes


def obter_funcao_gerar_embedding() -> FuncaoGerarEmbedding | None:
    """Retorna None para usar embeddings.gerar_pergunta (pode ser sobrescrito em testes)."""
    return None


def _extrair_token_bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    partes = authorization.split(" ", 1)
    if len(partes) != 2 or partes[0].lower() != "bearer":
        return None
    token = partes[1].strip()
    if not token or any(ch.isspace() for ch in token):
        return None
    return token


def exigir_token_interno(
    config: Annotated[Configuracoes, Depends(obter_configuracoes_internas)],
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    """Valida Authorization: Bearer <TOKEN_INTERNO> com comparação em tempo constante.

    Sem TOKEN_INTERNO configurado, mantém todas as rotas /interno/* fechadas (503).
    O valor do token nunca é escrito em log nem devolvido na resposta.
    """
    segredo = getattr(config, "token_interno", None)
    esperado = segredo.get_secret_value().strip() if segredo is not None else ""
    if not esperado:
        raise HTTPException(
            status_code=503,
            detail={
                "erro": "token_nao_configurado",
                "mensagem": "Rotas internas desabilitadas: TOKEN_INTERNO não está configurado.",
            },
        )

    recebido = _extrair_token_bearer(authorization)
    if recebido is None or not hmac.compare_digest(
        recebido.encode("utf-8"),
        esperado.encode("utf-8"),
    ):
        raise HTTPException(
            status_code=401,
            detail={
                "erro": "nao_autorizado",
                "mensagem": "Token de autorização ausente ou inválido.",
            },
        )


def _registrar_erro_execucao(database_url: str, execucao_id: int, mensagem: str) -> None:
    try:
        with obter_conexao(database_url, registrar_vetor=False, timeout_segundos=5) as conn:
            conn.execute(
                """
                UPDATE execucoes_coleta
                SET status = 'erro',
                    erro = %s,
                    finalizado_em = NOW()
                WHERE id = %s
                """,
                (mensagem, execucao_id),
            )
            conn.commit()
    except (psycopg.Error, OSError) as erro_db:
        logger.warning(
            "Falha ao registrar erro da execução %s: %s",
            execucao_id,
            erro_db.__class__.__name__,
        )


def _executar_pipeline_coleta(
    *,
    execucao_id: int,
    conn_lock: psycopg.Connection,
    database_url: str,
    data_inicio: date,
    data_fim: date,
    dias: int,
    busca: str | None,
    fontes: list[str],
    portais: list[str],
    limiar_alertas: float,
    llm: LLM,
    coleta_diaria_fn: FuncaoColetaDiaria,
    indexar_fn: FuncaoIndexar,
    gerar_embedding_fn: FuncaoGerarEmbedding | None,
) -> None:
    try:
        relatorio_diaria = coleta_diaria_fn(
            dias=dias,
            data_inicio=data_inicio,
            data_fim=data_fim,
            fontes=fontes,
            portais=portais,
            busca=busca,
            database_url=database_url,
            adquirir_lock=False,
            registrar_execucao=False,
            execucao_id=execucao_id,
            indexar_fn=indexar_fn,
        )

        if relatorio_diaria.todas_fontes_falharam:
            _registrar_erro_execucao(
                database_url,
                execucao_id,
                "Todas as fontes da coleta diária falharam.",
            )
            return

        with obter_conexao(database_url, timeout_segundos=5) as conn:
            relatorio_alertas = gerar_alertas(
                conn,
                llm=llm,
                limiar_similaridade=limiar_alertas,
                gerar_embedding=gerar_embedding_fn,
            )

            relatorio_final = {
                "coleta": relatorio_diaria.para_dict(),
                "trechos_indexados": relatorio_diaria.trechos_indexados,
                "alertas": relatorio_alertas.para_dict(),
            }

            conn.execute(
                """
                UPDATE execucoes_coleta
                SET status = 'concluida',
                    relatorio = %s::jsonb,
                    finalizado_em = NOW()
                WHERE id = %s
                """,
                (json.dumps(relatorio_final, ensure_ascii=False), execucao_id),
            )
            conn.commit()
    except Exception as erro:
        logger.warning(
            "Execução de coleta %s falhou: %s",
            execucao_id,
            erro.__class__.__name__,
        )
        _registrar_erro_execucao(database_url, execucao_id, erro.__class__.__name__)
    finally:
        try:
            if not conn_lock.closed and not conn_lock.broken:
                conn_lock.execute(
                    "SELECT pg_advisory_unlock(%s)",
                    (CHAVE_BLOQUEIO_COLETA,),
                )
        except (psycopg.Error, OSError):
            logger.warning("Falha ao liberar advisory lock da coleta.")
        finally:
            try:
                conn_lock.close()
            except (psycopg.Error, OSError):
                pass


@router.post("/coletas", status_code=202, dependencies=[Depends(exigir_token_interno)])
def iniciar_coleta(
    config: Annotated[Configuracoes, Depends(obter_configuracoes_internas)],
    llm: Annotated[LLM, Depends(obter_llm_interno)],
    coleta_diaria_fn: Annotated[FuncaoColetaDiaria, Depends(obter_funcao_coleta_diaria)],
    indexar_fn: Annotated[FuncaoIndexar, Depends(obter_funcao_indexar)],
    gerar_embedding_fn: Annotated[
        FuncaoGerarEmbedding | None, Depends(obter_funcao_gerar_embedding)
    ],
    pedido: PedidoColeta = Body(default_factory=PedidoColeta),
) -> JSONResponse:
    """Inicia em segundo plano a coleta diária unificada, limpeza, pedidos e alertas."""
    fontes = list(pedido.fontes) if pedido.fontes else list(FONTES_PADRAO)
    portais = list(pedido.portais) if pedido.portais else list(PORTAIS_PADRAO)
    fontes_limpas = [f.strip().lower() for f in fontes if f.strip()]
    portais_limpos = [p.strip().lower() for p in portais if p.strip()]
    fontes_invalidas = [f for f in fontes_limpas if f not in FONTES_VALIDAS]
    if not fontes_limpas or fontes_invalidas:
        raise HTTPException(
            status_code=422,
            detail={
                "erro": "fontes_invalidas",
                "mensagem": f"Fontes inválidas: {', '.join(fontes_invalidas) or 'lista vazia'}.",
            },
        )
    portais_invalidos = [p for p in portais_limpos if p not in sigpub.PORTAIS_SIGPUB]
    if not portais_limpos or portais_invalidos:
        raise HTTPException(
            status_code=422,
            detail={
                "erro": "portais_invalidos",
                "mensagem": f"Portais SIGPub inválidos: {', '.join(portais_invalidos) or 'lista vazia'}.",
            },
        )

    data_fim = hoje_fortaleza()
    data_inicio = data_fim - timedelta(days=pedido.dias - 1)
    limiar_alertas = float(
        getattr(config, "ALERTAS_LIMIAR_SIMILARIDADE", config.LIMIAR_SIMILARIDADE)
    )

    try:
        conn_lock = psycopg.connect(
            config.DATABASE_URL,
            autocommit=True,
            connect_timeout=5,
        )
    except (psycopg.Error, OSError) as erro:
        logger.warning("Falha ao conectar para iniciar coleta: %s", erro.__class__.__name__)
        return JSONResponse(
            status_code=503,
            content={"erro": "banco_indisponivel", "mensagem": "Banco de dados indisponível."},
        )

    try:
        adquiriu = bool(
            conn_lock.execute(
                "SELECT pg_try_advisory_lock(%s)",
                (CHAVE_BLOQUEIO_COLETA,),
            ).fetchone()[0]
        )
    except (psycopg.Error, OSError) as erro:
        conn_lock.close()
        logger.warning("Falha ao obter advisory lock: %s", erro.__class__.__name__)
        return JSONResponse(
            status_code=503,
            content={"erro": "banco_indisponivel", "mensagem": "Banco de dados indisponível."},
        )

    if not adquiriu:
        conn_lock.close()
        return JSONResponse(
            status_code=409,
            content={
                "erro": "coleta_em_andamento",
                "mensagem": "Já existe uma coleta em andamento.",
            },
        )

    busca_registro = pedido.busca or f"diaria:{','.join(fontes_limpas)}"
    try:
        linha = conn_lock.execute(
            """
            INSERT INTO execucoes_coleta (status, data_inicio, data_fim, busca)
            VALUES ('em_andamento', %s, %s, %s)
            RETURNING id, iniciado_em
            """,
            (data_inicio, data_fim, busca_registro),
        ).fetchone()
        execucao_id = int(linha[0])
        iniciado_em = linha[1]
    except Exception:
        try:
            if not conn_lock.closed and not conn_lock.broken:
                conn_lock.execute(
                    "SELECT pg_advisory_unlock(%s)",
                    (CHAVE_BLOQUEIO_COLETA,),
                )
        finally:
            conn_lock.close()
        raise

    thread = threading.Thread(
        target=_executar_pipeline_coleta,
        kwargs={
            "execucao_id": execucao_id,
            "conn_lock": conn_lock,
            "database_url": config.DATABASE_URL,
            "data_inicio": data_inicio,
            "data_fim": data_fim,
            "dias": pedido.dias,
            "busca": pedido.busca,
            "fontes": fontes_limpas,
            "portais": portais_limpos,
            "limiar_alertas": limiar_alertas,
            "llm": llm,
            "coleta_diaria_fn": coleta_diaria_fn,
            "indexar_fn": indexar_fn,
            "gerar_embedding_fn": gerar_embedding_fn,
        },
        daemon=True,
        name=f"coleta-{execucao_id}",
    )
    thread.start()

    return JSONResponse(
        status_code=202,
        content={
            "id": execucao_id,
            "status": "em_andamento",
            "data_inicio": data_inicio.isoformat(),
            "data_fim": data_fim.isoformat(),
            "iniciado_em": iniciado_em.isoformat(),
        },
    )


@router.get("/coletas/{execucao_id}", dependencies=[Depends(exigir_token_interno)])
def consultar_coleta(
    execucao_id: int,
    config: Annotated[Configuracoes, Depends(obter_configuracoes_internas)],
) -> JSONResponse:
    """Consulta a situação de uma execução iniciada por POST /interno/coletas."""
    try:
        with obter_conexao(config.DATABASE_URL, registrar_vetor=False, timeout_segundos=5) as conn:
            linha = conn.execute(
                """
                SELECT id, status, data_inicio, data_fim, busca, relatorio, erro,
                       iniciado_em, finalizado_em
                FROM execucoes_coleta
                WHERE id = %s
                """,
                (execucao_id,),
            ).fetchone()
    except (psycopg.Error, OSError) as erro:
        logger.warning("Falha ao consultar execução %s: %s", execucao_id, erro.__class__.__name__)
        return JSONResponse(
            status_code=503,
            content={"erro": "banco_indisponivel", "mensagem": "Banco de dados indisponível."},
        )

    if linha is None:
        return JSONResponse(
            status_code=404,
            content={"erro": "nao_encontrado", "mensagem": "Execução de coleta não encontrada."},
        )

    return JSONResponse(
        status_code=200,
        content={
            "id": int(linha[0]),
            "status": str(linha[1]),
            "data_inicio": linha[2].isoformat(),
            "data_fim": linha[3].isoformat(),
            "busca": linha[4],
            "relatorio": linha[5],
            "erro": linha[6],
            "iniciado_em": linha[7].isoformat(),
            "finalizado_em": linha[8].isoformat() if linha[8] is not None else None,
        },
    )


@router.get(
    "/alertas/pendentes",
    response_model=RespostaAlertasPendentes,
    dependencies=[Depends(exigir_token_interno)],
)
def obter_alertas_pendentes(
    config: Annotated[Configuracoes, Depends(obter_configuracoes_internas)],
) -> RespostaAlertasPendentes | JSONResponse:
    """Lista alertas com situação 'pendente' prontos para envio por e-mail."""
    try:
        with obter_conexao(config.DATABASE_URL, registrar_vetor=False, timeout_segundos=5) as conn:
            alertas = listar_alertas_pendentes(conn)
    except (psycopg.Error, OSError) as erro:
        logger.warning("Falha ao listar alertas pendentes: %s", erro.__class__.__name__)
        return JSONResponse(
            status_code=503,
            content={"erro": "banco_indisponivel", "mensagem": "Banco de dados indisponível."},
        )

    return RespostaAlertasPendentes(total=len(alertas), alertas=alertas)


@router.post("/alertas/{alerta_id}/enviado", dependencies=[Depends(exigir_token_interno)])
def confirmar_alerta_enviado(
    alerta_id: int,
    config: Annotated[Configuracoes, Depends(obter_configuracoes_internas)],
) -> JSONResponse:
    """Marca um alerta como enviado de forma idempotente."""
    try:
        with obter_conexao(config.DATABASE_URL, registrar_vetor=False, timeout_segundos=5) as conn:
            estado, enviado_em = marcar_alerta_enviado(conn, alerta_id)
    except (psycopg.Error, OSError) as erro:
        logger.warning("Falha ao marcar alerta %s como enviado: %s", alerta_id, erro.__class__.__name__)
        return JSONResponse(
            status_code=503,
            content={"erro": "banco_indisponivel", "mensagem": "Banco de dados indisponível."},
        )

    if estado == "nao_encontrado":
        return JSONResponse(
            status_code=404,
            content={"erro": "nao_encontrado", "mensagem": "Alerta não encontrado."},
        )
    if estado == "descartado":
        return JSONResponse(
            status_code=409,
            content={
                "erro": "alerta_descartado",
                "mensagem": "Alerta descartado não pode ser marcado como enviado.",
            },
        )

    return JSONResponse(
        status_code=200,
        content={
            "id": alerta_id,
            "situacao": "enviado",
            "enviado_em": enviado_em.isoformat() if enviado_em is not None else None,
            "ja_enviado": estado == "ja_enviado",
        },
    )
