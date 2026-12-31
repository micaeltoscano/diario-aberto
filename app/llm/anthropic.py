"""Provedor Claude Haiku 5.5 via API oficial da Anthropic (saída estruturada)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.llm.base import ErroLLM, RespostaLLM

T = TypeVar("T", bound=BaseModel)

# ID oficial confirmado no SDK anthropic==1.17.0 (anthropic.types.model_param.ModelParam)
# e na documentação pública em 2026-12-30.
MODELO_HAIKU_PADRAO = "claude-haiku-5-5"

# Fonte de preços: https://platform.claude.com/docs/en/about-claude/pricing
# Consultado em 2026-12-30. Conferir no console da Anthropic antes de usar em produção.
URL_PRECOS_ANTHROPIC = "https://platform.claude.com/docs/en/about-claude/pricing"
DATA_CONSULTA_PRECOS = "2026-12-30"


@dataclass(frozen=True)
class PrecoModelo:
    """Preço em USD por 1 milhão de tokens (entrada e saída)."""

    entrada_por_milhao: float
    saida_por_milhao: float
    # Faixa opcional para prompts longos (acima do limite de tokens de entrada).
    limite_contexto_curto: int | None = None
    entrada_longo_por_milhao: float | None = None
    saida_longo_por_milhao: float | None = None


# Tabela única de preços deste provedor.
# Claude Haiku 5.5 (prompts até 100k tokens): US$ 0,10 entrada / US$ 0,50 saída por 1M.
# Acima de 100k tokens: US$ 0,50 entrada / US$ 2,50 saída por 1M.
# Cache de prompt e Batch API não são usados por este provedor (preços distintos; conferir).
PRECOS_POR_MILHAO_USD: dict[str, PrecoModelo] = {
    "claude-haiku-5-5": PrecoModelo(
        entrada_por_milhao=0.10,
        saida_por_milhao=0.50,
        limite_contexto_curto=100_000,
        entrada_longo_por_milhao=0.50,
        saida_longo_por_milhao=2.50,
    ),
}

_PADRAO_BLOCO_JSON = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def _obter_preco(modelo: str) -> PrecoModelo | None:
    """Procura o preço exato ou por prefixo conhecido na tabela oficial."""
    nome = modelo.strip().lower()
    if nome in PRECOS_POR_MILHAO_USD:
        return PRECOS_POR_MILHAO_USD[nome]
    for chave, preco in PRECOS_POR_MILHAO_USD.items():
        if nome.startswith(chave):
            return preco
    return None


def calcular_custo_estimado(
    modelo: str,
    tokens_entrada: int,
    tokens_saida: int,
) -> float | None:
    """Calcula custo estimado em USD para modelos Anthropic conhecidos; senão retorna None."""
    preco = _obter_preco(modelo)
    if preco is None:
        return None

    usa_faixa_longa = (
        preco.limite_contexto_curto is not None
        and preco.entrada_longo_por_milhao is not None
        and preco.saida_longo_por_milhao is not None
        and tokens_entrada > preco.limite_contexto_curto
    )
    valor_entrada = preco.entrada_longo_por_milhao if usa_faixa_longa else preco.entrada_por_milhao
    valor_saida = preco.saida_longo_por_milhao if usa_faixa_longa else preco.saida_por_milhao

    custo_entrada = (tokens_entrada / 1_000_000) * valor_entrada
    custo_saida = (tokens_saida / 1_000_000) * valor_saida
    return round(custo_entrada + custo_saida, 6)


class LLMAnthropic:
    """Chama a API da Anthropic usando saída estruturada validada por Pydantic."""

    def __init__(
        self,
        modelo: str = MODELO_HAIKU_PADRAO,
        *,
        api_key: str | None = None,
        timeout_segundos: float = 30.0,
        max_tokens: int = 1024,
        cliente: Any | None = None,
    ) -> None:
        self.modelo = modelo
        self._api_key = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
        self._timeout_segundos = timeout_segundos
        self._max_tokens = max_tokens
        # Permite injetar um cliente falso nos testes sem acessar a rede.
        self._cliente = cliente

    def _obter_cliente(self) -> Any:
        if self._cliente is not None:
            return self._cliente

        if not self._api_key:
            raise ErroLLM(
                "Chave ANTHROPIC_API_KEY não configurada. "
                "Defina a variável de ambiente ANTHROPIC_API_KEY para usar o provedor Anthropic."
            )

        try:
            import anthropic
        except ImportError as erro:
            raise ErroLLM(
                "O pacote anthropic não está instalado. Instale-o para usar o provedor Anthropic."
            ) from erro

        self._cliente = anthropic.Anthropic(
            api_key=self._api_key,
            timeout=self._timeout_segundos,
            max_retries=2,
        )
        return self._cliente

    def gerar_json(
        self,
        sistema: str,
        usuario: str,
        esquema: type[T],
    ) -> RespostaLLM[T]:
        cliente = self._obter_cliente()

        try:
            resposta = cliente.messages.parse(
                model=self.modelo,
                max_tokens=self._max_tokens,
                system=sistema,
                messages=[{"role": "user", "content": usuario}],
                output_format=esquema,
                timeout=self._timeout_segundos,
            )
        except Exception as erro:
            if _eh_timeout(erro):
                raise ErroLLM(
                    f"Tempo esgotado ao chamar a Anthropic ({erro.__class__.__name__})."
                ) from erro
            if _eh_erro_anthropic(erro) or isinstance(erro, OSError):
                raise ErroLLM(
                    f"Falha ao chamar a Anthropic ({erro.__class__.__name__})."
                ) from erro
            raise ErroLLM(
                f"Erro inesperado ao consultar a Anthropic ({erro.__class__.__name__})."
            ) from erro

        stop_reason = getattr(resposta, "stop_reason", None)
        if stop_reason in {"max_tokens", "refusal"}:
            raise ErroLLM(
                f"A resposta da Anthropic foi interrompida ({stop_reason}) antes de completar o JSON."
            )

        dados = _extrair_dados_validados(resposta, esquema)

        uso = getattr(resposta, "usage", None)
        tokens_entrada = int(getattr(uso, "input_tokens", 0) or 0)
        tokens_saida = int(getattr(uso, "output_tokens", 0) or 0)
        custo = calcular_custo_estimado(self.modelo, tokens_entrada, tokens_saida)

        return RespostaLLM(
            dados=dados,
            modelo=self.modelo,
            tokens_entrada=tokens_entrada,
            tokens_saida=tokens_saida,
            custo=custo,
        )


def _eh_timeout(erro: Exception) -> bool:
    nome = erro.__class__.__name__.lower()
    return isinstance(erro, TimeoutError) or "timeout" in nome or "deadlineexceeded" in nome


def _eh_erro_anthropic(erro: Exception) -> bool:
    """Identifica exceções do SDK anthropic sem exigir importação no topo do módulo."""
    return erro.__class__.__module__.startswith("anthropic")


def _extrair_dados_validados(resposta: Any, esquema: type[T]) -> T:
    """Obtém o objeto validado de parsed_output ou, em fallback, do texto JSON."""
    parsed_output = getattr(resposta, "parsed_output", None)
    if parsed_output is not None:
        if isinstance(parsed_output, esquema):
            return parsed_output
        try:
            return esquema.model_validate(parsed_output)
        except ValidationError as erro:
            raise ErroLLM("A resposta da Anthropic não segue o esquema JSON esperado.") from erro

    blocos = getattr(resposta, "content", None) or []
    for bloco in blocos:
        texto = bloco.get("text") if isinstance(bloco, dict) else getattr(bloco, "text", None)
        if isinstance(texto, str) and texto.strip():
            limpo = texto.strip()
            correspondencia = _PADRAO_BLOCO_JSON.search(limpo)
            if correspondencia:
                limpo = correspondencia.group(1).strip()
            try:
                bruto = json.loads(limpo)
            except json.JSONDecodeError as erro:
                raise ErroLLM("Resposta textual da Anthropic não é um JSON válido.") from erro
            try:
                return esquema.model_validate(bruto)
            except ValidationError as erro:
                raise ErroLLM("A resposta da Anthropic não segue o esquema JSON esperado.") from erro

    raise ErroLLM("Resposta da Anthropic não trouxe objeto JSON válido.")
