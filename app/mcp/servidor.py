"""Servidor MCP (transporte stdio) com duas ferramentas somente leitura.

Expõe:
- buscar_diarios(pergunta, data_inicio, data_fim, limite)
- perguntar(pergunta)

Reutiliza diretamente app.busca.buscar e app.agente.responder, sem duplicar lógica.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import date
from typing import Any

import psycopg
from mcp import types
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from app.agente import responder
from app.agente.privacidade import ocultar_cpfs
from app.agente.responder import (
    AVISO_NAO_SUBSTITUI,
    ErroLLMComTrechos,
    FuncaoBusca,
)
from app.busca import embeddings
from app.busca.buscar import buscar as buscar_padrao
from app.config import Configuracoes, carregar_configuracoes
from app.db import obter_conexao
from app.llm import LLM, criar_llm

logger = logging.getLogger(__name__)

LIMITE_PADRAO_BUSCA = 5
LIMITE_MAX_BUSCA = 20

ANOTACOES_SOMENTE_LEITURA = types.ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

FabricaConexao = Callable[[str], AbstractContextManager[psycopg.Connection]]


def _conexao_padrao(database_url: str) -> AbstractContextManager[psycopg.Connection]:
    return obter_conexao(database_url, timeout_segundos=5)


def _validar_pergunta(pergunta: str, tamanho_maximo: int) -> str:
    limpa = pergunta.strip()
    if not limpa:
        raise ToolError("A pergunta não pode ficar vazia.")
    if len(limpa) > tamanho_maximo:
        raise ToolError(f"A pergunta excede o limite de {tamanho_maximo} caracteres.")
    return ocultar_cpfs(limpa)


def _converter_data_opcional(valor: str | None, nome_campo: str) -> date | None:
    if valor is None:
        return None
    texto = valor.strip()
    if not texto:
        return None
    try:
        return date.fromisoformat(texto)
    except ValueError as erro:
        raise ToolError(
            f"O campo '{nome_campo}' deve estar no formato AAAA-MM-DD."
        ) from erro


def _validar_limite(limite: int) -> int:
    if limite < 1 or limite > LIMITE_MAX_BUSCA:
        raise ToolError(
            f"O campo 'limite' deve estar entre 1 e {LIMITE_MAX_BUSCA}."
        )
    return limite


def criar_servidor_mcp(
    *,
    obter_config: Callable[[], Configuracoes] = carregar_configuracoes,
    obter_llm_fn: Callable[[Configuracoes], LLM] = criar_llm,
    funcao_busca: FuncaoBusca | None = None,
    fabrica_conexao: FabricaConexao = _conexao_padrao,
) -> MCPServer:
    """Cria o servidor MCP configurado com apenas as duas ferramentas de leitura."""
    servidor = MCPServer(
        name="diario-aberto",
        title="Diário Aberto",
        description=(
            "Consulta somente leitura a diários oficiais municipais brasileiros "
            "com citação de fontes."
        ),
        instructions=(
            "Use buscar_diarios para localizar trechos diretamente e perguntar "
            "para obter uma resposta resumida com fontes verificadas. "
            "As respostas não substituem a leitura do diário oficial."
        ),
        log_level="WARNING",
    )

    @servidor.tool(
        name="buscar_diarios",
        title="Buscar trechos em diários oficiais",
        description=(
            "Busca somente leitura nos trechos indexados de diários oficiais. "
            "Aceita filtros opcionais de data no formato AAAA-MM-DD."
        ),
        annotations=ANOTACOES_SOMENTE_LEITURA,
    )
    def buscar_diarios(
        pergunta: str,
        data_inicio: str | None = None,
        data_fim: str | None = None,
        limite: int = LIMITE_PADRAO_BUSCA,
    ) -> dict[str, Any]:
        """Localiza trechos relevantes nos diários oficiais e oculta CPFs."""
        config = obter_config()
        pergunta_limpa = _validar_pergunta(pergunta, config.TAMANHO_MAX_PERGUNTA)
        inicio = _converter_data_opcional(data_inicio, "data_inicio")
        fim = _converter_data_opcional(data_fim, "data_fim")
        if inicio is not None and fim is not None and inicio > fim:
            raise ToolError("O campo 'data_inicio' não pode ser posterior a 'data_fim'.")
        limite_validado = _validar_limite(limite)

        buscador = funcao_busca if funcao_busca is not None else buscar_padrao

        try:
            with fabrica_conexao(config.DATABASE_URL) as conexao:
                trechos = buscador(
                    conexao,
                    pergunta_limpa,
                    data_inicio=inicio,
                    data_fim=fim,
                    limite=limite_validado,
                )
        except ToolError:
            raise
        except embeddings.ErroAcessoModelo as erro:
            logger.warning("Modelo de embeddings indisponível: %s", erro.__class__.__name__)
            raise ToolError("O modelo de busca está indisponível no momento.") from erro
        except (psycopg.Error, OSError) as erro:
            logger.warning("Falha de banco em buscar_diarios: %s", erro.__class__.__name__)
            raise ToolError("O banco de dados está indisponível no momento.") from erro
        except ValueError as erro:
            logger.warning("Entrada inválida em buscar_diarios: %s", erro.__class__.__name__)
            raise ToolError("Parâmetros inválidos para busca nos diários.") from erro
        except Exception as erro:
            logger.warning("Erro inesperado em buscar_diarios: %s", erro.__class__.__name__)
            raise ToolError("Não foi possível consultar os diários no momento.") from erro

        resultados = [
            {
                "municipio": trecho.municipio,
                "data": trecho.data.isoformat(),
                "pagina": trecho.pagina,
                "link": trecho.link,
                "similaridade": round(float(trecho.similaridade), 4),
                "trecho": ocultar_cpfs(trecho.texto),
            }
            for trecho in trechos
        ]
        return {
            "total": len(resultados),
            "resultados": resultados,
            "aviso": AVISO_NAO_SUBSTITUI,
        }

    @servidor.tool(
        name="perguntar",
        title="Perguntar sobre diários oficiais",
        description=(
            "Responde uma pergunta sobre diários oficiais usando o mesmo serviço "
            "da API (POST /perguntas), devolvendo resposta e fontes verificadas."
        ),
        annotations=ANOTACOES_SOMENTE_LEITURA,
    )
    def perguntar(pergunta: str) -> dict[str, Any]:
        """Responde uma pergunta com citações verificadas ou informa que não encontrou."""
        config = obter_config()
        pergunta_limpa = _validar_pergunta(pergunta, config.TAMANHO_MAX_PERGUNTA)

        try:
            llm = obter_llm_fn(config)
        except ValueError as erro:
            logger.warning("Configuração inválida de LLM_PROVEDOR: %s", erro.__class__.__name__)
            raise ToolError("Provedor de LLM configurado de forma inválida.") from erro

        modo = getattr(config, "agente_modo", None) or os.environ.get("AGENTE_MODO", "assistido")

        try:
            with fabrica_conexao(config.DATABASE_URL) as conexao:
                resultado = responder(
                    conexao,
                    pergunta_limpa,
                    llm=llm,
                    limiar_similaridade=config.LIMIAR_SIMILARIDADE,
                    modo=modo,
                    funcao_busca=funcao_busca,
                )
        except ErroLLMComTrechos as erro:
            logger.warning("LLM indisponível em perguntar.")
            return {
                "encontrou": False,
                "erro": "llm_indisponivel",
                "mensagem": (
                    "O serviço de linguagem está indisponível no momento. "
                    "Abaixo estão os trechos encontrados, sem resumo."
                ),
                "trechos": [t.model_dump(mode="json") for t in erro.trechos],
                "aviso": AVISO_NAO_SUBSTITUI,
            }
        except ValueError as erro:
            logger.warning("Configuração inválida de AGENTE_MODO: %s", erro.__class__.__name__)
            raise ToolError("Modo do agente configurado de forma inválida.") from erro
        except ToolError:
            raise
        except (psycopg.Error, OSError) as erro:
            logger.warning("Falha de banco em perguntar: %s", erro.__class__.__name__)
            raise ToolError("O banco de dados está indisponível no momento.") from erro
        except Exception as erro:
            logger.warning("Erro inesperado em perguntar: %s", erro.__class__.__name__)
            raise ToolError("Não foi possível responder à pergunta no momento.") from erro

        return resultado.model_dump(mode="json")

    return servidor


def executar_stdio() -> None:
    """Inicia o servidor MCP no transporte stdio."""
    logging.basicConfig(level=logging.WARNING)
    servidor = criar_servidor_mcp()
    servidor.run(transport="stdio")


if __name__ == "__main__":
    executar_stdio()
