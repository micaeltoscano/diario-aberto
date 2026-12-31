"""Mensagens prontas para quando não há resposta no diário. Escritas em código, sem LLM."""

from __future__ import annotations

from datetime import date

from app.agente.lugar import Lugar, juntar
from app.agente.municipio import MunicipioInfo, formatar_mensagem_sem_diarios

EXEMPLO = "“Abriu processo seletivo para professor em Itaporanga/PB?”"
COMO_PERGUNTAR = f"Escreva o assunto ou cargo e a cidade. Por exemplo: {EXEMPLO}"
O_QUE_FACO = (
    "Eu procuro concursos, processos seletivos, estágios, convocações e resultados "
    "nos diários oficiais e mostro a página de onde tirei a resposta."
)

TITULO_NAO_ACHEI = "Não encontrei isso nos diários"


def conversa() -> tuple[str, str]:
    return "Oi! Pergunte sobre concursos e seleções", f"{O_QUE_FACO} {COMO_PERGUNTAR}"


def incompleta(lugar: Lugar) -> tuple[str, str]:
    if lugar.com_dados or lugar.uf:
        return (
            "O que você quer saber?",
            "Entendi o lugar, mas falta o assunto. Diga o cargo, o órgão ou o que procura, "
            f"como inscrição, prova, resultado ou convocação. Por exemplo: {EXEMPLO}",
        )
    return (
        "Preciso de mais um detalhe",
        "Cada pergunta é respondida sozinha, sem lembrar da anterior. "
        f"Conte qual é o concurso ou cargo e de qual cidade. Por exemplo: {EXEMPLO}",
    )


def pessoa() -> tuple[str, str]:
    return (
        "Eu não procuro pessoas pelo nome",
        "Isso protege os dados de todo mundo. Pergunte pelo resultado ou pela convocação do "
        "concurso, com o cargo e a cidade. Eu mostro a página do diário e você procura o seu "
        "nome no PDF.",
    )


def cobertura(estados: list[tuple[str, int]], exemplos: list[MunicipioInfo]) -> tuple[str, str]:
    """Responde "quais cidades tem no site?" com o que existe no banco agora."""
    total = sum(n for _uf, n in estados)
    por_estado = juntar([f"{uf} ({n})" for uf, n in estados])
    return (
        "Estas são as cidades que já tenho",
        f"Tenho diários de {total} cidades e do governo federal. Por estado: {por_estado}. "
        f"Por exemplo: {juntar([f'{m.nome}/{m.uf}' for m in exemplos])}. "
        "Se a sua cidade não estiver aqui, pergunte por ela e eu a coloco na lista de pedidos.",
    )


def fora_do_tema() -> tuple[str, str]:
    return "Só respondo sobre concursos e seleções", f"{O_QUE_FACO} {COMO_PERGUNTAR}"


def lugar_sem_diarios(lugar: Lugar, vizinhas: list[MunicipioInfo]) -> tuple[str, str]:
    """Cidade sem diários ou que não existe. Nunca responde com outra cidade no lugar."""
    if lugar.sem_dados:
        partes = [formatar_mensagem_sem_diarios(m) for m in lugar.sem_dados[:3]]
        titulo = f"Ainda não tenho os diários de {juntar([m.nome for m in lugar.sem_dados[:3]])}"
    elif lugar.ambigua_sem_dados:
        nome = lugar.ambigua_sem_dados[0].nome
        titulo = f"Ainda não tenho os diários de {nome}"
        ufs = [m.uf for m in lugar.ambigua_sem_dados[:8]]
        partes = [
            f"Existe {nome} em mais de um estado ({juntar(ufs)}) e ainda não tenho os diários "
            "de nenhuma delas. Diga também o estado para ela entrar na lista de pedidos."
        ]
    else:
        nome = lugar.desconhecidas[0]
        titulo = "Não reconheci essa cidade"
        partes = [f"Não achei “{nome}” na lista de cidades do Brasil. Confira o nome e diga o estado."]
    if vizinhas:
        nomes = juntar([f"{m.nome}/{m.uf}" for m in vizinhas])
        partes.append(f"Já tenho, por exemplo, os diários de {nomes}.")
    return titulo, " ".join([*lugar.notas, *partes])


def estado_sem_diarios(nome_estado: str) -> tuple[str, str]:
    return (
        "Ainda não tenho diários desse estado",
        f"Ainda não tenho diários oficiais {nome_estado}. "
        "Diga uma cidade de lá e ela entra na lista de pedidos.",
    )


def _dia(d: date) -> str:
    return d.strftime("%d/%m/%Y")


def _intervalo(inicio: date, fim: date) -> str:
    return f"de {_dia(inicio)}" if inicio == fim else f"de {_dia(inicio)} a {_dia(fim)}"


def fora_do_periodo(
    lugar: Lugar, cobertura: tuple[date, date], pedido: tuple[date, date]
) -> tuple[str, str]:
    """A data pedida está fora do que foi coletado."""
    depois = pedido[0] > cobertura[1]
    if depois:
        texto = (
            f"O diário mais recente {lugar.descrever()} é de {_dia(cobertura[1])}. "
            "Os novos entram todo dia de manhã."
        )
        titulo = "Esse diário ainda não chegou aqui"
    else:
        texto = (
            f"Os diários {lugar.descrever()} vão {_intervalo(*cobertura)}. "
            "Para datas mais antigas, procure no site do diário oficial da cidade."
        )
        titulo = "Não tenho diários dessa época"
    return titulo, " ".join([*lugar.notas, texto])


def nao_encontrei(
    lugar: Lugar,
    cobertura: tuple[date, date] | None,
    periodo: tuple[date | None, date | None],
    futuro: bool = False,
) -> tuple[str, str]:
    """Diz onde procurou e como melhorar a pergunta."""
    partes = [*lugar.notas]
    if cobertura:
        inicio = max(cobertura[0], periodo[0] or cobertura[0])
        fim = min(cobertura[1], periodo[1] or cobertura[1])
        partes.append(f"Procurei nos diários {lugar.descrever()} {_intervalo(inicio, fim)}.")
    if lugar.sem_dados:
        nomes = juntar([f"{m.nome}/{m.uf}" for m in lugar.sem_dados[:3]])
        partes.append(f"Ainda não tenho os diários de {nomes}.")
    if futuro:
        partes.append(
            "O diário só traz o que já foi publicado, então não dá para saber o que ainda vai sair."
        )
    elif lugar.com_dados:
        partes.append(
            "Tente dizer o cargo, o órgão ou a etapa, como inscrição, prova, resultado ou convocação."
        )
    else:
        partes.append("Diga a cidade e o cargo para eu procurar melhor.")
    return TITULO_NAO_ACHEI, " ".join(partes)


NOTA_SEM_IA = "O limite de IA de hoje acabou, então mostro a lista do que saiu, sem interpretar a pergunta."


def sem_ia() -> tuple[str, str]:
    return (
        "O limite de IA de hoje acabou",
        "Sem ela só consigo listar concursos e seleções, e não achei nada na lista para essa pergunta. "
        "Isso não quer dizer que não saiu no diário. O limite volta à meia-noite.",
    )
