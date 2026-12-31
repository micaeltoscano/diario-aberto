"""Testes de detecção de município/UF na pergunta, modos simples/grafo e POST /perguntas."""

from dataclasses import dataclass
from datetime import date
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agente import (
    MENSAGEM_SEM_DIARIOS,
    ReescritaConsultaLLM,
    detectar_municipio_e_uf,
    responder,
)
from app.agente.responder import AfirmacaoLLM, RespostaEstruturadaLLM
from app.api.main import app, obter_funcao_busca, obter_llm
from app.coleta.municipios import registrar_municipio
from app.db import obter_conexao
from app.llm import LLMFalso
from app.llm.base import RespostaLLM
from app.migrar import aplicar_migracoes


@dataclass
class _TrechoFalso:
    id: int
    texto: str
    similaridade: float
    municipio: str
    data: date
    pagina: int
    link: str
    uf: str = "AL"


def _semear_municipios(conexao: Any) -> None:
    dados = [
        ("2704302", "Maceió", "AL", "querido_diario"),
        ("2507507", "João Pessoa", "PB", None),
        ("2510808", "Patos", "PB", "sigpub"),
        ("2513406", "Santa Luzia", "PB", "sigpub"),
        ("3157807", "Santa Luzia", "MG", None),
        ("2110039", "Santa Luzia", "MA", None),
        ("2929800", "Saúde", "BA", None),
        ("3549904", "São José dos Campos", "SP", None),
        ("4216602", "São José", "SC", None),
        ("3550308", "São Paulo", "SP", None),
        ("3509502", "Campinas", "SP", None),
        ("4205456", "Forquilhinha", "SC", "dom_sc"),
        ("2800308", "Aracaju", "SE", None),
        ("1501402", "Belém", "PA", None),
    ]
    for codigo, nome, uf, fonte in dados:
        registrar_municipio(conexao, codigo, nome, uf, fonte)


def _inserir_diario(conexao: Any, territorio_id: str, municipio: str, uf: str, hash_: str) -> None:
    conexao.execute(
        """
        INSERT INTO diarios (territorio_id, municipio, uf, fonte, data, url, hash, situacao)
        VALUES (%s, %s, %s, 'teste', '2026-12-20', 'https://exemplo.org/d.pdf', %s, 'processado')
        """,
        (territorio_id, municipio, uf, hash_),
    )


def test_deteccao_simples_sem_acento_caixa_e_nome_inteiro(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)
        _inserir_diario(conexao, "2704302", "Maceió", "AL", "h-maceio")
        _inserir_diario(conexao, "2510808", "Patos", "PB", "h-patos")

        # Sem acento e em minúsculas.
        det = detectar_municipio_e_uf(conexao, "teve concurso em maceio?")
        assert det.territorio_ids == ["2704302"]
        assert det.uf == "AL"
        assert det.municipio_sem_dados is None

        # Palavra maior contendo "patos" não pode casar como Patos/PB.
        det_sub = detectar_municipio_e_uf(conexao, "compra de sapatos para servidores")
        assert det_sub.territorio_ids is None
        assert det_sub.uf is None

        # Nome composto mais longo vence o prefixo mais curto.
        det_longo = detectar_municipio_e_uf(
            conexao, "edital em sao jose dos campos hoje"
        )
        assert det_longo.municipio_sem_dados is not None
        assert det_longo.municipio_sem_dados.codigo_ibge == "3549904"


def test_deteccao_com_uf_sigla_e_nome_por_extenso(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)
        _inserir_diario(conexao, "2513406", "Santa Luzia", "PB", "h-sl-pb")
        _inserir_diario(conexao, "3157807", "Santa Luzia", "MG", "h-sl-mg")

        # Sigla PB desambigua mesmo com dois estados tendo dados.
        det_sigla = detectar_municipio_e_uf(conexao, "concurso em Santa Luzia - PB")
        assert det_sigla.territorio_ids == ["2513406"]
        assert det_sigla.uf == "PB"

        # Nome por extenso da UF ("Paraíba") desambigua também.
        det_extenso = detectar_municipio_e_uf(
            conexao, "houve edital em santa luzia na paraiba?"
        )
        assert det_extenso.territorio_ids == ["2513406"]
        assert det_extenso.uf == "PB"

        # Sigla minúscula acoplada com barra funciona.
        det_barra = detectar_municipio_e_uf(conexao, "processo seletivo aracaju/se")
        assert det_barra.municipio_sem_dados is not None
        assert det_barra.municipio_sem_dados.codigo_ibge == "2800308"

        # "para" preposição e "se" conjunção não viram UF PA/SE.
        det_prep = detectar_municipio_e_uf(
            conexao, "se houver concurso para enfermagem, me avise"
        )
        assert det_prep.territorio_ids is None
        assert det_prep.uf is None

        # "Pará" com acento ou após "estado do" vira UF PA.
        det_para = detectar_municipio_e_uf(conexao, "concursos no Pará")
        assert det_para.territorio_ids is None
        assert det_para.uf == "PA"


def test_deteccao_homonimos_comuns_e_nome_de_uf_que_eh_cidade(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)
        _inserir_diario(conexao, "3550308", "São Paulo", "SP", "h-sp")
        _inserir_diario(conexao, "3509502", "Campinas", "SP", "h-campinas")

        # "saúde" minúscula sem UF não deve virar Saúde/BA.
        det_comum = detectar_municipio_e_uf(conexao, "teve processo seletivo para saúde?")
        assert det_comum.territorio_ids is None
        assert det_comum.municipio_sem_dados is None

        # "Saúde/BA" explícito deve ser reconhecido como Saúde/BA (sem diários).
        det_explicito = detectar_municipio_e_uf(conexao, "edital de Saúde/BA")
        assert det_explicito.municipio_sem_dados is not None
        assert det_explicito.municipio_sem_dados.codigo_ibge == "2929800"

        # "Campinas, São Paulo" resolve para Campinas/SP.
        det_campinas = detectar_municipio_e_uf(conexao, "vagas em Campinas, São Paulo")
        assert det_campinas.territorio_ids == ["3509502"]
        assert det_campinas.uf == "SP"

        # "estado de São Paulo" filtra apenas pela UF SP.
        det_estado = detectar_municipio_e_uf(conexao, "concursos no estado de São Paulo")
        assert det_estado.territorio_ids is None
        assert det_estado.uf == "SP"

        # "em São Paulo" (sem "estado de") resolve para a cidade São Paulo/SP.
        det_cidade = detectar_municipio_e_uf(conexao, "concurso em São Paulo")
        assert det_cidade.territorio_ids == ["3550308"]
        assert det_cidade.uf == "SP"


def test_deteccao_ambigua_sem_uf(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)

        # 0 estados com dados -> não filtra e não enfileira.
        det_zero = detectar_municipio_e_uf(conexao, "concurso em Santa Luzia")
        assert det_zero.territorio_ids is None
        assert det_zero.municipio_sem_dados is None
        assert "ambíguo" in det_zero.detalhe
        assert "nenhum" in det_zero.detalhe

        # 1 estado com dados -> escolhe o único que tem dados no banco.
        _inserir_diario(conexao, "2513406", "Santa Luzia", "PB", "h-sl-pb")
        det_um = detectar_municipio_e_uf(conexao, "concurso em Santa Luzia")
        assert det_um.territorio_ids == ["2513406"]
        assert det_um.uf == "PB"
        assert det_um.municipio_sem_dados is None
        assert "ambíguo" in det_um.detalhe

        # 2 estados com dados -> não filtra e registra no passo.
        _inserir_diario(conexao, "3157807", "Santa Luzia", "MG", "h-sl-mg")
        det_dois = detectar_municipio_e_uf(conexao, "concurso em Santa Luzia")
        assert det_dois.territorio_ids is None
        assert det_dois.municipio_sem_dados is None
        assert "ambíguo" in det_dois.detalhe
        assert "2 com dados" in det_dois.detalhe


def test_deteccao_sem_municipio_e_multiplos_e_uf_incompativel(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)

        det_nada = detectar_municipio_e_uf(conexao, "houve concurso para professor?")
        assert det_nada.territorio_ids is None
        assert det_nada.uf is None
        assert det_nada.municipio_sem_dados is None

        det_multi = detectar_municipio_e_uf(conexao, "concursos em Maceió e Patos")
        assert det_multi.territorio_ids is None
        assert det_multi.municipio_sem_dados is None
        assert "múltiplos" in det_multi.detalhe

        # Maceió não existe na PB -> não deve filtrar Maceió/AL.
        det_errado = detectar_municipio_e_uf(conexao, "concurso em Maceió/PB")
        assert det_errado.territorio_ids is None
        assert det_errado.uf == "PB"
        assert det_errado.municipio_sem_dados is None


@pytest.mark.parametrize("modo", ["simples", "grafo"])
def test_agente_municipio_sem_dados_entra_na_fila_sem_chamar_llm(
    url_banco_teste: str,
    modo: str,
) -> None:
    aplicar_migracoes(url_banco_teste)
    llm = LLMFalso()
    buscas_chamadas = 0

    def _buscar_falso(*_args: Any, **_kwargs: Any) -> list[_TrechoFalso]:
        nonlocal buscas_chamadas
        buscas_chamadas += 1
        return []

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)
        resultado = responder(
            conexao,
            "Saiu edital em João Pessoa na Paraíba?",
            llm=llm,
            modo=modo,
            funcao_busca=_buscar_falso,
        )
        pedido = conexao.execute(
            "SELECT territorio_id, pedidos, atendido_em FROM pedidos_municipio"
        ).fetchone()
        consulta = conexao.execute(
            "SELECT encontrou, resposta, modelo, modo, passos FROM consultas"
        ).fetchone()

    esperado = MENSAGEM_SEM_DIARIOS.format(nome="João Pessoa", uf="PB")
    assert resultado.encontrou is False
    assert resultado.resposta == esperado
    assert resultado.fontes == []
    assert llm.chamadas == []
    assert buscas_chamadas == 0
    assert pedido == ("2507507", 1, None)
    assert consulta[0] is False
    assert consulta[1] == esperado
    assert consulta[2] is None
    assert consulta[3] == modo
    assert [p["passo"] for p in consulta[4]] == ["interpretar", "fila_pedidos"]


def test_grafo_passa_e_preserva_territorio_ids_e_uf_na_reescrita(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    chamadas_busca: list[tuple[str, Any, Any]] = []

    def _buscar_falso(_conn: Any, consulta: str, **kwargs: Any) -> list[_TrechoFalso]:
        chamadas_busca.append(
            (consulta, kwargs.get("territorio_ids"), kwargs.get("uf"))
        )
        if len(chamadas_busca) == 1:
            return [
                _TrechoFalso(
                    id=1,
                    texto="Irrelevante",
                    similaridade=0.2,
                    municipio="Patos",
                    data=date(2026, 12, 20),
                    pagina=2,
                    link="https://exemplo.org/patos.pdf",
                    uf="PB",
                )
            ]
        return [
            _TrechoFalso(
                id=2,
                texto="Edital de enfermagem em Patos/PB.",
                similaridade=0.9,
                municipio="Patos",
                data=date(2026, 12, 20),
                pagina=4,
                link="https://exemplo.org/patos.pdf",
                uf="PB",
            )
        ]

    class _LLMSeq:
        modelo = "falso-seq"

        def __init__(self) -> None:
            self.itens = [
                RespostaLLM(
                    dados=ReescritaConsultaLLM(consulta="edital enfermagem"),
                    modelo="falso-seq",
                    tokens_entrada=20,
                    tokens_saida=10,
                    custo=0.0,
                ),
                RespostaLLM(
                    dados=RespostaEstruturadaLLM(
                        afirmacoes=[
                            AfirmacaoLLM(
                                texto="Saiu edital de enfermagem em Patos.",
                                trecho_id=2,
                                citacao="Edital de enfermagem em Patos/PB",
                            )
                        ],
                    ),
                    modelo="falso-seq",
                    tokens_entrada=30,
                    tokens_saida=15,
                    custo=0.0,
                ),
            ]

        def gerar_json(self, _s: str, _u: str, _e: type[Any]) -> RespostaLLM[Any]:
            return self.itens.pop(0)

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)
        _inserir_diario(conexao, "2510808", "Patos", "PB", "h-patos")
        resultado = responder(
            conexao,
            "Tem concurso em Patos?",
            llm=_LLMSeq(),
            modo="grafo",
            funcao_busca=_buscar_falso,
        )

    assert resultado.encontrou is True
    assert resultado.fontes[0].municipio == "Patos"
    assert len(chamadas_busca) == 2
    assert chamadas_busca[0][1:] == (["2510808"], "PB")
    assert chamadas_busca[1] == ("edital enfermagem", ["2510808"], "PB")


def test_post_perguntas_campos_opcionais_invalidos_retornam_422_sem_consumir_cota(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("SAL_IP", "sal-teste-422")
    monkeypatch.setenv("LIMITE_PERGUNTAS_POR_IP_HORA", "1")

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)

    app.dependency_overrides[obter_llm] = lambda: LLMFalso()
    try:
        cliente = TestClient(app)

        # Formato inválido de código IBGE e UF.
        for payload in (
            {"pergunta": "tem concurso?", "municipio": "123"},
            {"pergunta": "tem concurso?", "municipio": "abcdefg"},
            {"pergunta": "tem concurso?", "municipio": ""},
            {"pergunta": "tem concurso?", "municipio": 2704302},
            {"pergunta": "tem concurso?", "uf": "XX"},
            {"pergunta": "tem concurso?", "uf": ""},
            {"pergunta": "tem concurso?", "uf": "P"},
            # Código IBGE válido mas inexistente em `municipios`.
            {"pergunta": "tem concurso?", "municipio": "9999999"},
            # Maceió (AL) com UF PB.
            {"pergunta": "tem concurso?", "municipio": "2704302", "uf": "PB"},
        ):
            resp = cliente.post("/perguntas", json=payload)
            assert resp.status_code == 422, f"Esperado 422 para {payload!r}, veio {resp.status_code}"

        # Nenhuma das requisições inválidas acima consumiu a cota de IP.
        with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
            linhas_limite = conexao.execute("SELECT COUNT(*) FROM uso_limite_ip").fetchone()[0]
        assert linhas_limite == 0

        # Agora envia uma válida para município sem dados: entra na fila, não chama LLM e conta na cota.
        r_fila = cliente.post(
            "/perguntas",
            json={"pergunta": "tem concurso?", "municipio": "2507507", "uf": "pb"},
        )
        assert r_fila.status_code == 200
        dados = r_fila.json()
        assert dados["encontrou"] is False
        assert dados["resposta"] == MENSAGEM_SEM_DIARIOS.format(nome="João Pessoa", uf="PB")

        # Segunda requisição do mesmo IP com limite=1 deve retornar 429.
        r_bloqueada = cliente.post(
            "/perguntas",
            json={"pergunta": "outra pergunta?", "municipio": "2507507"},
        )
        assert r_bloqueada.status_code == 429
    finally:
        app.dependency_overrides.clear()


def test_post_perguntas_com_municipio_e_uf_validos_filtra_busca(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    monkeypatch.setenv("SAL_IP", "sal-teste-valido")

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        _semear_municipios(conexao)
        _inserir_diario(conexao, "2510808", "Patos", "PB", "h-patos")

    recebido: list[tuple[Any, Any]] = []

    def _buscar(_conn: Any, _pergunta: str, **kwargs: Any) -> list[_TrechoFalso]:
        recebido.append((kwargs.get("territorio_ids"), kwargs.get("uf")))
        return [
            _TrechoFalso(
                id=7,
                texto="Processo seletivo para professor.",
                similaridade=0.92,
                municipio="Patos",
                data=date(2026, 12, 20),
                pagina=3,
                link="https://exemplo.org/patos.pdf",
                uf="PB",
            )
        ]

    llm = LLMFalso(
        responder=lambda _s, _u, _e: {
            "afirmacoes": [
                {
                    "texto": "Há processo seletivo para professor em Patos.",
                    "trecho_id": 7,
                    "citacao": "Processo seletivo para professor",
                }
            ],
        }
    )
    app.dependency_overrides[obter_llm] = lambda: llm
    app.dependency_overrides[obter_funcao_busca] = lambda: _buscar
    try:
        cliente = TestClient(app)
        resp = cliente.post(
            "/perguntas",
            json={"pergunta": "teve seleção para professor?", "municipio": "2510808"},
        )
    finally:
        app.dependency_overrides.clear()

    assert resp.status_code == 200
    assert recebido == [(["2510808"], "PB")]
    dados = resp.json()
    assert dados["encontrou"] is True
    assert dados["fontes"][0]["municipio"] == "Patos"
