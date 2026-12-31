"""Testes do filtro de tema (fortes × fracos × licitação) e da consulta ao Querido Diário."""

import json
from pathlib import Path

import pytest

from app.coleta.tema import (
    TERMOS_FORTES,
    TERMOS_FRACOS,
    TERMOS_TEMA,
    consulta_querido_diario,
    pagina_do_tema,
)

PASTA_DADOS = Path(__file__).parent / "dados"


@pytest.mark.parametrize(
    "texto",
    [
        "Fica aberto o Concurso Público nº 01/2026 para provimento de cargos.",
        "CONCURSOS PUBLICOS municipais em andamento.",
        "Edital de processo seletivo simplificado da Secretaria de Saúde.",
        "Aviso de selecao simplificada para contratação temporária.",
        "Edital de seleção pública para professores substitutos.",
        "PSS nº 02/2026: convocação para entrega de documentos.",
        "P.S.S. 01/2026 — resultado preliminar divulgado.",
        "Convocação de aprovados no certame municipal.",
        "Convocação dos candidatos para avaliação médica.",
        "DECRETO DE NOMEACAO de servidores aprovados.",
        "Nomeação de candidatos classificados.",
        "Termo de posse de aprovados em caráter efetivo.",
        "Homologação de concurso nº 01/2026.",
        "Homologação do processo seletivo simplificado.",
        "Resultado final da seleção simplificada.",
        "Publicação do edital de abertura das inscrições.",
        "Edital de abertura de concurso público municipal.",
        "Formação de cadastro de reserva de candidatos aprovados.",
        "Programa de estagio remunerado para estudantes.",
        "Edital de residência médica municipal.",
        "Processo de residência jurídica da procuradoria.",
        # Tolerância a PDFs que perderam glifos da letra 's'
        "Fica aberto o proce o eletivo para enfermagem.",
        "Resultado do proceo eletivo da educacao.",
        "Aviso de concur o publico municipal.",
        "Selecao: elecao implificada para professores.",
        "Vagas de e tagio na secretaria municipal.",
        "Edital com quebra de linha\nconcurso\npúblico municipal.",
        # Termo fraco perto (janela ~200 chars) de palavra do tema, sem licitação
        "Edital de convocação para apresentação de documentos pelos candidatos habilitados.",
        "A comissão publicará a homologação das inscrições e locais de prova.",
        "Portaria de convocação para assumir o cargo efetivo vago.",
        # Página mista: ato de licitação + ato real de concurso na mesma página
        "HOMOLOGAÇÃO PREGÃO ELETRÔNICO 01/2026 (Lei 14.133). "
        "PORTARIA: nomeia candidato aprovado em concurso público.",
    ],
)
def test_pagina_do_tema_reconhece_termos_fortes_fracos_com_contexto_e_perda_de_s(
    texto: str,
) -> None:
    assert pagina_do_tema(texto) is True


@pytest.mark.parametrize(
    "texto",
    [
        "",
        "   \n\t  ",
        "Extrato de contrato de fornecimento de merenda escolar.",
        "Concurso de fotografia promovido pela secretaria de cultura.",
        "Dispensa de licitação e compra simplificada de materiais.",
        "Decreto que autoriza crédito suplementar ao orçamento.",
        # Termos fracos isolados (sem palavra de contexto do tema por perto)
        "TERMO DE CONVOCAÇÃO para reunião ordinária.",
        "Resultado final e homologacao do ato administrativo.",
        "DECRETO DE NOMEACAO de comissão especial.",
        "Publicação do edital nº 05/2026 para consulta pública.",
        # Termo fraco longe (> 200 caracteres) da palavra do tema
        "Homologação do processo administrativo municipal. "
        + ("texto administrativo sem relacao com selecao de pessoal " * 6)
        + "vagas para atendimento ao cidadão.",
        # Licitação / Pregão / Lei 14.133 / Dispensa / Inexigibilidade / ARP
        "Homologação do pregão eletrônico nº 013/2026 nos termos da Lei nº 14.133/2021.",
        "Termo de homologação de dispensa de licitação para aquisição de materiais.",
        "Ratificação de inexigibilidade de licitação para assessoria contábil.",
        "Convocação de licitantes remanescentes do cadastro de reserva da ata de registro de preços.",
        "Registro de preços: formação de cadastro de reserva para impossibilidade de atendimento pelo signatário.",
        # Sigla PSS não deve casar com palavra solta quando perde 's'
        "Processo administrativo de pagamento da parcela p ao fornecedor.",
        # Expressão válida "processo eletivo" não deve ser confundida com "processo seletivo"
        "Inscrições abertas para o processo eletivo de representantes do conselho.",
        # Cargos em comissão / fiscal de contrato
        "Portaria de nomeação para o cargo em comissão de secretário municipal.",
        "Decreto de exoneração e nomeação de cargos comissionados de livre provimento.",
        "Portaria de nomeação de fiscal de contrato da obra de pavimentação.",
        # Falsos positivos de 'estágio' e 'residência'
        "Comissão de avaliação de desempenho do estágio probatório dos servidores.",
        "Estabilizador interno de 4 estágios de regulação com bateria interna.",
        "Relatório técnico sobre o estágio atual da obra de drenagem.",
        "Apresentar documento pessoal e comprovante de residência atualizado.",
    ],
)
def test_pagina_do_tema_rejeita_paginas_fora_do_tema(texto: str) -> None:
    assert pagina_do_tema(texto) is False


def test_consulta_querido_diario_usa_apenas_termos_fortes() -> None:
    consulta = consulta_querido_diario()
    partes = [parte.strip() for parte in consulta.split("|")]
    assert partes == [f'"{termo}"' for termo in TERMOS_FORTES]
    assert TERMOS_TEMA == TERMOS_FORTES
    for termo_fraco in TERMOS_FRACOS:
        assert f'"{termo_fraco}"' not in partes


def test_amostra_rotulada_pb_tem_alta_precisao_e_revocacao() -> None:
    amostra = json.loads((PASTA_DADOS / "tema_amostra_pb.json").read_text(encoding="utf-8"))
    assert len(amostra) >= 40
    assert sum(1 for item in amostra if item["rotulo"] is True) >= 20
    assert sum(1 for item in amostra if item["rotulo"] is False) >= 20

    vp = fp = fn = 0
    for item in amostra:
        predito = pagina_do_tema(item["texto"])
        real = item["rotulo"]
        if predito and real:
            vp += 1
        elif predito and not real:
            fp += 1
        elif not predito and real:
            fn += 1

    precisao = vp / (vp + fp)
    revocacao = vp / (vp + fn)
    assert precisao >= 0.90
    assert revocacao >= 0.90
