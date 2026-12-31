"""Proteções de privacidade e saída: ocultação de CPFs e remoção de links do texto do LLM."""

import re

MARCADOR_CPF = "[CPF ocultado]"
MARCADOR_LINK = "[link removido]"

# CPF formatado: 000.000.000-00 (mascara mesmo se for fictício/inválido em testes).
_PADRAO_CPF_FORMATADO = re.compile(r"(?<!\d)\d{3}\.\d{3}\.\d{3}\s*-\s*\d{2}(?!\d)")

# Sequência de 11 dígitos logo após o rótulo "CPF".
_PADRAO_CPF_ROTULADO = re.compile(r"(?i)(cpf\s*[:nº°.]*\s*)\d{11}(?!\d)")

# Sequência solta de 11 dígitos; só oculta se passar nos dígitos verificadores do CPF.
_PADRAO_ONZE_DIGITOS = re.compile(r"(?<!\d)\d{11}(?!\d)")

# URLs eventualmente escritas pelo LLM fora do controle do código.
_PADRAO_URL = re.compile(r"(?i)\b(?:https?://|www\.)\S+")


def _eh_cpf_valido(digitos: str) -> bool:
    if len(digitos) != 11 or len(set(digitos)) == 1:
        return False

    for tamanho in (9, 10):
        soma = sum(int(digitos[i]) * (tamanho + 1 - i) for i in range(tamanho))
        resto = (soma * 10) % 11
        digito_verificador = 0 if resto == 10 else resto
        if digito_verificador != int(digitos[tamanho]):
            return False

    return True


def _substituir_cpf_sem_formatacao(correspondencia: re.Match[str]) -> str:
    digitos = correspondencia.group(0)
    if _eh_cpf_valido(digitos):
        return MARCADOR_CPF
    return digitos


def ocultar_cpfs(texto: str) -> str:
    """Substitui CPFs (formatados, rotulados ou válidos sem pontuação) por [CPF ocultado]."""
    resultado = _PADRAO_CPF_FORMATADO.sub(MARCADOR_CPF, texto)
    resultado = _PADRAO_CPF_ROTULADO.sub(rf"\1{MARCADOR_CPF}", resultado)
    resultado = _PADRAO_ONZE_DIGITOS.sub(_substituir_cpf_sem_formatacao, resultado)
    return resultado


def remover_links(texto: str) -> str:
    """Remove URLs do texto gerado pelo LLM para garantir que links venham só do banco."""
    return _PADRAO_URL.sub(MARCADOR_LINK, texto)
