"""API HTTP do Diário Aberto."""

import logging
import os
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import psycopg
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.agente.municipio import validar_codigo_ibge, validar_uf
from app.agente.responder import (
    AVISO_NAO_SUBSTITUI,
    ErroLLMComTrechos,
    FuncaoBusca,
    ResultadoPergunta,
)
from app.api.interno import router as router_interno
from app.api.limites import (
    extrair_ip_cliente,
    gerar_hash_ip,
    verificar_limite_ip,
    verificar_teto_diario,
)
from app.config import Configuracoes, carregar_configuracoes
from app.db import obter_conexao
from app.llm import LLM, criar_llm
from app.llm.base import SemIA

logger = logging.getLogger(__name__)

# CORS liberado apenas nas duas rotas públicas usadas pela tela web, sem credenciais.
# Rotas /interno/* nunca recebem cabeçalhos CORS.
ROTAS_CORS_PUBLICAS: dict[str, tuple[str, ...]] = {
    "/saude": ("GET", "OPTIONS"),
    "/aquecer": ("GET", "OPTIONS"),
    "/perguntas": ("POST", "OPTIONS"),
}
CABECALHOS_CORS_PERMITIDOS = frozenset({"content-type"})
CABECALHOS_CORS_EXPOSTOS = "Retry-After"


def _listar_origens_cors(valor: str) -> frozenset[str]:
    """Converte CORS_ORIGENS (lista separada por vírgula) em conjunto de origens limpas."""
    return frozenset(
        item.strip().rstrip("/") for item in valor.split(",") if item.strip().rstrip("/")
    )


def _adicionar_vary(headers: MutableHeaders, *valores: str) -> None:
    atuais = [
        item.strip()
        for linha in headers.getlist("vary")
        for item in linha.split(",")
        if item.strip()
    ]
    existentes = {item.lower() for item in atuais}
    for valor in valores:
        if valor.lower() not in existentes:
            atuais.append(valor)
            existentes.add(valor.lower())
    if atuais:
        headers["Vary"] = ", ".join(atuais)


class _MiddlewareCORS:
    """Aplica CORS somente em GET /saude, GET /aquecer e POST /perguntas, expondo Retry-After.

    Feito explicitamente (em vez de CORSMiddleware global) para:
    - manter /interno/* totalmente sem CORS;
    - não enviar nenhum cabeçalho Access-Control-* para origens fora da lista;
    - ler CORS_ORIGENS da configuração atual sem duplicar cabeçalhos.
    """

    def __init__(self, asgi_app: ASGIApp) -> None:
        self.asgi_app = asgi_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.asgi_app(scope, receive, send)
            return

        metodos_permitidos = ROTAS_CORS_PUBLICAS.get(scope.get("path", ""))
        if metodos_permitidos is None:
            await self.asgi_app(scope, receive, send)
            return

        cabecalhos = Headers(scope=scope)
        origem = cabecalhos.get("origin")
        if not origem:
            await self.asgi_app(scope, receive, send)
            return

        origens_permitidas = _listar_origens_cors(obter_configuracoes().CORS_ORIGENS)
        metodo = scope.get("method", "").upper()
        metodo_preflight = cabecalhos.get("access-control-request-method")

        if metodo == "OPTIONS" and metodo_preflight is not None:
            resposta = self._responder_preflight(
                origem=origem,
                metodo_pedido=metodo_preflight.strip().upper(),
                cabecalhos_pedidos=cabecalhos.get("access-control-request-headers"),
                origens_permitidas=origens_permitidas,
                metodos_permitidos=metodos_permitidos,
            )
            await resposta(scope, receive, send)
            return

        permitir_resposta = (
            origem in origens_permitidas
            and metodo in metodos_permitidos
            and metodo != "OPTIONS"
        )

        async def _enviar_com_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                resp_headers = MutableHeaders(scope=message)
                _adicionar_vary(resp_headers, "Origin")
                if permitir_resposta:
                    resp_headers["Access-Control-Allow-Origin"] = origem
                    resp_headers["Access-Control-Expose-Headers"] = CABECALHOS_CORS_EXPOSTOS
            await send(message)

        await self.asgi_app(scope, receive, _enviar_com_cors)

    @staticmethod
    def _responder_preflight(
        *,
        origem: str,
        metodo_pedido: str,
        cabecalhos_pedidos: str | None,
        origens_permitidas: frozenset[str],
        metodos_permitidos: tuple[str, ...],
    ) -> PlainTextResponse:
        if origem not in origens_permitidas:
            return PlainTextResponse(
                "Origem não permitida pelo CORS.",
                status_code=403,
                headers={"Vary": "Origin"},
            )

        if metodo_pedido not in metodos_permitidos or metodo_pedido == "OPTIONS":
            return PlainTextResponse(
                "Método não permitido pelo CORS.",
                status_code=405,
                headers={"Vary": "Origin, Access-Control-Request-Method"},
            )

        if cabecalhos_pedidos:
            for item in cabecalhos_pedidos.split(","):
                nome = item.strip().lower()
                if nome and nome not in CABECALHOS_CORS_PERMITIDOS:
                    return PlainTextResponse(
                        "Cabeçalho não permitido pelo CORS.",
                        status_code=403,
                        headers={
                            "Vary": "Origin, Access-Control-Request-Method, Access-Control-Request-Headers"
                        },
                    )

        return PlainTextResponse(
            "",
            status_code=204,
            headers={
                "Access-Control-Allow-Origin": origem,
                "Access-Control-Allow-Methods": ", ".join(metodos_permitidos),
                "Access-Control-Allow-Headers": "Content-Type",
                "Access-Control-Expose-Headers": CABECALHOS_CORS_EXPOSTOS,
                "Access-Control-Max-Age": "600",
                "Vary": "Origin, Access-Control-Request-Method, Access-Control-Request-Headers",
            },
        )


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Valida a configuração do LLM na subida para falhar cedo em produção."""
    config = obter_configuracoes()
    try:
        criar_llm(config)
    except ValueError as erro:
        logger.error("Configuração inválida do LLM na subida da API: %s", erro)
        raise
    if os.environ.get("EMBEDDINGS_ONNX_DIR"):
        # Começa a carregar o modelo já na subida, sem atrasar a abertura da porta.
        threading.Thread(target=_carregar_na_subida, daemon=True).start()
    yield


def _carregar_na_subida() -> None:
    """Deixa prontos o modelo, o LangGraph e o cliente do Bedrock, sem fazer nenhuma chamada."""
    try:
        threading.Thread(target=_aquecer_modelo_embeddings, daemon=True).start()
        import langgraph.graph  # noqa: F401

        llm = criar_llm(obter_configuracoes())
        if hasattr(llm, "_obter_cliente"):
            llm._obter_cliente()
    except Exception as erro:  # noqa: BLE001 — a primeira pergunta tenta de novo
        logger.warning("Preparo na subida falhou (%s)", erro.__class__.__name__)


app = FastAPI(
    title="Diário Aberto",
    description="Consulta a diários oficiais municipais com citação de fontes.",
    version="0.1.0",
    lifespan=_lifespan,
)
app.add_middleware(_MiddlewareCORS)
app.include_router(router_interno)


class PedidoPergunta(BaseModel):
    """Corpo esperado em POST /perguntas."""

    pergunta: str
    municipio: str | None = None
    uf: str | None = None
    passos: bool = False


class _ErroConfiguracaoLLM(ValueError):
    """Indica LLM_PROVEDOR inválido na configuração."""


def obter_configuracoes() -> Configuracoes:
    return carregar_configuracoes()


def obter_llm(
    config: Annotated[Configuracoes, Depends(obter_configuracoes)],
) -> LLM:
    try:
        return criar_llm(config)
    except ValueError as erro:
        raise _ErroConfiguracaoLLM(str(erro)) from erro


@app.exception_handler(_ErroConfiguracaoLLM)
def _tratar_configuracao_llm_invalida(_request: object, _erro: _ErroConfiguracaoLLM) -> JSONResponse:
    logger.warning("Configuração inválida para LLM_PROVEDOR.")
    return JSONResponse(
        status_code=503,
        content={
            "erro": "llm_mal_configurado",
            "mensagem": "Provedor de LLM configurado de forma inválida.",
            "aviso": AVISO_NAO_SUBSTITUI,
        },
    )


def obter_funcao_busca() -> FuncaoBusca | None:
    """Retorna None para usar a busca padrão em app.busca.buscar (pode ser sobrescrito em testes)."""
    return None


@app.get("/saude")
def verificar_saude() -> JSONResponse:
    """Verifica se a API está no ar e se consegue consultar o banco de dados."""
    try:
        with obter_conexao(registrar_vetor=False, timeout_segundos=3) as conexao:
            conexao.execute("SELECT 1").fetchone()
    except (psycopg.Error, OSError) as erro:
        logger.warning("Falha ao verificar conexão com o banco: %s", erro.__class__.__name__)
        return JSONResponse(
            status_code=503,
            content={"status": "erro", "banco": "indisponivel"},
        )

    return JSONResponse(
        status_code=200,
        content={"status": "ok", "banco": "ok"},
    )


def _aquecer_modelo_embeddings() -> None:
    """Carrega o modelo de embeddings e gera um vetor curto, sem chamar o LLM."""
    from app.busca import embeddings

    embeddings.gerar_pergunta("aquecimento")


@app.get("/aquecer")
def aquecer() -> JSONResponse:
    """Acorda o servidor carregando o modelo de embeddings.

    A tela chama esta rota ao abrir e um agendamento chama a cada poucos minutos. Não abre o
    banco (para o Neon poder dormir), não chama o LLM, não grava nada e não conta no limite por IP.
    """
    inicio = time.monotonic()
    try:
        _aquecer_modelo_embeddings()
    except Exception as erro:  # noqa: BLE001 — o aquecimento nunca derruba a API
        logger.warning("Aquecimento: falha ao carregar o modelo (%s)", erro.__class__.__name__)
        return JSONResponse(status_code=503, content={"status": "erro", "modelo": "indisponivel"})

    return JSONResponse(
        status_code=200,
        content={
            "status": "ok",
            "modelo": "carregado",
            "tempo_ms": int((time.monotonic() - inicio) * 1000),
        },
    )


@app.post("/perguntas", response_model=ResultadoPergunta)
def fazer_pergunta(
    request: Request,
    pedido: PedidoPergunta,
    config: Annotated[Configuracoes, Depends(obter_configuracoes)],
    llm: Annotated[LLM, Depends(obter_llm)],
    funcao_busca: Annotated[FuncaoBusca | None, Depends(obter_funcao_busca)],
) -> ResultadoPergunta | JSONResponse:
    """Responde uma pergunta com base nos trechos do banco e cita fontes verificadas."""
    inicio = time.monotonic()
    pergunta = pedido.pergunta.strip()
    if not pergunta:
        return JSONResponse(
            status_code=422,
            content={"detail": "A pergunta não pode ficar vazia."},
        )

    if len(pergunta) > config.TAMANHO_MAX_PERGUNTA:
        return JSONResponse(
            status_code=422,
            content={
                "detail": (
                    f"A pergunta excede o limite de {config.TAMANHO_MAX_PERGUNTA} caracteres."
                )
            },
        )

    municipio_codigo: str | None = None
    uf_validada: str | None = None
    try:
        if pedido.municipio is not None:
            municipio_codigo = validar_codigo_ibge(pedido.municipio)
        if pedido.uf is not None:
            uf_validada = validar_uf(pedido.uf)
    except ValueError as erro:
        return JSONResponse(status_code=422, content={"detail": str(erro)})

    sal_ip = config.sal_ip.get_secret_value() if config.sal_ip is not None else None
    ip_cliente = extrair_ip_cliente(request, confiar_proxy=config.CONFIAR_PROXY)
    ip_hash = gerar_hash_ip(ip_cliente, sal_ip)

    try:
        with obter_conexao(config.DATABASE_URL, timeout_segundos=5) as conexao:
            # Valida existência do município informado antes de consumir cota do IP.
            if municipio_codigo is not None:
                linha_mun = conexao.execute(
                    "SELECT uf FROM municipios WHERE codigo_ibge = %s",
                    (municipio_codigo,),
                ).fetchone()
                if linha_mun is None:
                    return JSONResponse(
                        status_code=422,
                        content={"detail": "Município não encontrado para o código IBGE informado."},
                    )
                uf_mun = str(linha_mun[0]).strip().upper()
                if uf_validada is not None and uf_mun != uf_validada:
                    return JSONResponse(
                        status_code=422,
                        content={"detail": "O código IBGE informado não pertence à UF informada."},
                    )

            # Verifica o teto diário ANTES de consumir cota do usuário ou chamar o LLM.
            dentro_teto, _gasto_hoje = verificar_teto_diario(
                conexao,
                teto_usd=config.TETO_DIARIO_LLM_USD,
            )
            sem_ia = not dentro_teto and config.AGENTE_MODO == "assistido"
            if sem_ia:
                # Teto atingido: segue sem nenhuma chamada paga, só com busca e listas do código.
                logger.warning("Teto diário de LLM atingido: respondendo sem IA")
                llm = SemIA()
            elif not dentro_teto:
                logger.warning("Pergunta bloqueada por teto diário de LLM: status=503")
                return JSONResponse(
                    status_code=503,
                    content={
                        "erro": "teto_diario_atingido",
                        "mensagem": (
                            "O limite diário de uso do serviço foi atingido. "
                            "Tente novamente amanhã."
                        ),
                        "aviso": AVISO_NAO_SUBSTITUI,
                    },
                )

            permitido, retry_after = verificar_limite_ip(
                conexao,
                ip_hash,
                limite_por_hora=config.LIMITE_PERGUNTAS_POR_IP_HORA,
            )
            if not permitido:
                logger.warning(
                    "Pergunta bloqueada por limite de IP: status=429 retry_after=%d",
                    retry_after,
                )
                return JSONResponse(
                    status_code=429,
                    headers={"Retry-After": str(retry_after)},
                    content={
                        "erro": "limite_perguntas_excedido",
                        "mensagem": (
                            f"Você atingiu o limite de {config.LIMITE_PERGUNTAS_POR_IP_HORA} "
                            f"perguntas por hora. Tente novamente em {retry_after} segundos."
                        ),
                        "retry_after_segundos": retry_after,
                        "aviso": AVISO_NAO_SUBSTITUI,
                    },
                )

            # Importa o pacote para permitir substituir app.agente.responder em testes
            # e manter compatibilidade com o modo configurado em AGENTE_MODO.
            import app.agente as modulo_agente

            kwargs: dict[str, Any] = {
                "llm": llm,
                "limiar_similaridade": config.LIMIAR_SIMILARIDADE,
                "modo": config.AGENTE_MODO,
            }
            if funcao_busca is not None:
                kwargs["funcao_busca"] = funcao_busca
            if municipio_codigo is not None:
                kwargs["municipio"] = municipio_codigo
            if uf_validada is not None:
                kwargs["uf"] = uf_validada

            resultado = modulo_agente.responder(conexao, pergunta, **kwargs)
    except ErroLLMComTrechos as erro:
        tempo_ms = int((time.monotonic() - inicio) * 1000)
        logger.warning(
            "LLM indisponível ao responder pergunta: status=503 modo=%s trechos=%d tempo_ms=%d",
            config.AGENTE_MODO,
            len(erro.trechos),
            tempo_ms,
        )
        return JSONResponse(
            status_code=503,
            content={
                "erro": "llm_indisponivel",
                "mensagem": (
                    "O serviço de linguagem está indisponível no momento. "
                    "Abaixo estão os trechos encontrados, sem resumo."
                ),
                "trechos": [t.model_dump(mode="json") for t in erro.trechos],
                "aviso": AVISO_NAO_SUBSTITUI,
            },
        )
    except (psycopg.Error, OSError) as erro:
        tempo_ms = int((time.monotonic() - inicio) * 1000)
        logger.warning(
            "Falha de banco ao responder pergunta: status=503 erro=%s tempo_ms=%d",
            erro.__class__.__name__,
            tempo_ms,
        )
        return JSONResponse(
            status_code=503,
            content={
                "erro": "banco_indisponivel",
                "mensagem": "O banco de dados está indisponível no momento.",
                "aviso": AVISO_NAO_SUBSTITUI,
            },
        )

    # Log operacional sem texto da pergunta, sem resposta, sem CPF e sem IP puro.
    tempo_ms = int((time.monotonic() - inicio) * 1000)
    logger.info(
        "Pergunta atendida: status=200 modo=%s encontrou=%s fontes=%d tempo_ms=%d",
        config.AGENTE_MODO,
        resultado.encontrou,
        len(resultado.fontes),
        tempo_ms,
    )
    conteudo = resultado.model_dump(mode="json", exclude=None if pedido.passos else {"passos"})
    return JSONResponse(content=conteudo)
