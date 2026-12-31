"""Provedor falso e determinístico para desenvolvimento local e testes sem custo."""

import re
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from app.llm.base import ErroLLM, RespostaLLM

T = TypeVar("T", bound=BaseModel)

# Primeiro bloco de trecho da mensagem: cabeçalho "[id=N | ...]" seguido do texto até a linha em branco.
_PADRAO_PRIMEIRO_TRECHO = re.compile(r"\[id=(\d+)[^\]\n]*\]\n(.+?)(?=\n\n|\Z)", re.DOTALL)
_PADRAO_PERGUNTA_ORIGINAL = re.compile(r"Pergunta original[^:]*:\s*(.+)")

ResponderFalso = Callable[[str, str, type[BaseModel]], BaseModel | dict[str, Any]]


class LLMFalso:
    """LLM determinístico que não acessa a rede nem gera custo."""

    def __init__(
        self,
        modelo: str = "falso",
        *,
        responder: ResponderFalso | None = None,
        erro: ErroLLM | None = None,
        tokens_entrada: int = 0,
        tokens_saida: int = 0,
        custo: float | None = 0.0,
    ) -> None:
        self.modelo = modelo
        self._responder = responder
        self._erro = erro
        self._tokens_entrada = tokens_entrada
        self._tokens_saida = tokens_saida
        self._custo = custo
        self.chamadas: list[tuple[str, str, type[BaseModel]]] = []

    def gerar_json(
        self,
        sistema: str,
        usuario: str,
        esquema: type[T],
    ) -> RespostaLLM[T]:
        self.chamadas.append((sistema, usuario, esquema))

        if self._erro is not None:
            raise self._erro

        if self._responder is not None:
            bruto = self._responder(sistema, usuario, esquema)
            dados = _validar_dados(bruto, esquema)
        else:
            dados = _resposta_padrao(usuario, esquema)

        return RespostaLLM(
            dados=dados,
            modelo=self.modelo,
            tokens_entrada=self._tokens_entrada,
            tokens_saida=self._tokens_saida,
            custo=self._custo,
        )


def _validar_dados(bruto: BaseModel | dict[str, Any], esquema: type[T]) -> T:
    try:
        if isinstance(bruto, esquema):
            return bruto
        return esquema.model_validate(bruto)
    except ValidationError as erro:
        raise ErroLLM(f"Resposta do LLM falso não segue o esquema esperado: {erro}") from erro


def _resposta_afirmacoes(usuario: str, esquema: type[T]) -> T:
    """Responde com uma afirmação que cita a primeira frase do primeiro trecho (literal)."""
    correspondencia = _PADRAO_PRIMEIRO_TRECHO.search(usuario)
    if correspondencia is None:
        return esquema.model_validate({"afirmacoes": []})

    trecho_id = int(correspondencia.group(1))
    texto_trecho = correspondencia.group(2).strip()
    # Trecho do próprio prompt, cortado: a citação é sempre substring literal dele.
    citacao = re.split(r"(?<=[.!?])\s", texto_trecho, maxsplit=1)[0][:200]
    return esquema.model_validate(
        {
            "afirmacoes": [
                {
                    "texto": (
                        f"[Resposta simulada pelo LLM falso] Encontrei informações "
                        f"relacionadas no trecho {trecho_id}."
                    ),
                    "trecho_id": trecho_id,
                    "citacao": citacao,
                }
            ]
        }
    )


def _resposta_padrao(usuario: str, esquema: type[T]) -> T:
    campos = esquema.model_fields
    if "afirmacoes" in campos:
        return _resposta_afirmacoes(usuario, esquema)

    if "consulta" in campos:
        correspondencia = _PADRAO_PERGUNTA_ORIGINAL.search(usuario)
        consulta = correspondencia.group(1).strip() if correspondencia else usuario.strip()
        return esquema.model_validate({"consulta": consulta})

    if "relevante" in campos and "resumo" in campos:
        return esquema.model_validate({"relevante": False, "resumo": ""})

    try:
        return esquema.model_validate({})
    except ValidationError as erro:
        raise ErroLLM(
            "Configure um responder customizado no LLMFalso para este esquema."
        ) from erro
