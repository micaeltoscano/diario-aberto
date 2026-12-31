"""Confere no código se a citação do LLM existe, palavra por palavra, no trecho indicado."""

import re

# Hífen seguido de espaço ou quebra de linha (ex.: "fi-\nscal") some na comparação.
_PADRAO_HIFEN = re.compile(r"-\s*")


def normalizar_texto(texto: str) -> str:
    """Deixa a comparação indiferente a caixa, hifenização e espaços repetidos."""
    minusculo = texto.lower()
    sem_hifen = _PADRAO_HIFEN.sub("", minusculo)
    return " ".join(sem_hifen.split())


def citacao_confere(citacao: str, texto_trecho: str) -> bool:
    """Diz se a citação aparece no texto do trecho depois da normalização."""
    citacao_normalizada = normalizar_texto(citacao)
    if not citacao_normalizada:
        return False
    return citacao_normalizada in normalizar_texto(texto_trecho)
