"""Testes do agente assistido: pergunta mal escrita, lugar, datas e conferência da resposta."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from typing import Any

import psycopg
import pytest

from app.agente import responder
from app.agente.assistido import ConferenciaLLM, EntendimentoLLM, RespostaAssistidaLLM, so_datas_passadas
from app.agente.citacoes import citacao_confere, numeros_sem_apoio
from app.agente.datas import entender_periodo
from app.agente.lugar import Lugar, resolver_lugar
from app.agente.panorama import PanoramaLLM, classificar, combina_com_assunto, conferir_itens, escrever, ler_prazo
from app.agente.vizinhos import buscar_vizinhos, montar_contexto
from app.busca.buscar import editais_recentes
from app.db import obter_conexao
from app.llm import ErroLLM, LLMFalso
from app.migrar import aplicar_migracoes

HOJE = date(2026, 12, 31)
CIDADES = [
    ("2704302", "Maceió", "AL"), ("2507507", "João Pessoa", "PB"), ("2507002", "Itaporanga", "PB"),
    ("3523206", "Itaporanga", "SP"), ("1302603", "Manaus", "AM"), ("2513406", "Santa Luzia", "PB"),
    ("3157807", "Santa Luzia", "MG"), ("2513703", "Santa Rita", "PB"), ("2110203", "Santa Rita", "MA"),
    ("5218300", "Posse", "GO"), ("3550308", "São Paulo", "SP"), ("3169208", "Tocantins", "MG"),
    ("2303600", "Catarina", "CE"), ("4205407", "Florianópolis", "SC"), ("2504009", "Campina Grande", "PB"),
]
COM_DIARIOS = ("2704302", "2507507", "2507002", "2513406", "4205407")
EDITAL = "Ficam abertas as inscrições para 12 vagas de professor, de 05/01/2027 a 15/01/2027."


@dataclass
class _Trecho:
    id: int = 1
    texto: str = EDITAL
    similaridade: float = 0.8
    municipio: str = "Maceió"
    data: date = date(2026, 12, 20)
    pagina: int = 3
    link: str = "https://exemplo.org/d.pdf"
    uf: str = "AL"


@pytest.fixture
def banco(url_banco_teste: str) -> Iterator[psycopg.Connection]:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        for codigo, nome, uf in CIDADES:
            conexao.execute(
                "INSERT INTO municipios (codigo_ibge, nome, uf) VALUES (%s, %s, %s)", (codigo, nome, uf)
            )
            if codigo in COM_DIARIOS:
                for dia in ("2026-11-02", "2026-12-30"):
                    conexao.execute(
                        "INSERT INTO diarios (territorio_id, municipio, uf, fonte, data, url, hash,"
                        " situacao) VALUES (%s, %s, %s, 't', %s, 'https://exemplo.org/d.pdf', %s, 'processado')",
                        (codigo, nome, uf, dia, codigo + dia),
                    )
        yield conexao


def _llm(
    entendimento: dict[str, Any] | None = None,
    resposta: dict[str, Any] | None = None,
    conferencia: dict[str, Any] | None = None,
    itens: list[dict[str, Any]] | None = None,
) -> LLMFalso:
    def gerar(_s: str, _u: str, esquema: type[Any]) -> dict[str, Any]:
        if esquema is EntendimentoLLM:
            return entendimento or {}
        if esquema is ConferenciaLLM:
            return conferencia or {}
        if esquema is PanoramaLLM:
            return {"itens": itens or []}
        assert esquema is RespostaAssistidaLLM
        return resposta or {}

    return LLMFalso(responder=gerar)


def _perguntar(banco: psycopg.Connection, pergunta: str, llm: LLMFalso, trechos: list[_Trecho], **kw: Any):
    buscas: list[dict[str, Any]] = []

    def buscar(_c: Any, consulta: str, **kwargs: Any) -> list[_Trecho]:
        buscas.append({"consulta": consulta, **kwargs})
        return trechos

    r = responder(banco, pergunta, llm=llm, funcao_busca=buscar, data_referencia=HOJE,
                  limiar_similaridade=0.63, **kw)
    return r, buscas


BOA = {
    "evidencias": [{"trecho_id": 1, "citacao": "abertas as inscrições para 12 vagas de professor"}],
    "situacao": "respondida",
    "resposta": "Sim. Maceió abriu 12 vagas de professor.",
}


@pytest.mark.parametrize(
    ("pergunta", "cidades_llm", "ids", "uf"),
    [
        ("em joao pesso tem concurso?", ["João Pessoa"], ["2507507"], None),
        ("em joao pesso tem concurso?", None, ["2507507"], None),
        ("CONCURSO DA GUARDA DE MACEIO", [], ["2704302"], None),
        ("concurso em jampa", ["João Pessoa"], ["2507507"], None),
        ("seletivo itaporanga pb", ["Itaporanga"], ["2507002"], None),
        ("prazo de posse na câmara de maceió", ["Maceió"], ["2704302"], None),
        ("prazo de posse", [], None, None),
        ("VAGA PARA PROFESSOR SE TIVER", [], None, None),
        ("tem em joão pessoa ou maceió?", ["João Pessoa", "Maceió"], ["2507507", "2704302"], None),
        ("concurso aberto na paraiba", [], None, "PB"),
        ("concurso em pernanbuco", [], None, "PE"),
        ("concursos no tocantins", [], None, "TO"),
        ("ultimo concurso de santa catarina", [], None, "SC"),
        ("concurso em sp", [], None, "SP"),
        ("concurso federal aberto", [], ["BR"], None),
        ("tem vaga em medicina", ["Medicina"], None, None),
        # Cidade que o LLM inventou e a pessoa não escreveu não vira filtro.
        ("tem vaga de professor?", ["Maceió"], None, None),
    ],
)
def test_lugar(banco: psycopg.Connection, pergunta: str, cidades_llm: Any, ids: Any, uf: Any) -> None:
    lugar = resolver_lugar(banco, pergunta, cidades_llm=cidades_llm)
    assert (lugar.territorio_ids, lugar.uf) == (ids, uf)


def test_lugar_sem_diarios_ambiguo_desconhecido_e_estado_errado(banco: psycopg.Connection) -> None:
    assert resolver_lugar(banco, "vaga em manaus", cidades_llm=[]).sem_dados[0].nome == "Manaus"
    assert len(resolver_lugar(banco, "vaga em santa rita", cidades_llm=[]).ambigua_sem_dados) == 2
    luzia = resolver_lugar(banco, "vaga em santa luzia", cidades_llm=[])
    assert luzia.territorio_ids == ["2513406"] and "Santa Luzia/PB" in luzia.notas[0]
    assert resolver_lugar(banco, "vaga em santa luzia mg", cidades_llm=[]).cidade_sem_resposta
    errado = resolver_lugar(banco, "vaga em maceio/pb", cidades_llm=[])
    assert errado.territorio_ids == ["2704302"]
    assert errado.notas == ["Não existe Maceió na Paraíba. Existe Maceió/AL."]
    nada = resolver_lugar(banco, "vaga em Xablauzópolis", cidades_llm=["Xablauzópolis"])
    assert nada.desconhecidas == ["Xablauzópolis"] and nada.cidade_sem_resposta


def test_filtro_da_tela(banco: psycopg.Connection) -> None:
    so_filtro = resolver_lugar(banco, "tem concurso?", municipio_codigo="2704302")
    assert so_filtro.territorio_ids == ["2704302"]
    contrario = resolver_lugar(banco, "vaga em joao pessoa", municipio_codigo="2704302", cidades_llm=[])
    assert contrario.territorio_ids == ["2507507"] and "Maceió/AL" in contrario.notas[0]
    uf = resolver_lugar(banco, "vaga em santa luzia", uf_informada="MG", cidades_llm=[])
    assert uf.sem_dados[0].uf == "MG"


@pytest.mark.parametrize(
    ("texto", "esperado"),
    [
        ("teve concurso em 2015?", (date(2015, 1, 1), date(2015, 12, 31))),
        ("edital 01/2025 de 2026", (None, None)),
        ("o que saiu em 15 de dezembro", (date(2026, 12, 15), date(2026, 12, 15))),
        ("saiu em novembro?", (date(2026, 11, 1), date(2026, 11, 30))),
        ("concursos em março de 2027", (None, None)),
        ("a prova do dia 18/01/2027", (None, None)),
        ("anteontem", (date(2026, 12, 29), date(2026, 12, 29))),
        ("tem concurso aberto hoje?", (None, None)),
        ("o que saiu hoje", (HOJE, HOJE)),
    ],
)
def test_periodo(texto: str, esperado: Any) -> None:
    assert entender_periodo(texto, referencia=HOJE) == esperado


def test_citacao_e_numeros() -> None:
    assert citacao_confere("ABERTAS AS INSCRICOES para 12 vagas", EDITAL)
    assert citacao_confere("Ficam abertas as inscrições ... de 05/01/2027 a 15/01/2027", EDITAL)
    assert citacao_confere("inscrições para as 12 vagas de professor", "ins-\ncrições  para 12 vagas de professor")
    assert not citacao_confere("abertas as inscrições para 40 vagas de professor", EDITAL)
    assert not citacao_confere("vagas", EDITAL)
    assert not citacao_confere("", EDITAL)
    assert numeros_sem_apoio("12 vagas até 15 de janeiro de 2027", [EDITAL]) == set()
    assert numeros_sem_apoio("inscrição de R$ 80", [EDITAL]) == {80}


@pytest.mark.parametrize("pergunta", ["oi", "😀😀", "bom dia tudo bem", "???"])
def test_conversa_nao_gasta_llm(banco: psycopg.Connection, pergunta: str) -> None:
    llm = _llm()
    r, buscas = _perguntar(banco, pergunta, llm, [])
    assert not r.encontrou and "Escreva o assunto" in r.resposta and r.titulo.startswith("Oi!")
    assert llm.chamadas == [] and buscas == []


@pytest.mark.parametrize("pergunta", ["concurso", "tem vaga?", "e o salário?", "123456"])
def test_pergunta_incompleta(banco: psycopg.Connection, pergunta: str) -> None:
    llm = _llm()
    r, buscas = _perguntar(banco, pergunta, llm, [])
    assert "qual cidade" in r.resposta and llm.chamadas == [] and buscas == []


def test_tipos_que_nao_viram_busca(banco: psycopg.Connection) -> None:
    r, buscas = _perguntar(banco, "meu nome é Fulano, fui aprovado?", _llm({"tipo": "pessoa"}), [_Trecho()])
    assert "não procuro pessoas" in r.titulo and buscas == []
    r, _ = _perguntar(banco, "receita de bolo", _llm({"tipo": "fora_do_tema"}), [_Trecho(similaridade=0.55)])
    assert not r.encontrou and "Só respondo" in r.titulo
    # Se a busca achar algo muito parecido, o rótulo do LLM não impede a resposta.
    r, _ = _perguntar(banco, "previdência em maceió", _llm({"tipo": "fora_do_tema"}, BOA),
                      [_Trecho(texto=EDITAL + " Previdência.")])
    assert r.encontrou


def test_busca_com_consulta_corrigida_e_filtro(banco: psycopg.Connection) -> None:
    llm = _llm({"tipo": "busca", "cidades": ["Maceió"], "consulta": "vagas professor"}, BOA)
    r, buscas = _perguntar(banco, "vaga de profesor em maceio", llm, [_Trecho()])
    assert r.encontrou and r.resposta == BOA["resposta"] and r.titulo is None
    assert [b["consulta"] for b in buscas][:2] == ["vaga de profesor em maceio", "vagas professor"]
    assert all(b["territorio_ids"] == ["2704302"] for b in buscas)
    assert [f.pagina for f in r.fontes] == [3]


def test_cidade_sem_diarios_entra_na_fila_e_nunca_responde_com_outra(banco: psycopg.Connection) -> None:
    r, buscas = _perguntar(banco, "tem concurso em Manaus?", _llm({"cidades": ["Manaus"]}, BOA), [_Trecho()])
    assert not r.encontrou and "Manaus/AM" in r.resposta and buscas == []
    assert banco.execute("SELECT territorio_id FROM pedidos_municipio").fetchall() == [("1302603",)]
    r, buscas = _perguntar(banco, "vaga em roraima de professor", _llm(resposta=BOA), [_Trecho()])
    assert "de Roraima" in r.resposta and buscas == []


def test_data_fora_do_que_foi_coletado(banco: psycopg.Connection) -> None:
    r, buscas = _perguntar(banco, "teve concurso de guarda em maceio em 2015?", _llm(resposta=BOA), [_Trecho()])
    assert "02/11/2026 a 30/12/2026" in r.resposta and buscas == []
    r, _ = _perguntar(banco, "o que saiu hoje em maceio sobre guarda", _llm(resposta=BOA), [_Trecho()])
    assert "mais recente" in r.resposta and "30/12/2026" in r.resposta


@pytest.mark.parametrize(
    "ruim",
    [
        {**BOA, "evidencias": [{"trecho_id": 1, "citacao": "o cargo de médico tem 30 vagas"}]},
        {**BOA, "resposta": "Maceió abriu 50 vagas de professor."},
        {**BOA, "resposta": "Não foi encontrada informação sobre vagas."},
        {**BOA, "situacao": "nao_encontrada"},
    ],
)
def test_resposta_sem_prova_vira_nao_encontrei(banco: psycopg.Connection, ruim: dict[str, Any]) -> None:
    r, _ = _perguntar(banco, "vaga de professor em maceio", _llm(resposta=ruim), [_Trecho()])
    assert not r.encontrou and r.fontes == []
    assert "Procurei nos diários de Maceió/AL de 02/11/2026 a 30/12/2026." in r.resposta


def test_segunda_tentativa_corrige_e_id_trocado_e_aceito(banco: psycopg.Connection) -> None:
    respostas = [
        {},  # entender
        {**BOA, "evidencias": [{"trecho_id": 1, "citacao": "frase que não existe no diário"}]},
        {**BOA, "evidencias": [{"trecho_id": 99, "citacao": "inscrições para 12 vagas de professor"}]},
        {},  # conferir
    ]
    llm = LLMFalso(responder=lambda *_: respostas.pop(0), custo=0.001)
    r, _ = _perguntar(banco, "vaga de professor em maceio", llm, [_Trecho()])
    assert r.encontrou and len(r.fontes) == 1
    modo, custo = banco.execute("SELECT modo, custo FROM consultas").fetchone()
    assert modo == "assistido" and float(custo) == pytest.approx(0.004)


def test_llm_fora_do_ar_ao_entender_ainda_busca(banco: psycopg.Connection) -> None:
    def gerar(_s: str, _u: str, esquema: type[Any]) -> dict[str, Any]:
        if esquema is EntendimentoLLM:
            raise ErroLLM("fora")
        return BOA

    r, buscas = _perguntar(banco, "vaga de professor em maceio", LLMFalso(responder=gerar), [_Trecho()])
    assert r.encontrou and buscas


def _com_ato(ato: str) -> dict[str, Any]:
    return {**BOA, "evidencias": [{**BOA["evidencias"][0], "ato": ato}]}


def _item(ato: str, **extra: Any) -> dict[str, Any]:
    return {"trecho_id": 1, "citacao": "inscrições para 12 vagas de professor", "ato": ato,
            "cargos": "professor", **extra}


@pytest.mark.parametrize(
    ("item", "resposta"),
    [
        (_item("inscricoes", inscricoes_ate="15/01/2027"),
         "Achei inscrição aberta nos diários de Maceió/AL:\n"
         "• 20/12/2026: inscrição até 15/01/2027. Para professor."),
        (_item("convocacao", selecao="Concurso inventado 77/2020"),
         "Não achei inscrição aberta nos diários de Maceió/AL. O que saiu foi:\n"
         "• 20/12/2026: convocação de aprovados. Para professor."),
    ],
)
def test_pergunta_geral_lista_o_que_saiu(banco: psycopg.Connection, item: Any, resposta: str) -> None:
    llm = _llm({"pergunta_geral": True, "cidades": ["Maceió"], "consulta": "concurso professor"}, itens=[item])
    texto = EDITAL if item["ato"] == "inscricoes" else EDITAL + " Convoca os candidatos."
    r, buscas = _perguntar(banco, "tem concurso de professor em maceio?", llm, [_Trecho(texto=texto)])
    assert r.encontrou and r.resposta == resposta
    assert any(b["consulta"].startswith("abertura de inscrições") for b in buscas)


def test_lista_so_aceita_o_cargo_pedido_e_ato_de_concurso(banco: psycopg.Connection) -> None:
    for consulta, ato in (("médico pediatra residência", "inscricoes"), ("professor", "curso")):
        llm = _llm({"pergunta_geral": True, "cidades": ["Maceió"], "consulta": consulta}, itens=[_item(ato)])
        r, _ = _perguntar(banco, "tem seleção em maceio?", llm, [_Trecho()])
        assert not r.encontrou


def test_prazo_e_assunto_precisam_estar_no_trecho() -> None:
    assert ler_prazo("15/01/2027", EDITAL) == date(2027, 1, 15)
    assert ler_prazo("", "inscrições prorrogadas até as 23h59 do dia 03 de janeiro de 2027") == date(2027, 1, 3)
    assert ler_prazo("16/01/2027", "sem data de inscrição") is None
    assert combina_com_assunto(["professores"], EDITAL) and combina_com_assunto([], EDITAL)
    assert not combina_com_assunto(["agente", "transito", "dmtt"], EDITAL)


def test_curso_e_estagio_probatorio_nao_viram_concurso(banco: psycopg.Connection) -> None:
    for ato in ("curso", "servidor"):
        r, _ = _perguntar(banco, "concurso da guarda de maceio", _llm(resposta=_com_ato(ato)), [_Trecho()])
        assert not r.encontrou


def test_segunda_leitura_barra_dado_trocado_e_tenta_outro_trecho(banco: psycopg.Connection) -> None:
    for reprovada in ({"mesmo_dado": False}, {"sim_ou_nao": "nao_diz"}):
        llm = _llm(resposta=BOA, conferencia=reprovada)
        r, _ = _perguntar(banco, "tem professor em maceio?", llm, [_Trecho(), _Trecho(id=2)])
        assert not r.encontrou


def test_leituras_contrarias_mostram_a_frase_do_diario(banco: psycopg.Connection) -> None:
    frase = "Ficam abertas as inscrições para 12 vagas de professor"
    llm = _llm(resposta={**BOA, "resposta": "Não, professor não tem vaga."},
               conferencia={"sim_ou_nao": "sim", "frase": frase})
    r, _ = _perguntar(banco, "professor tem vaga em maceio?", llm, [_Trecho()])
    assert r.resposta.startswith(f"O diário diz assim: “{frase}”")


def test_valor_da_taxa_nao_responde_bolsa(banco: psycopg.Connection) -> None:
    trecho = _Trecho(texto="mantendo-se a taxa de administração de R$ 10,93 por estagiário da prefeitura")
    resposta = {"evidencias": [{"trecho_id": 1, "citacao": "taxa de administração de R$ 10,93"}],
                "situacao": "respondida", "resposta": "É de R$ 10,93."}
    for pergunta, esperado in (("valor da bolsa de estágio em maceió?", False),
                               ("valor da taxa do estágio em maceió?", True)):
        r, _ = _perguntar(banco, pergunta, _llm(resposta=resposta), [trecho])
        assert r.encontrou is esperado


def test_sem_cidade_diz_de_onde_e_e_link_some(banco: psycopg.Connection) -> None:
    com_link = {**BOA, "resposta": "Inscreva-se no site https://x.org/y para as 12 vagas."}
    r, _ = _perguntar(banco, "vaga para professor de química", _llm(resposta=com_link), [_Trecho()])
    assert r.resposta.startswith("Você não disse a cidade. Isto é de Maceió/AL.")
    assert "link removido" not in r.resposta and "página do diário para as 12 vagas" in r.resposta


def test_duas_cidades_buscam_separado_e_futuro_e_explicado(banco: psycopg.Connection) -> None:
    llm = _llm({"cidades": ["João Pessoa", "Maceió"]})
    _, buscas = _perguntar(banco, "professor em joão pessoa ou maceió", llm, [])
    assert [b["territorio_ids"] for b in buscas] == [["2507507"], ["2704302"]]
    r, _ = _perguntar(banco, "que concursos vão sair em maceió em março de 2027?", _llm(), [])
    assert "já foi publicado" in r.resposta


def test_resposta_tirada_do_assunto_errado_e_recusada(banco: psycopg.Connection) -> None:
    pergunta = "qual o prazo de inscrição da defesa civil em maceió?"
    r, _ = _perguntar(banco, pergunta, _llm(resposta=BOA), [_Trecho(texto=EDITAL)])
    assert not r.encontrou  # só "inscrição" bate
    r, _ = _perguntar(banco, "quando é a prova de professor em maceió?", _llm(resposta=BOA), [_Trecho()])
    assert not r.encontrou  # o trecho não fala de prova


@pytest.mark.parametrize(
    ("texto", "citacao", "ato", "esperado"),
    [
        (EDITAL, "inscrições para 12 vagas de professor", "inscricoes", "inscricoes"),
        ("CLASS. INSCRIÇÃO NOME DO CANDIDATO Data entrega documentos no dia 15/12/2026",
         "Data entrega documentos no dia 15/12/2026", "inscricoes", "convocacao"),
        ("Edital de Chamamento Público. Inscrições presenciais 15 a 18/12/2026 para feirantes",
         "Inscrições presenciais 15 a 18/12/2026", "inscricoes", ""),
        ("Instituir o Curso de Atualização de Agentes de Trânsito", "Curso de Atualização de Agentes",
         "preparacao", ""),
    ],
)
def test_classificar_confere_o_texto(texto: str, citacao: str, ato: str, esperado: str) -> None:
    assert classificar(ato, citacao, texto) == esperado


def test_prazo_vem_das_paginas_seguintes(banco: psycopg.Connection) -> None:
    diario = banco.execute("SELECT id FROM diarios WHERE territorio_id='2507002' LIMIT 1").fetchone()[0]
    ids = []
    for numero, texto in ((5, "EDITAL Nº 01/2026 torna pública a realização do PROCESSO SELETIVO"),
                          (7, "3.1. As inscrições vão das 8h do dia 21/12/2026 até as 17h do dia 08/01/2027.")):
        pagina = banco.execute(
            "INSERT INTO paginas (diario_id, numero, texto) VALUES (%s, %s, 'x') RETURNING id", (diario, numero)
        ).fetchone()[0]
        ids.append(banco.execute(
            "INSERT INTO trechos (pagina_id, ordem, texto) VALUES (%s, 0, %s) RETURNING id", (pagina, texto)
        ).fetchone()[0])
    trecho = _Trecho(id=ids[0], texto="EDITAL Nº 01/2026 torna pública a realização do PROCESSO SELETIVO")
    item = {"trecho_id": ids[0], "citacao": "torna pública a realização do PROCESSO SELETIVO", "ato": "preparacao"}
    itens = conferir_itens(PanoramaLLM(itens=[item]), [trecho], [], HOJE, banco)
    assert itens[0].ato == "inscricoes" and itens[0].ate == date(2027, 1, 8)


def test_lista_edital_que_o_modelo_ignorou() -> None:
    texto = (
        "Órgão: Banco Central do Brasil / Área de Administração\nEDITAL Nº 2/2026\ntorna pública a realização "
        "do Concurso Público para Técnico. As inscrições ficam abertas até 04/02/2027 e o boleto até 05/02/2027."
    )
    trecho = _Trecho(texto=texto, municipio="União", uf="BR")
    itens = conferir_itens(PanoramaLLM(), [trecho], ["tecnico"], HOJE)
    linha = escrever(itens, Lugar(federal=True), HOJE).splitlines()[1]
    assert linha == "• 20/12/2026: inscrição até 04/02/2027. Banco Central do Brasil, Edital nº 2/2026."
    assert conferir_itens(PanoramaLLM(), [trecho], ["enfermeiro"], HOJE) == []


def test_clausula_do_edital_nao_e_resultado() -> None:
    texto = "PROCESSO SELETIVO 10.2. Os candidatos aprovados serão admitidos obedecendo-se a classificação."
    assert classificar("resultado", "Os candidatos aprovados serão admitidos", texto) == "regras"


def test_dois_estados_buscam_separado(banco: psycopg.Connection) -> None:
    r, buscas = _perguntar(banco, "concurso professor pb ou al", _llm({"consulta": "professor"}), [])
    assert {b["uf"] for b in buscas} == {"PB", "AL"}
    assert "dos estados de Alagoas e da Paraíba" in r.resposta


def test_cobertura_e_pergunta_sobre_si(banco: psycopg.Connection) -> None:
    llm = _llm()
    r, _ = _perguntar(banco, "quais cidades tem no site?", llm, [])
    assert "Tenho diários de 5 cidades" in r.resposta and "PB (3)" in r.resposta
    r, _ = _perguntar(banco, "fui chamado em maceio?", llm, [])
    assert "não procuro pessoas" in r.titulo and llm.chamadas == []


def test_lista_de_inscritos_nao_e_inscricao_aberta(banco: psycopg.Connection) -> None:
    texto = "PROCESSO SELETIVO EDITAL DE ABERTURA Nº 001/2026 RELATÓRIO DE INSCRITOS ENFERMEIRO"
    assert classificar("inscricoes", "RELATÓRIO DE INSCRITOS ENFERMEIRO", texto) == "inscritos"
    resposta = {"evidencias": [{"trecho_id": 1, "citacao": "EDITAL DE ABERTURA Nº 001/2026"}],
                "situacao": "respondida", "resposta": "As inscrições para enfermeiro estão abertas."}
    r, _ = _perguntar(banco, "seletivo de enfermeiro em maceió", _llm(resposta=resposta), [_Trecho(texto=texto)])
    assert not r.encontrou


def test_nomes_de_nomeados_nao_sao_copiados(banco: psycopg.Connection) -> None:
    texto = "Concurso. NOMEAR MARIA JOSE DA SILVA e CARLOS FABIANO DE LIMA para o cargo de professor"
    resposta = {"evidencias": [{"trecho_id": 1, "citacao": texto[10:60]}], "situacao": "respondida",
                "resposta": "Foram nomeados MARIA JOSE DA SILVA e CARLOS FABIANO DE LIMA."}
    r, _ = _perguntar(banco, "professor nomeado em maceió", _llm(resposta=resposta), [_Trecho(texto=texto)])
    assert not r.encontrou


def test_editais_recentes_abertura_primeiro(banco: psycopg.Connection) -> None:
    for territorio, dia, texto in (
        ("2507507", "2026-12-30", "Concurso público: inscrições abertas para quem já pagou."),
        ("2507507", "2026-11-02", "O município torna pública a abertura de processo seletivo. Inscrições até 10/01."),
    ):
        pagina = banco.execute(
            "INSERT INTO paginas (diario_id, numero, texto) SELECT id, 1, 'x' FROM diarios "
            "WHERE territorio_id=%s AND data=%s RETURNING id", (territorio, dia)
        ).fetchone()[0]
        banco.execute("INSERT INTO trechos (pagina_id, ordem, texto) VALUES (%s, 0, %s)", (pagina, texto))
    achados = editais_recentes(banco, territorio_ids=["2507507"])
    assert [a.data.month for a in achados] == [11, 12]
    assert editais_recentes(banco, territorio_ids=["2507507"], assunto="enfermeiro") == []
    assert editais_recentes(banco, uf="AL") == []


def test_ato_do_dou_junto_com_outro_usa_so_o_seu_pedaco() -> None:
    texto = (
        "Órgão: Ministério da Educação / Instituto A\nProrrogar a validade do Edital 90/2025 de Processo Seletivo"
        "\n---\nÓrgão: Ministério da Educação / Instituto B\nEDITAL Nº 80, DE 28 DE DEZEMBRO DE 2026 torna pública "
        "a abertura do Processo Seletivo"
    )
    itens = conferir_itens(PanoramaLLM(), [_Trecho(texto=texto, municipio="União", uf="BR")], [], HOJE)
    assert "Instituto B" in escrever(itens, Lugar(federal=True), HOJE)


def test_resposta_sem_sim_ou_nao_usa_a_releitura(banco: psycopg.Connection) -> None:
    llm = _llm(resposta={**BOA, "resposta": "Professor não se inscreve."}, conferencia={
        "sim_ou_nao": "sim", "frase": "Ficam abertas as inscrições para 12 vagas de professor",
        "significado": "pode se inscrever como professor.",
    })
    r, _ = _perguntar(banco, "professor pode se inscrever em maceio?", llm, [_Trecho()])
    assert r.resposta == "Pode se inscrever como professor."


def test_sim_ou_nao_so_em_pergunta_fechada(banco: psycopg.Connection) -> None:
    leitura = {"sim_ou_nao": "sim", "frase": "Ficam abertas as inscrições para 12 vagas de professor",
               "significado": "há vagas."}
    resposta = {**BOA, "resposta": "São 12 vagas de professor."}
    r, _ = _perguntar(banco, "qual cargo de professor abriu em maceio?", _llm(resposta=resposta, conferencia=leitura),
                      [_Trecho()])
    assert r.resposta == "São 12 vagas de professor."


def test_tenda_de_evento_e_remocao_nao_sao_vaga() -> None:
    for texto in ("Processo seletivo de tendas. Torna pública a abertura de processo seletivo para tendas",
                  "Torna pública a abertura do processo seletivo de remoção nº 16/2026"):
        assert conferir_itens(PanoramaLLM(), [_Trecho(texto=texto)], [], HOJE) == []
    assert combina_com_assunto(["prof"], EDITAL)


def test_editais_diferentes_do_mesmo_ano_nao_se_confundem() -> None:
    trechos = [
        _Trecho(id=i, municipio="União", uf="BR",
                texto=f"Órgão: {orgao}\nEDITAL Nº {i}/2026 torna pública a abertura de concurso público")
        for i, orgao in ((2, "Banco Central do Brasil"), (10, "Ministério da Educação / Instituto X"))
    ]
    assert len(conferir_itens(PanoramaLLM(), trechos, [], HOJE)) == 2


def test_resposta_certa_ganha_o_nao_na_frente(banco: psycopg.Connection) -> None:
    llm = _llm(resposta={**BOA, "resposta": "O professor não paga taxa para se inscrever."},
               conferencia={"sim_ou_nao": "nao", "significado": "o texto discute a inscrição."})
    r, _ = _perguntar(banco, "professor tem de se inscrever em maceio?", llm, [_Trecho()])
    assert r.resposta == "Não. O professor não paga taxa para se inscrever."


def test_regiao_usa_cidades_com_diarios(banco: psycopg.Connection) -> None:
    lugar = resolver_lugar(banco, "concurso no nordeste", cidades_llm=["Nordeste"])
    assert set(lugar.territorio_ids or []) == {"2704302", "2507507", "2507002", "2513406"}
    assert resolver_lugar(banco, "concurso no sul de minas gerais", cidades_llm=[]).uf == "MG"


def test_sem_resposta_sugere_inscricao_aberta(banco: psycopg.Connection) -> None:
    pagina = banco.execute(
        "INSERT INTO paginas (diario_id, numero, texto) SELECT id, 4, 'x' FROM diarios "
        "WHERE territorio_id='2507507' AND data='2026-12-30' RETURNING id"
    ).fetchone()[0]
    banco.execute(
        "INSERT INTO trechos (pagina_id, ordem, texto) VALUES (%s, 0, 'EDITAL Nº 3/2026 torna pública a abertura "
        "de processo seletivo. As inscrições vão até 20/01/2027.')", (pagina,)
    )
    r, _ = _perguntar(banco, "qual a taxa do concurso de joão pessoa?", _llm(), [])
    assert not r.encontrou and r.fontes == []
    assert "• 30/12/2026, João Pessoa/PB, página 4: inscrição até 20/01/2027. Edital nº 3/2026." in r.resposta


def test_lista_vazia_do_modelo_usa_o_texto(banco: psycopg.Connection) -> None:
    texto = "PROCESSO SELETIVO Nº 002/2026. A Secretaria convoca os candidatos classificados abaixo."
    llm = _llm({"pergunta_geral": True})
    r, _ = _perguntar(banco, "tem concurso?", llm, [_Trecho(texto=texto)], municipio="2704302")
    assert "convocação de aprovados. Processo seletivo nº 002/2026." in r.resposta


def test_vizinho_atravessa_a_pagina_e_vem_antes_dos_ultimos(banco: psycopg.Connection) -> None:
    diario = banco.execute("SELECT id FROM diarios WHERE territorio_id='2704302' LIMIT 1").fetchone()[0]
    ids = []
    for numero, ordem in ((4, 0), (4, 1), (5, 0), (7, 0)):
        pagina = banco.execute(
            "INSERT INTO paginas (diario_id, numero, texto) VALUES (%s, %s, 'x') "
            "ON CONFLICT (diario_id, numero) DO UPDATE SET texto='x' RETURNING id", (diario, numero)
        ).fetchone()[0]
        ids.append(banco.execute(
            "INSERT INTO trechos (pagina_id, ordem, texto) VALUES (%s, %s, 'y') RETURNING id", (pagina, ordem)
        ).fetchone()[0])
    vizinhos = buscar_vizinhos(banco, [ids[1], ids[3]])
    assert [(v.pagina, v.uf) for v in vizinhos[ids[1]]] == [(5, "AL"), (4, "AL")] and ids[3] not in vizinhos
    escolhidos = [_Trecho(id=i) for i in (ids[1], 901, 902, 903)]
    assert [t.id for t in montar_contexto(escolhidos, vizinhos)] == [ids[1], 901, 902, ids[2], ids[0], 903]


def test_data_que_ja_passou_e_avisada() -> None:
    assert so_datas_passadas("A prova será no dia 01/11/2026, às 9h.", HOJE)
    assert not so_datas_passadas("A prova será no dia 30 de janeiro de 2027.", HOJE)
    assert not so_datas_passadas("O prazo foi prorrogado até 01/11/2026.", HOJE)


def test_muitas_perguntas_juntas_viram_lista(banco: psycopg.Connection) -> None:
    llm = _llm(itens=[_item("inscricoes")])
    r, _ = _perguntar(banco, "quando é a prova de professor em maceio? quanto paga?", llm, [_Trecho()])
    assert r.encontrou and "inscrição até 15/01/2027" in r.resposta


def test_sem_ia_lista_pelo_codigo_e_avisa(banco: psycopg.Connection) -> None:
    from app.llm.base import SemIA

    saiu = _Trecho(texto="A Secretaria convoca os aprovados no concurso público para professor da rede municipal.")
    r, _ = _perguntar(banco, "concurso de professor em maceio", SemIA(), [saiu])
    assert r.encontrou and "limite de IA de hoje acabou" in r.resposta and "• " in r.resposta
    r, _ = _perguntar(banco, "concurso de astronauta em maceio", SemIA(), [saiu])
    assert not r.encontrou and "não quer dizer que não saiu" in r.resposta
    r, _ = _perguntar(banco, "receita de bolo em maceio", SemIA(), [saiu])
    assert not r.encontrou and "Só respondo" in (r.titulo or "")


def test_lista_do_estado_varia_as_cidades(banco: psycopg.Connection) -> None:
    from app.llm.base import SemIA

    texto = "A Secretaria convoca os aprovados no processo seletivo nº 00{} para professor da rede municipal."
    trechos = [_Trecho(id=n, texto=texto.format(n), link=f"https://exemplo.org/{n}.pdf") for n in (1, 2, 3)]
    trechos.append(_Trecho(id=4, texto=texto.format(4), municipio="Viçosa", data=date(2026, 12, 1)))
    r, _ = _perguntar(banco, "concurso em alagoas", SemIA(), trechos)
    assert [f.municipio for f in r.fontes][:2] == ["Maceió", "Viçosa"]
