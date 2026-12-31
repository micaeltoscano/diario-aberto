"""Controle de limite de perguntas por IP e teto diário de gasto com LLM."""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import math
import secrets
from datetime import datetime, timedelta

import psycopg
from decimal import Decimal
from fastapi import Request

from app.agente.datas import FUSO_FORTALEZA

logger = logging.getLogger(__name__)

# Namespace fixo de 32 bits para advisory lock de dois inteiros no PostgreSQL
# (espaço separado dos locks de 64 bits usados em migrações e coleta).
NAMESPACE_BLOQUEIO_LIMITE_IP = 815423
JANELA_LIMITE_SEGUNDOS = 3600

# Fallback aleatório apenas para o processo atual caso SAL_IP não esteja configurado.
# Assim, mesmo sem configuração, o IP puro nunca é gravado nem vira hash previsível.
_SAL_EM_MEMORIA = secrets.token_hex(32)
_aviso_sal_emitido = False


def gerar_hash_ip(ip: str, sal: str | None) -> str:
    """Calcula HMAC-SHA256 do IP usando SAL_IP; o endereço original nunca é armazenado."""
    global _aviso_sal_emitido
    sal_efetivo = (sal or "").strip()
    if not sal_efetivo:
        if not _aviso_sal_emitido:
            logger.warning(
                "SAL_IP não configurado; usando sal aleatório temporário em memória. "
                "Em produção/Lambda defina SAL_IP para manter o limite consistente entre instâncias."
            )
            _aviso_sal_emitido = True
        sal_efetivo = _SAL_EM_MEMORIA

    return hmac.new(
        sal_efetivo.encode("utf-8"),
        ip.strip().encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _validar_ip(valor: str) -> str | None:
    candidato = valor.strip()
    if not candidato:
        return None
    try:
        return str(ipaddress.ip_address(candidato))
    except ValueError:
        return None


def _extrair_source_ip_lambda(request: Request) -> str | None:
    """Lê requestContext.http.sourceIp do cabeçalho x-amzn-request-context.

    O AWS Lambda Web Adapter grava esse cabeçalho a partir do evento da Function URL
    (ou HTTP API v2), sobrescrevendo qualquer valor enviado pelo cliente.
    """
    bruto = request.headers.get("x-amzn-request-context")
    if not bruto:
        return None
    try:
        contexto = json.loads(bruto)
    except (ValueError, TypeError):
        return None
    if not isinstance(contexto, dict):
        return None
    http = contexto.get("http")
    if not isinstance(http, dict):
        return None
    origem = http.get("sourceIp")
    if not isinstance(origem, str):
        return None
    return _validar_ip(origem)


def extrair_ip_cliente(request: Request, *, confiar_proxy: bool) -> str:
    """Obtém o IP do cliente sem confiar em cabeçalhos forjados.

    - Se CONFIAR_PROXY=false: ignora cabeçalhos de proxy e usa o IP da conexão direta.
    - Se CONFIAR_PROXY=true:
      1. Usa primeiro x-amzn-request-context -> http.sourceIp (injetado pelo
         AWS Lambda Web Adapter em Function URL / HTTP API v2).
      2. Se ausente, lê o ÚLTIMO IP válido de X-Forwarded-For (o valor colocado
         por um proxy reverso confiável, como ALB ou Lambda Function URL).
    """
    ip_conexao = request.client.host if request.client is not None else "desconhecido"
    if not confiar_proxy:
        return ip_conexao

    ip_lambda = _extrair_source_ip_lambda(request)
    if ip_lambda is not None:
        return ip_lambda

    cabecalhos = request.headers.getlist("x-forwarded-for")
    if not cabecalhos:
        return ip_conexao

    partes = [item for linha in cabecalhos for item in linha.split(",") if item.strip()]
    if not partes:
        return ip_conexao

    # Apenas o último endereço é inserido pelo proxy diretamente à frente da API.
    # Se ele for inválido, não voltamos para valores à esquerda (controlados pelo cliente).
    ip_proxy = _validar_ip(partes[-1])
    if ip_proxy is None:
        return ip_conexao
    return ip_proxy


def limpar_registros_limite_antigos(
    conexao: psycopg.Connection,
    *,
    janela_segundos: int = JANELA_LIMITE_SEGUNDOS,
) -> int:
    """Apaga registros fora da janela de contagem para não acumular hashes antigos."""
    cursor = conexao.execute(
        """
        DELETE FROM uso_limite_ip
        WHERE criado_em < NOW() - make_interval(secs => %s)
        """,
        (janela_segundos,),
    )
    return int(cursor.rowcount or 0)


def _chave_lock_ip(ip_hash: str) -> int:
    # Reduz o hash a um inteiro com sinal de 32 bits para pg_advisory_xact_lock(int4, int4).
    bruto = int.from_bytes(bytes.fromhex(ip_hash[:8]), byteorder="big", signed=False)
    return bruto - (1 << 32) if bruto >= (1 << 31) else bruto


def verificar_limite_ip(
    conexao: psycopg.Connection,
    ip_hash: str,
    *,
    limite_por_hora: int,
    janela_segundos: int = JANELA_LIMITE_SEGUNDOS,
) -> tuple[bool, int]:
    """Verifica e registra uma requisição na janela móvel de 1 hora de forma segura.

    Retorna (permitido, retry_after_segundos).
    Usa advisory lock por transação para evitar corrida entre requisições simultâneas.
    """
    chave_ip = _chave_lock_ip(ip_hash)

    with conexao.transaction():
        conexao.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (NAMESPACE_BLOQUEIO_LIMITE_IP, chave_ip),
        )
        limpar_registros_limite_antigos(conexao, janela_segundos=janela_segundos)

        if limite_por_hora <= 0:
            return False, janela_segundos

        linha = conexao.execute(
            """
            SELECT
                COUNT(*),
                EXTRACT(
                    EPOCH FROM (
                        MIN(criado_em) + make_interval(secs => %s) - NOW()
                    )
                )
            FROM uso_limite_ip
            WHERE ip_hash = %s
              AND criado_em >= NOW() - make_interval(secs => %s)
            """,
            (janela_segundos, ip_hash, janela_segundos),
        ).fetchone()

        total = int(linha[0] or 0)
        segundos_restantes = linha[1]

        if total >= limite_por_hora:
            retry_after = max(1, math.ceil(float(segundos_restantes or janela_segundos)))
            return False, retry_after

        conexao.execute(
            "INSERT INTO uso_limite_ip (ip_hash) VALUES (%s)",
            (ip_hash,),
        )
        return True, 0


def intervalo_dia_fortaleza(
    referencia: datetime | None = None,
) -> tuple[datetime, datetime]:
    """Devolve [início, fim) do dia atual no fuso America/Fortaleza."""
    agora = (
        referencia.astimezone(FUSO_FORTALEZA)
        if referencia is not None
        else datetime.now(FUSO_FORTALEZA)
    )
    inicio = agora.replace(hour=0, minute=0, second=0, microsecond=0)
    fim = inicio + timedelta(days=1)
    return inicio, fim


def somar_gasto_hoje(
    conexao: psycopg.Connection,
    *,
    referencia: datetime | None = None,
) -> Decimal:
    """Soma consultas.custo do dia corrente no fuso America/Fortaleza."""
    inicio_dia, fim_dia = intervalo_dia_fortaleza(referencia)
    valor = conexao.execute(
        """
        SELECT COALESCE(SUM(custo), 0)
        FROM consultas
        WHERE criado_em >= %s AND criado_em < %s
        """,
        (inicio_dia, fim_dia),
    ).fetchone()[0]
    return Decimal(str(valor))


def verificar_teto_diario(
    conexao: psycopg.Connection,
    *,
    teto_usd: float | Decimal,
    referencia: datetime | None = None,
) -> tuple[bool, Decimal]:
    """Retorna (permitido, gasto_hoje) comparando o gasto do dia com o teto em USD."""
    gasto = somar_gasto_hoje(conexao, referencia=referencia)
    teto = Decimal(str(teto_usd))
    return gasto < teto, gasto
