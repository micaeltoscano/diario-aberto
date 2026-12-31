"""Confere no código se a citação e os números do LLM existem mesmo nos trechos do diário."""

from __future__ import annotations

import re
from collections.abc import Iterable
from difflib import SequenceMatcher

from app.agente.municipio import normalizar_nome

# Menos que isto não prova nada ("Maceió", "de 2026").
_MINIMO_LETRAS = 12
_MINIMO_PARECIDO = 0.85
_PADRAO_CORTE = re.compile(r"\[?\(?\.\.\.\)?\]?|…")
_PADRAO_NUMERO = re.compile(r"\d+")


def compactar(texto: str) -> str:
    """Só letras e números, sem acento: ignora hífen de quebra de linha, espaço e pontuação."""
    return normalizar_nome(texto).replace(" ", "")


def citacao_confere(citacao: str, texto_trecho: str) -> bool:
    """Diz se a citação está no trecho, aceitando reticências e pequenos deslizes de cópia."""
    texto = compactar(texto_trecho)
    partes = [p for p in map(compactar, _PADRAO_CORTE.split(citacao)) if len(p) >= _MINIMO_LETRAS]
    return bool(partes) and all(p in texto or _quase_igual(p, texto) for p in partes)


def _quase_igual(parte: str, texto: str) -> bool:
    """Compara com a janela do texto alinhada ao maior pedaço em comum."""
    comum = SequenceMatcher(None, parte, texto, autojunk=False).find_longest_match()
    if comum.size < min(_MINIMO_LETRAS, len(parte)):
        return False
    inicio = max(0, comum.b - comum.a)
    janela = texto[inicio : inicio + len(parte)]
    # Número diferente muda o sentido, então precisa bater igual.
    if _PADRAO_NUMERO.findall(parte) != _PADRAO_NUMERO.findall(janela):
        return False
    return SequenceMatcher(None, parte, janela, autojunk=False).ratio() >= _MINIMO_PARECIDO


def _numeros(texto: str) -> set[int]:
    return {int(n) for n in _PADRAO_NUMERO.findall(texto)}


def numeros_sem_apoio(resposta: str, apoios: Iterable[str]) -> set[int]:
    """Números da resposta (datas, horas, valores, vagas) que não aparecem em nenhum apoio."""
    conhecidos: set[int] = set()
    for apoio in apoios:
        conhecidos |= _numeros(apoio)
    return _numeros(resposta) - conhecidos
