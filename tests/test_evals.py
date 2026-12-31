"""Testes dos utilitários de avaliação em evals/ (validar, avaliar e calibrar)."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.agente.responder import Fonte, ResultadoPergunta
from app.busca.buscar import Trecho
from app.config import Configuracoes
from app.db import obter_conexao
from app.llm.falso import LLMFalso
from app.migrar import aplicar_migracoes
from evals.avaliar import (
    DATA_REFERENCIA_FIXA,
    avaliar_busca,
    avaliar_completa,
    chaves_paginas_aceitas,
    salvar_resultado,
)
from evals.calibrar import sugerir_limiar
from evals.validar import (
    carregar_perguntas,
    normalizar_espacos,
    normalizar_texto_comparacao,
    validar_perguntas,
)


def _item_com_resposta(
    item_id: str,
    *,
    diario_id: int = 1,
    data_str: str = "2026-12-01",
    pagina: int = 3,
    link: str = "https://exemplo.org/diario.pdf",
    evidencia: str = "prazo máximo de 30 dias",
    paginas_aceitas: list[dict[str, Any]] | None = None,
    pergunta: str = "Qual é o prazo?",
) -> dict[str, Any]:
    return {
        "id": item_id,
        "categoria": "concurso_publico",
        "pergunta": pergunta,
        "tem_resposta": True,
        "resposta_esperada": "30 dias.",
        "diario_id": diario_id,
        "data": data_str,
        "pagina": pagina,
        "link": link,
        "evidencia": evidencia,
        "paginas_aceitas": paginas_aceitas or [],
        "conferida_pelo_micael": False,
    }


def _item_sem_resposta(item_id: str, pergunta: str = "Qual é o valor da taxa?") -> dict[str, Any]:
    return {
        "id": item_id,
        "categoria": "sem_resposta",
        "pergunta": pergunta,
        "tem_resposta": False,
        "resposta_esperada": "Não encontrei essa informação nos diários consultados.",
        "diario_id": None,
        "data": None,
        "pagina": None,
        "link": None,
        "evidencia": None,
        "paginas_aceitas": [],
        "conferida_pelo_micael": False,
    }


def _preparar_banco(url_banco_teste: str) -> tuple[int, int]:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste) as conn:
        diario_1 = conn.execute(
            """
            INSERT INTO diarios (territorio_id, municipio, data, edicao, extra, url, hash, situacao)
            VALUES ('2704302', 'Maceió', '2026-12-01', '7500', FALSE, 'https://exemplo.org/diario.pdf', 'h1', 'processado')
            RETURNING id
            """
        ).fetchone()[0]
        diario_2 = conn.execute(
            """
            INSERT INTO diarios (territorio_id, municipio, data, edicao, extra, url, hash, situacao)
            VALUES ('2704302', 'Maceió', '2026-12-10', '7505', FALSE, 'https://exemplo.org/diario2.pdf', 'h2', 'processado')
            RETURNING id
            """
        ).fetchone()[0]
        p1 = conn.execute(
            "INSERT INTO paginas (diario_id, numero) VALUES (%s, %s) RETURNING id",
            (diario_1, 3),
        ).fetchone()[0]
        p2 = conn.execute(
            "INSERT INTO paginas (diario_id, numero) VALUES (%s, %s) RETURNING id",
            (diario_2, 7),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO trechos (pagina_id, ordem, texto) VALUES (%s, 0, %s)",
            (p1, "O edital define   prazo\nmáximo de 30   dias para posse."),
        )
        conn.execute(
            "INSERT INTO trechos (pagina_id, ordem, texto) VALUES (%s, 0, %s)",
            (p2, "Republicação com prazo máximo de 30 dias."),
        )
        conn.commit()
    return int(diario_1), int(diario_2)


def test_normalizar_espacos() -> None:
    assert normalizar_espacos("a   b\n\tc") == "a b c"


def test_normalizar_texto_comparacao() -> None:
    assert normalizar_texto_comparacao("procu-\nrador   legal") == "procurador legal"
    assert normalizar_texto_comparacao("prazo-\n  máximo\r\n de 30") == "prazomáximo de 30"
    assert normalizar_texto_comparacao("fazê- lo") == "fazê- lo"


def test_validar_perguntas_ok_e_erros(url_banco_teste: str) -> None:
    diario_1, diario_2 = _preparar_banco(url_banco_teste)
    perguntas = [
        _item_com_resposta(
            f"p{i:02d}",
            diario_id=diario_1 + 999,
            paginas_aceitas=[
                {
                    "diario_id": diario_2 + 999,
                    "data": "2026-12-10",
                    "pagina": 7,
                    "link": "https://exemplo.org/diario2.pdf",
                }
            ]
            if i == 1
            else [],
        )
        for i in range(1, 21)
    ] + [_item_sem_resposta(f"n{i:02d}") for i in range(1, 11)]

    with obter_conexao(url_banco_teste) as conn:
        # Mapeia por (data, link), mesmo quando diario_id diverge do banco.
        assert validar_perguntas(perguntas, conn) == []

        # Link inexistente e evidência inexistente em perguntas separadas.
        ruim = [dict(p) for p in perguntas]
        ruim[0] = _item_com_resposta(
            "p01",
            diario_id=diario_1,
            link="https://exemplo.org/errado.pdf",
        )
        ruim[1] = _item_com_resposta(
            "p02",
            diario_id=diario_1,
            evidencia="texto que nao existe na pagina",
        )
        erros = validar_perguntas(ruim, conn)
        assert any("link" in e for e in erros)
        assert any("evidencia" in e for e in erros)

        # Contagem errada
        erros_contagem = validar_perguntas(perguntas[:-1], conn)
        assert any("sem resposta" in e for e in erros_contagem)


def test_validar_evidencia_com_hifenizacao_quebra_linha(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    with obter_conexao(url_banco_teste) as conn:
        diario_id = conn.execute(
            """
            INSERT INTO diarios (territorio_id, municipio, data, edicao, extra, url, hash, situacao)
            VALUES ('2704302', 'Maceió', '2026-12-01', '7500', FALSE, 'https://exemplo.org/hifen.pdf', 'hh', 'processado')
            RETURNING id
            """
        ).fetchone()[0]
        pagina_id = conn.execute(
            "INSERT INTO paginas (diario_id, numero) VALUES (%s, %s) RETURNING id",
            (diario_id, 1),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO trechos (pagina_id, ordem, texto) VALUES (%s, 0, %s)",
            (pagina_id, "O candidato poderá comparecer por procu-\nrador habilitado."),
        )
        conn.commit()

        perguntas = [
            _item_com_resposta(
                "p01",
                diario_id=999,
                pagina=1,
                link="https://exemplo.org/hifen.pdf",
                evidencia="por procurador habilitado",
            ),
            _item_com_resposta(
                "p02",
                diario_id=999,
                pagina=1,
                link="https://exemplo.org/hifen.pdf",
                evidencia="por procu- rador habilitado",
            ),
        ]
        assert validar_perguntas(
            perguntas,
            conn,
            esperar_com_resposta=2,
            esperar_sem_resposta=0,
        ) == []


def test_carregar_perguntas_jsonl(tmp_path: Path) -> None:
    caminho = tmp_path / "amostra.jsonl"
    caminho.write_text(
        json.dumps(_item_com_resposta("p01"), ensure_ascii=False)
        + "\n"
        + json.dumps(_item_sem_resposta("p02"), ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    itens = carregar_perguntas(caminho)
    assert [i["id"] for i in itens] == ["p01", "p02"]


def test_avaliar_busca_metricas_e_periodo(url_banco_teste: str) -> None:
    _preparar_banco(url_banco_teste)
    chamadas_periodo: list[tuple[date | None, date | None]] = []

    def buscador_falso(conn, pergunta, data_inicio=None, data_fim=None, limite=5):
        chamadas_periodo.append((data_inicio, data_fim))
        if pergunta.startswith("Com resposta 1"):
            return [
                Trecho(1, "ruido", 0.71, "Maceió", date(2026, 12, 5), 1, "https://exemplo.org/outro.pdf"),
                Trecho(2, "ok", 0.68, "Maceió", date(2026, 12, 10), 7, "https://exemplo.org/diario2.pdf"),
            ]
        if pergunta.startswith("Com resposta 2"):
            return [
                Trecho(3, "errado", 0.42, "Maceió", date(2026, 12, 2), 9, "https://exemplo.org/errado.pdf"),
            ]
        return [
            Trecho(4, "nada", 0.31, "Maceió", date(2026, 12, 2), 4, "https://exemplo.org/errado.pdf"),
        ]

    perguntas = [
        _item_com_resposta(
            "p01",
            pergunta="Com resposta 1 neste mês?",
            paginas_aceitas=[
                {
                    "diario_id": 2,
                    "data": "2026-12-10",
                    "pagina": 7,
                    "link": "https://exemplo.org/diario2.pdf",
                }
            ],
        ),
        _item_com_resposta("p02", pergunta="Com resposta 2 sem período?"),
        _item_sem_resposta("p03", pergunta="Pergunta ausente"),
    ]

    with obter_conexao(url_banco_teste) as conn:
        resultado = avaliar_busca(
            conn,
            perguntas,
            limite=5,
            limiar=0.5,
            data_referencia=DATA_REFERENCIA_FIXA,
            funcao_busca=buscador_falso,
            modelo_embedding="modelo-teste",
        )

    assert chamadas_periodo[0] == (date(2026, 12, 1), date(2026, 12, 30))
    assert chamadas_periodo[1] == (None, None)
    assert resultado["resumo"]["pagina_certa_top_k"] == 1
    assert resultado["resumo"]["distribuicao_posicoes"] == {"2": 1}
    assert len(resultado["resumo"]["erros"]) == 1
    assert resultado["resumo"]["erros"][0]["id"] == "p02"
    assert ("2026-12-10", 7, "https://exemplo.org/diario2.pdf") in chaves_paginas_aceitas(perguntas[0])


def test_avaliar_completa_bloqueia_pago_e_faz_rollback(url_banco_teste: str) -> None:
    _preparar_banco(url_banco_teste)
    perguntas = [
        _item_com_resposta("p01", pergunta="Pergunta com resposta"),
        _item_sem_resposta("p02", pergunta="Pergunta sem resposta"),
    ]

    config_paga = Configuracoes(LLM_PROVEDOR="bedrock", LLM_MODELO="modelo-pago", DATABASE_URL=url_banco_teste)
    with obter_conexao(url_banco_teste) as conn:
        with pytest.raises(PermissionError, match="--confirmar-custo"):
            avaliar_completa(conn, perguntas, config=config_paga, modo="simples", confirmar_custo=False)

    def responder_que_faz_commit(conn, pergunta, *, llm, limiar_similaridade, modo, data_referencia):
        conn.execute(
            """
            INSERT INTO consultas (pergunta, resposta, encontrou, modelo, tempo_ms)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (pergunta, "sim", True, "falso", 10),
        )
        conn.commit()
        if "com resposta" in pergunta:
            return ResultadoPergunta(
                encontrou=True,
                resposta="Prazo de 30 dias.",
                fontes=[
                    Fonte(
                        municipio="Maceió",
                        data=date(2026, 12, 1),
                        pagina=3,
                        link="https://exemplo.org/diario.pdf",
                        trecho="prazo máximo de 30 dias",
                    )
                ],
            )
        return ResultadoPergunta(encontrou=False, resposta="Não encontrei.", fontes=[])

    config_falsa = Configuracoes(LLM_PROVEDOR="falso", LLM_MODELO="falso", DATABASE_URL=url_banco_teste)
    with obter_conexao(url_banco_teste) as conn:
        resultado = avaliar_completa(
            conn,
            perguntas,
            config=config_falsa,
            modo="grafo",
            llm=LLMFalso(modelo="falso"),
            funcao_responder=responder_que_faz_commit,
            modelo_embedding="modelo-teste",
        )
        total_consultas = conn.execute("SELECT count(*) FROM consultas").fetchone()[0]

    assert total_consultas == 0
    assert resultado["nao_mede_qualidade"] is True
    assert "NÃO mede qualidade" in resultado["aviso_qualidade"]
    assert resultado["resumo"]["fonte_certa"] == 1
    assert resultado["resumo"]["nao_encontrei_certo"] == 1
    assert resultado["resumo"]["quantidade_para_revisao_manual"] == 1


def test_salvar_resultado_nome_padronizado(tmp_path: Path) -> None:
    dados = {
        "etapa": "busca",
        "modo": "sem_llm",
        "configuracao": {"modelo_embedding": "google/embeddinggemma-300m"},
    }
    caminho = salvar_resultado(dados, tmp_path)
    assert caminho.exists()
    assert caminho.name.endswith("_busca_sem_llm_google-embeddinggemma-300m.json")


def test_calibrar_sugere_limiar_com_aviso() -> None:
    resultado_busca = {
        "etapa": "busca",
        "itens": [
            {"tem_resposta": True, "melhor_similaridade": 0.72},
            {"tem_resposta": True, "melhor_similaridade": 0.66},
            {"tem_resposta": False, "melhor_similaridade": 0.48},
            {"tem_resposta": False, "melhor_similaridade": 0.40},
        ],
    }
    rel = sugerir_limiar(resultado_busca)
    assert 0.48 < rel["limiar_sugerido"] < 0.66
    assert rel["com_resposta_aceitas"] == 2
    assert rel["sem_resposta_bloqueadas"] == 2
    assert "MESMA amostra" in rel["aviso"]


def test_avaliar_busca_registra_busca_modo_tempo_e_nome_arquivo(
    url_banco_teste: str,
    tmp_path: Path,
) -> None:
    from evals.avaliar import _ler_argumentos

    _preparar_banco(url_banco_teste)
    modos_recebidos: list[str] = []

    def buscador_com_modo(conn, pergunta, data_inicio=None, data_fim=None, limite=5, *, modo=None):
        modos_recebidos.append(modo)
        return [Trecho(1, "ok", 0.8, "Maceió", date(2026, 12, 1), 3, "https://exemplo.org/diario.pdf")]

    perguntas = [_item_com_resposta("p01", pergunta="Qual o prazo?")]

    with obter_conexao(url_banco_teste) as conn:
        resultado = avaliar_busca(
            conn,
            perguntas,
            limite=5,
            limiar=0.5,
            data_referencia=DATA_REFERENCIA_FIXA,
            funcao_busca=buscador_com_modo,
            modelo_embedding="google/embeddinggemma-300m",
            busca_modo="hibrida",
        )

    assert modos_recebidos == ["hibrida"]
    assert resultado["configuracao"]["busca_modo"] == "hibrida"
    assert "tempo_total_ms" in resultado["resumo"]
    assert "tempo_medio_ms" in resultado["resumo"]

    caminho = salvar_resultado(resultado, tmp_path)
    assert caminho.name.endswith("_busca_sem_llm_hibrida_google-embeddinggemma-300m.json")

    args = _ler_argumentos(["--etapa", "busca", "--busca-modo", "hibrida"])
    assert args.busca_modo == "hibrida"


def test_avaliar_completa_soma_custo_e_para_no_teto(url_banco_teste: str) -> None:
    _preparar_banco(url_banco_teste)
    perguntas = [_item_sem_resposta(f"p0{i}", pergunta=f"Pergunta {i}") for i in range(1, 4)]

    class RespostaFalsa:
        tokens_entrada = 1000
        tokens_saida = 100
        custo = 0.04

    class LLMPago:
        modelo = "pago-teste"

        def gerar_json(self, sistema, usuario, esquema):
            return RespostaFalsa()

    def responder_que_chama_llm(conn, pergunta, *, llm, limiar_similaridade, modo, data_referencia):
        llm.gerar_json("s", "u", object)
        return ResultadoPergunta(encontrou=False, resposta="Não encontrei.", fontes=[])

    config = Configuracoes(LLM_PROVEDOR="falso", DATABASE_URL=url_banco_teste)
    with obter_conexao(url_banco_teste) as conn:
        resultado = avaliar_completa(
            conn,
            perguntas,
            config=config,
            modo="simples",
            llm=LLMPago(),
            funcao_responder=responder_que_chama_llm,
            teto_custo=0.07,
        )

    resumo = resultado["resumo"]
    assert resumo["perguntas_avaliadas"] == 2
    assert resumo["interrompido_por_teto"] is True
    assert resumo["custo_total"] == pytest.approx(0.08)
    assert resumo["tokens_entrada"] == 2000 and resumo["tokens_saida"] == 200
    assert [item["custo"] for item in resultado["itens"]] == [pytest.approx(0.04)] * 2
