"""Provedor Amazon Nova Lite via AWS Bedrock Runtime (API Converse)."""

import functools
import json
import re
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.llm.base import ErroLLM, RespostaLLM

T = TypeVar("T", bound=BaseModel)

MODELO_NOVA_LITE_PADRAO = "amazon.nova-lite-v1:0"
_NOME_FERRAMENTA_JSON = "responder_estruturado"

# Valores de referência consultados em dezembro de 2026 (site de terceiros).
# Confirme a tabela oficial da AWS e a região antes de depender desta estimativa.
_PRECO_NOVA_LITE_ENTRADA_POR_MILHAO = 0.06
_PRECO_NOVA_LITE_SAIDA_POR_MILHAO = 0.24

_PADRAO_BLOCO_JSON = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def calcular_custo_estimado(
    modelo: str,
    tokens_entrada: int,
    tokens_saida: int,
) -> float | None:
    """Calcula custo estimado em USD para Amazon Nova Lite; retorna None para outros modelos."""
    if "nova-lite" not in modelo.lower():
        return None
    custo_entrada = (tokens_entrada / 1_000_000) * _PRECO_NOVA_LITE_ENTRADA_POR_MILHAO
    custo_saida = (tokens_saida / 1_000_000) * _PRECO_NOVA_LITE_SAIDA_POR_MILHAO
    return round(custo_entrada + custo_saida, 6)


@functools.lru_cache(maxsize=2)
def _criar_cliente(regiao: str | None, timeout_segundos: int) -> Any:
    """Um cliente por processo: criar custa centenas de ms e a conexão é reaproveitada."""
    try:
        import boto3
        from botocore.config import Config
    except ImportError as erro:
        raise ErroLLM(
            "O pacote boto3 não está instalado. Instale-o para usar o provedor Bedrock."
        ) from erro

    kwargs: dict[str, Any] = {
        "config": Config(
            connect_timeout=5,
            read_timeout=timeout_segundos,
            retries={"max_attempts": 2},
        )
    }
    if regiao:
        kwargs["region_name"] = regiao

    # Sem chaves no código: boto3 resolve credenciais pela cadeia padrão da AWS
    # (variáveis AWS_*, perfil local ou função IAM no servidor).
    return boto3.client("bedrock-runtime", **kwargs)


# Sem teto, o modelo às vezes repete itens sem parar e leva 20 segundos para falhar.
MAXIMO_TOKENS_SAIDA = 1000


class LLMBedrock:
    """Chama Amazon Nova Lite via boto3 Converse usando apenas a cadeia padrão da AWS."""

    def __init__(
        self,
        modelo: str = MODELO_NOVA_LITE_PADRAO,
        *,
        regiao: str | None = None,
        timeout_segundos: int = 30,
        cliente: Any | None = None,
    ) -> None:
        self.modelo = modelo
        self._regiao = regiao
        self._timeout_segundos = timeout_segundos
        # Permite injetar um cliente falso nos testes sem importar boto3 nem tocar na AWS.
        self._cliente = cliente

    def _obter_cliente(self) -> Any:
        if self._cliente is not None:
            return self._cliente

        self._cliente = _criar_cliente(self._regiao, self._timeout_segundos)
        return self._cliente

    def gerar_json(
        self,
        sistema: str,
        usuario: str,
        esquema: type[T],
    ) -> RespostaLLM[T]:
        cliente = self._obter_cliente()

        parametros = {
            "modelId": self.modelo,
            "system": [{"text": sistema}],
            "messages": [{"role": "user", "content": [{"text": usuario}]}],
            "inferenceConfig": {"temperature": 0, "maxTokens": MAXIMO_TOKENS_SAIDA},
            "toolConfig": {
                "tools": [
                    {
                        "toolSpec": {
                            "name": _NOME_FERRAMENTA_JSON,
                            "description": (
                                "Devolve a resposta final estritamente no formato JSON solicitado."
                            ),
                            "inputSchema": {"json": esquema.model_json_schema()},
                        }
                    }
                ],
                "toolChoice": {"tool": {"name": _NOME_FERRAMENTA_JSON}},
            },
        }

        try:
            resposta = cliente.converse(**parametros)
        except Exception as erro:
            if _eh_erro_aws(erro) or isinstance(erro, OSError):
                raise ErroLLM(
                    f"Falha ao chamar o Bedrock ({erro.__class__.__name__})."
                ) from erro
            raise ErroLLM(
                f"Erro inesperado ao consultar o Bedrock ({erro.__class__.__name__})."
            ) from erro

        payload = _extrair_payload_json(resposta)
        try:
            dados = esquema.model_validate(payload)
        except ValidationError as erro:
            raise ErroLLM("A resposta do Bedrock não segue o esquema JSON esperado.") from erro

        uso = resposta.get("usage") or {}
        tokens_entrada = int(uso.get("inputTokens", 0))
        tokens_saida = int(uso.get("outputTokens", 0))
        custo = calcular_custo_estimado(self.modelo, tokens_entrada, tokens_saida)

        return RespostaLLM(
            dados=dados,
            modelo=self.modelo,
            tokens_entrada=tokens_entrada,
            tokens_saida=tokens_saida,
            custo=custo,
        )


def _eh_erro_aws(erro: Exception) -> bool:
    """Identifica exceções de botocore sem exigir importação no topo do módulo."""
    modulo = erro.__class__.__module__
    return modulo.startswith("botocore.")


def _extrair_payload_json(resposta: dict[str, Any]) -> dict[str, Any]:
    """Lê o JSON devolvido via toolUse ou, em último caso, de um bloco de texto."""
    try:
        blocos = resposta["output"]["message"]["content"]
    except (KeyError, TypeError) as erro:
        raise ErroLLM("Resposta do Bedrock sem conteúdo esperado.") from erro

    for bloco in blocos:
        uso_ferramenta = bloco.get("toolUse")
        if uso_ferramenta and isinstance(uso_ferramenta.get("input"), dict):
            return uso_ferramenta["input"]

    for bloco in blocos:
        texto = bloco.get("text")
        if isinstance(texto, str) and texto.strip():
            limpo = texto.strip()
            correspondencia = _PADRAO_BLOCO_JSON.search(limpo)
            if correspondencia:
                limpo = correspondencia.group(1).strip()
            try:
                parsed = json.loads(limpo)
            except json.JSONDecodeError as erro:
                raise ErroLLM("Resposta textual do Bedrock não é um JSON válido.") from erro
            if isinstance(parsed, dict):
                return parsed

    raise ErroLLM("Resposta do Bedrock não trouxe objeto JSON válido.")
