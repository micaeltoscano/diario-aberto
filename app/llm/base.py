"""Interface comum para provedores de LLM."""

from dataclasses import dataclass
from typing import Generic, Protocol, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)


class ErroLLM(Exception):
    """Erro lançado quando o LLM está indisponível, mal configurado ou retorna saída inválida."""


@dataclass(frozen=True)
class RespostaLLM(Generic[T]):
    """Resposta estruturada de uma chamada ao LLM, junto com dados de uso e custo."""

    dados: T
    modelo: str
    tokens_entrada: int
    tokens_saida: int
    custo: float | None


class LLM(Protocol):
    """Contrato único que todo provedor de LLM deve cumprir."""

    def gerar_json(
        self,
        sistema: str,
        usuario: str,
        esquema: type[T],
    ) -> RespostaLLM[T]:
        """Envia instruções e texto ao modelo e valida a saída contra o esquema Pydantic."""
        ...


class SemIA:
    """Ocupa o lugar do modelo quando o teto diário acaba: recusa toda chamada, sem gastar nada."""

    def gerar_json(self, sistema: str, usuario: str, esquema: type[T]) -> RespostaLLM[T]:
        raise ErroLLM("Teto diário de gasto com o LLM atingido.")
