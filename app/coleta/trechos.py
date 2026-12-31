"""Divisão pura de páginas de diário oficial em trechos com sobreposição.

Cada chamada recebe o texto de uma única página, garantindo que trechos nunca
misturem conteúdo de páginas diferentes.
"""

from dataclasses import dataclass

TAMANHO_ALVO_PADRAO = 1800
SOBREPOSICAO_PADRAO = 200


@dataclass(frozen=True)
class TrechoTexto:
    """Trecho extraído de uma única página, pronto para gravação no banco."""

    pagina: int
    ordem: int
    texto: str


def _encontrar_corte(texto: str, inicio: int, limite: int, sobreposicao: int) -> int:
    """Escolhe o melhor ponto de corte entre inicio e limite.

    Prefere quebra de parágrafo ('\\n\\n'), depois quebra de linha ('\\n'),
    depois espaço em branco. Se nada servir, corta exatamente no limite.
    """
    # Garante avanço real mesmo após descontar a sobreposição.
    minimo = min(limite, max(inicio + sobreposicao + 1, inicio + (limite - inicio) // 2))
    janela = texto[minimo:limite]

    for separador in ("\n\n", "\n", " ", "\t"):
        posicao = janela.rfind(separador)
        if posicao != -1:
            return minimo + posicao

    return limite


def _ajustar_inicio_sobreposicao(
    texto: str,
    inicio_anterior: int,
    corte: int,
    sobreposicao: int,
) -> int:
    """Calcula o início do próximo trecho evitando começar no meio de uma palavra."""
    candidato = corte - sobreposicao
    if candidato <= inicio_anterior:
        return corte

    # Se caiu no meio de uma palavra, avança até o próximo espaço/quebra (sem passar do corte).
    if candidato > 0 and not texto[candidato - 1].isspace() and not texto[candidato].isspace():
        proximo_espaco = candidato
        limite_busca = min(corte, candidato + 40)
        while proximo_espaco < limite_busca and not texto[proximo_espaco].isspace():
            proximo_espaco += 1
        if proximo_espaco < corte and texto[proximo_espaco].isspace():
            candidato = proximo_espaco

    while candidato < corte and texto[candidato].isspace():
        candidato += 1

    if candidato <= inicio_anterior or candidato >= corte:
        return max(inicio_anterior + 1, corte - sobreposicao)

    return candidato


def dividir_pagina_em_trechos(
    texto: str,
    tamanho_alvo: int = TAMANHO_ALVO_PADRAO,
    sobreposicao: int = SOBREPOSICAO_PADRAO,
) -> list[str]:
    """Divide o texto de uma página em trechos de cerca de `tamanho_alvo` caracteres.

    Regras:
    - Função pura: não acessa rede, arquivos ou banco.
    - Prefere quebrar em parágrafo ('\\n\\n'), depois linha, depois espaço.
    - Mantém sobreposição aproximada de `sobreposicao` caracteres entre trechos vizinhos.
    - Páginas vazias ou apenas com espaços retornam lista vazia.
    """
    if tamanho_alvo <= 0:
        raise ValueError("tamanho_alvo deve ser maior que zero.")
    if sobreposicao < 0 or sobreposicao >= tamanho_alvo:
        raise ValueError("sobreposicao deve ser maior ou igual a zero e menor que tamanho_alvo.")

    normalizado = texto.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalizado:
        return []

    if len(normalizado) <= tamanho_alvo:
        return [normalizado]

    trechos: list[str] = []
    inicio = 0
    total = len(normalizado)

    while inicio < total:
        # Pula espaços à esquerda antes de medir o próximo trecho.
        while inicio < total and normalizado[inicio].isspace():
            inicio += 1
        if inicio >= total:
            break

        limite = inicio + tamanho_alvo
        if limite >= total:
            ultimo = normalizado[inicio:].strip()
            if ultimo:
                trechos.append(ultimo)
            break

        corte = _encontrar_corte(normalizado, inicio, limite, sobreposicao)
        pedaco = normalizado[inicio:corte].strip()
        if pedaco:
            trechos.append(pedaco)

        proximo_inicio = _ajustar_inicio_sobreposicao(
            normalizado, inicio, corte, sobreposicao
        )
        # Proteção extra para garantir término em qualquer entrada.
        inicio = proximo_inicio if proximo_inicio > inicio else corte

    return trechos


def dividir_paginas_em_trechos(
    paginas: list[tuple[int, str]],
    tamanho_alvo: int = TAMANHO_ALVO_PADRAO,
    sobreposicao: int = SOBREPOSICAO_PADRAO,
) -> list[TrechoTexto]:
    """Divide várias páginas mantendo cada trecho preso à sua página de origem."""
    resultado: list[TrechoTexto] = []
    for numero_pagina, texto in paginas:
        pedacos = dividir_pagina_em_trechos(
            texto,
            tamanho_alvo=tamanho_alvo,
            sobreposicao=sobreposicao,
        )
        for ordem, pedaco in enumerate(pedacos):
            resultado.append(TrechoTexto(pagina=numero_pagina, ordem=ordem, texto=pedaco))
    return resultado
