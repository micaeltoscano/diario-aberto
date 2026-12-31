"""Interpretação simples de datas em português no fuso America/Fortaleza."""

import calendar
import re
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

FUSO_FORTALEZA = ZoneInfo("America/Fortaleza")

_MESES = {
    "janeiro": 1,
    "fevereiro": 2,
    "marco": 3,
    "março": 3,
    "abril": 4,
    "maio": 5,
    "junho": 6,
    "julho": 7,
    "agosto": 8,
    "setembro": 9,
    "outubro": 10,
    "novembro": 11,
    "dezembro": 12,
}

_PADRAO_DATA_BR = r"\d{2}/\d{2}/\d{4}"
_PADRAO_DATA_ISO = r"\d{4}-\d{2}-\d{2}"
_PADRAO_DATA_QUALQUER = rf"(?:{_PADRAO_DATA_ISO}|{_PADRAO_DATA_BR})"

_PADRAO_INTERVALO = re.compile(
    rf"(?:entre|de)\s+({_PADRAO_DATA_QUALQUER})\s+(?:e|a|at[eé])\s+({_PADRAO_DATA_QUALQUER})",
    re.IGNORECASE,
)
_PADRAO_DATA_UNICA = re.compile(_PADRAO_DATA_QUALQUER)
_PADRAO_ULTIMOS_DIAS = re.compile(r"[uú]ltimos?\s+(\d{1,3})\s+dias?", re.IGNORECASE)
_PADRAO_MES_ANO = re.compile(
    r"\b(" + "|".join(_MESES.keys()) + r")\s*(?:de|/)\s*(\d{4})\b",
    re.IGNORECASE,
)


def hoje_fortaleza(agora: datetime | None = None) -> date:
    """Retorna a data atual no fuso America/Fortaleza."""
    instante = agora if agora is not None else datetime.now(FUSO_FORTALEZA)
    if instante.tzinfo is None:
        instante = instante.replace(tzinfo=FUSO_FORTALEZA)
    return instante.astimezone(FUSO_FORTALEZA).date()


def _converter_data(texto: str) -> date | None:
    try:
        if "-" in texto:
            return date.fromisoformat(texto)
        dia, mes, ano = texto.split("/")
        return date(int(ano), int(mes), int(dia))
    except ValueError:
        return None


def _ordenar_intervalo(inicio: date, fim: date) -> tuple[date, date]:
    return (inicio, fim) if inicio <= fim else (fim, inicio)


def interpretar_periodo(
    pergunta: str,
    *,
    referencia: date | None = None,
) -> tuple[date | None, date | None]:
    """Extrai (data_inicio, data_fim) da pergunta usando America/Fortaleza como referência."""
    hoje = referencia if referencia is not None else hoje_fortaleza()
    texto = pergunta.lower()

    intervalo = _PADRAO_INTERVALO.search(texto)
    if intervalo:
        inicio = _converter_data(intervalo.group(1))
        fim = _converter_data(intervalo.group(2))
        if inicio and fim:
            return _ordenar_intervalo(inicio, fim)

    data_unica = _PADRAO_DATA_UNICA.search(texto)
    if data_unica:
        dia = _converter_data(data_unica.group(0))
        if dia:
            return (dia, dia)

    ultimos_dias = _PADRAO_ULTIMOS_DIAS.search(texto)
    if ultimos_dias:
        quantidade = int(ultimos_dias.group(1))
        if quantidade > 0:
            return (hoje - timedelta(days=quantidade), hoje)

    mes_ano = _PADRAO_MES_ANO.search(texto)
    if mes_ano:
        mes = _MESES[mes_ano.group(1).lower()]
        ano = int(mes_ano.group(2))
        ultimo_dia = calendar.monthrange(ano, mes)[1]
        return (date(ano, mes, 1), date(ano, mes, ultimo_dia))

    if "hoje" in texto:
        return (hoje, hoje)

    if "ontem" in texto:
        ontem = hoje - timedelta(days=1)
        return (ontem, ontem)

    if re.search(r"\b(?:semana passada|[uú]ltima semana)\b", texto):
        segunda_atual = hoje - timedelta(days=hoje.weekday())
        segunda_passada = segunda_atual - timedelta(days=7)
        domingo_passado = segunda_atual - timedelta(days=1)
        return (segunda_passada, domingo_passado)

    if re.search(r"\b(?:esta|nesta|desta|essa|nessa|dessa)\s+semana\b", texto):
        segunda_atual = hoje - timedelta(days=hoje.weekday())
        return (segunda_atual, hoje)

    if re.search(r"\b(?:m[eê]s passado|[uú]ltimo m[eê]s)\b", texto):
        primeiro_atual = hoje.replace(day=1)
        ultimo_passado = primeiro_atual - timedelta(days=1)
        primeiro_passado = ultimo_passado.replace(day=1)
        return (primeiro_passado, ultimo_passado)

    if re.search(r"\b(?:este|neste|deste|esse|nesse|desse)\s+m[eê]s\b", texto):
        return (hoje.replace(day=1), hoje)

    if re.search(r"\bano passado\b", texto):
        ano = hoje.year - 1
        return (date(ano, 1, 1), date(ano, 12, 31))

    if re.search(r"\b(?:este|neste|deste|esse|nesse|desse)\s+ano\b", texto):
        return (date(hoje.year, 1, 1), hoje)

    return (None, None)


_PADRAO_DIA_MES = re.compile(
    r"\b(?:dia\s+|em\s+|de\s+)(\d{1,2})(?:/(\d{1,2})(?!/?\d)|\s+de\s+("
    + "|".join(_MESES)
    + r")\b(?:\s+de\s+(\d{4}))?)"
)
_PADRAO_ANO_SOLTO = re.compile(r"\b(?:em|no ano de|ano de)\s+((?:19|20)\d{2})\b(?!\s*/)")
_PADRAO_MES_SOLTO = re.compile(r"\b(?:em|no m[eê]s de|desde)\s+(" + "|".join(_MESES) + r")\b")


def entender_periodo(pergunta: str, *, referencia: date | None = None) -> tuple[date | None, date | None]:
    """Como `interpretar_periodo`, com mais jeitos de falar: "15 de dezembro", "em 2015", "em novembro".

    Só serve de filtro de publicação, então data futura não entra: "a prova de 18 de janeiro"
    fala do dia do evento, e o diário que anunciou é de antes.
    """
    hoje = referencia if referencia is not None else hoje_fortaleza()
    texto = pergunta.lower()
    # "tem concurso aberto hoje?" quer dizer "agora", não "publicado hoje".
    if re.search(r"\b(?:abert[oa]s?|inscri[cç])", texto) and "hoje" in texto:
        texto = texto.replace("hoje", " ")
    if "anteontem" in texto:
        dia = hoje - timedelta(days=2)
        return (dia, dia)
    inicio, fim = interpretar_periodo(texto, referencia=hoje)
    if inicio is None and fim is None:
        dia_mes = _PADRAO_DIA_MES.search(texto)
        mes_solto = _PADRAO_MES_SOLTO.search(texto)
        ano_solto = _PADRAO_ANO_SOLTO.search(texto)
        if dia_mes:
            mes = int(dia_mes.group(2)) if dia_mes.group(2) else _MESES[dia_mes.group(3)]
            ano = int(dia_mes.group(4)) if dia_mes.group(4) else hoje.year
            try:
                inicio = fim = date(ano, mes, int(dia_mes.group(1)))
            except ValueError:
                return (None, None)
        elif ano_solto:
            ano = int(ano_solto.group(1))
            inicio, fim = date(ano, 1, 1), date(ano, 12, 31)
        elif mes_solto:
            mes = _MESES[mes_solto.group(1)]
            # Sem ano, vale a última vez que esse mês aconteceu.
            ano = hoje.year if mes <= hoje.month else hoje.year - 1
            inicio = date(ano, mes, 1)
            fim = date(ano, mes, calendar.monthrange(ano, mes)[1])
    if inicio is not None and inicio > hoje:
        return (None, None)
    return (inicio, fim)


def fala_do_futuro(pergunta: str, *, referencia: date | None = None) -> bool:
    """Pergunta sobre o que ainda vai ser publicado ("vai sair em março de 2027")."""
    hoje = referencia if referencia is not None else hoje_fortaleza()
    inicio, _fim = interpretar_periodo(pergunta, referencia=hoje)
    vai_sair = re.search(r"\b(?:v[aã]o|vai|ir[aá]o?)\s+(?:sair|abrir|ter|lan[cç]ar)", pergunta.lower())
    return bool(inicio and inicio > hoje) or bool(vai_sair)
