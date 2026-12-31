"""Módulo do agente de perguntas sobre diários oficiais."""

from datetime import date

import psycopg

from app.agente.assistido import responder_assistido
from app.agente.datas import FUSO_FORTALEZA, hoje_fortaleza, interpretar_periodo
from app.agente.grafo import ReescritaConsultaLLM, responder_com_grafo
from app.agente.municipio import (
    MENSAGEM_SEM_DIARIOS,
    DeteccaoMunicipio,
    MunicipioInfo,
    detectar_municipio_e_uf,
    formatar_mensagem_sem_diarios,
    validar_codigo_ibge,
    validar_uf,
)
from app.agente.privacidade import ocultar_cpfs, remover_links
from app.agente.responder import (
    AVISO_NAO_SUBSTITUI,
    MENSAGEM_NAO_ENCONTREI,
    ErroLLMComTrechos,
    Fonte,
    FuncaoBusca,
    ResultadoPergunta,
    responder_pergunta,
)
from app.llm.base import LLM


def responder(
    conexao: psycopg.Connection,
    pergunta: str,
    *,
    llm: LLM,
    limiar_similaridade: float = 0.5,
    modo: str = "assistido",
    funcao_busca: FuncaoBusca | None = None,
    data_referencia: date | None = None,
    municipio: str | None = None,
    uf: str | None = None,
) -> ResultadoPergunta:
    """Responde uma pergunta no modo 'assistido' (padrão), 'grafo' (etapa 6) ou 'simples' (etapa 5)."""
    if modo == "assistido":
        return responder_assistido(
            conexao,
            pergunta,
            llm=llm,
            limiar_similaridade=limiar_similaridade,
            funcao_busca=funcao_busca,
            data_referencia=data_referencia,
            municipio=municipio,
            uf=uf,
        )
    if modo == "simples":
        return responder_pergunta(
            conexao,
            pergunta,
            llm=llm,
            limiar_similaridade=limiar_similaridade,
            funcao_busca=funcao_busca,
            data_referencia=data_referencia,
            municipio=municipio,
            uf=uf,
        )
    if modo == "grafo":
        return responder_com_grafo(
            conexao,
            pergunta,
            llm=llm,
            limiar_similaridade=limiar_similaridade,
            funcao_busca=funcao_busca,
            data_referencia=data_referencia,
            municipio=municipio,
            uf=uf,
        )
    raise ValueError(f"Modo inválido para o agente: {modo!r}. Use 'assistido', 'grafo' ou 'simples'.")


__all__ = [
    "AVISO_NAO_SUBSTITUI",
    "DeteccaoMunicipio",
    "ErroLLMComTrechos",
    "FUSO_FORTALEZA",
    "Fonte",
    "MENSAGEM_NAO_ENCONTREI",
    "MENSAGEM_SEM_DIARIOS",
    "MunicipioInfo",
    "ReescritaConsultaLLM",
    "ResultadoPergunta",
    "detectar_municipio_e_uf",
    "formatar_mensagem_sem_diarios",
    "hoje_fortaleza",
    "interpretar_periodo",
    "ocultar_cpfs",
    "remover_links",
    "responder",
    "responder_assistido",
    "responder_com_grafo",
    "responder_pergunta",
    "validar_codigo_ibge",
    "validar_uf",
]
