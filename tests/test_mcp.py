"""Testes do servidor MCP (cliente real em memória e por stdio)."""

from __future__ import annotations

import json
import os
import sys
from datetime import date
from functools import partial
from pathlib import Path
from typing import Any

import anyio
import psycopg
import pytest
from mcp import StdioServerParameters
from mcp.client import Client

from app.agente.responder import AVISO_NAO_SUBSTITUI, MENSAGEM_NAO_ENCONTREI
from app.busca.buscar import buscar as buscar_real
from app.config import Configuracoes
from app.db import obter_conexao
from app.llm import ErroLLM, LLMFalso
from app.mcp.servidor import criar_servidor_mcp
from app.migrar import aplicar_migracoes

MODELO_TESTE = "modelo-teste"
RAIZ_PROJETO = str(Path(__file__).resolve().parent.parent)


def _vetor(valor_x: float, valor_y: float) -> list[float]:
    v = [0.0] * 256
    v[0] = valor_x
    v[1] = valor_y
    return v


def _vetor_sql(vetor: list[float]) -> str:
    return "[" + ",".join(str(x) for x in vetor) + "]"


def _popular_banco_teste(url_banco: str) -> None:
    aplicar_migracoes(url_banco)
    with obter_conexao(url_banco) as conexao:
        diario_1 = conexao.execute(
            """
            INSERT INTO diarios (
                territorio_id, municipio, data, edicao, extra, url, hash, situacao
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                "2704302",
                "Maceió",
                date(2026, 2, 10),
                "100",
                False,
                "https://exemplo.org/diario-100.pdf",
                "hash-mcp-1",
                "indexado",
            ),
        ).fetchone()[0]
        pagina_1 = conexao.execute(
            """
            INSERT INTO paginas (diario_id, numero)
            VALUES (%s, %s)
            RETURNING id
            """,
            (diario_1, 14),
        ).fetchone()[0]
        conexao.execute(
            """
            INSERT INTO trechos (pagina_id, ordem, texto, embedding_256, modelo_embedding)
            VALUES (%s, %s, %s, %s::halfvec(256), %s)
            """,
            (
                pagina_1,
                0,
                "Edital de concurso para enfermagem. Responsável CPF 123.456.789-00.",
                _vetor_sql(_vetor(1.0, 0.0)),
                MODELO_TESTE,
            ),
        )

        diario_2 = conexao.execute(
            """
            INSERT INTO diarios (
                territorio_id, municipio, data, edicao, extra, url, hash, situacao
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            RETURNING id
            """,
            (
                "2704302",
                "Maceió",
                date(2026, 3, 20),
                "120",
                False,
                "https://exemplo.org/diario-120.pdf",
                "hash-mcp-2",
                "indexado",
            ),
        ).fetchone()[0]
        pagina_2 = conexao.execute(
            """
            INSERT INTO paginas (diario_id, numero)
            VALUES (%s, %s)
            RETURNING id
            """,
            (diario_2, 5),
        ).fetchone()[0]
        conexao.execute(
            """
            INSERT INTO trechos (pagina_id, ordem, texto, embedding_256, modelo_embedding)
            VALUES (%s, %s, %s, %s::halfvec(256), %s)
            """,
            (
                pagina_2,
                0,
                "Aviso de pregão eletrônico para material de escritório.",
                _vetor_sql(_vetor(0.0, 1.0)),
                MODELO_TESTE,
            ),
        )
        conexao.commit()


def _config_teste(url_banco: str) -> Configuracoes:
    return Configuracoes(
        _env_file=None,
        DATABASE_URL=url_banco,
        LLM_PROVEDOR="falso",
        LIMIAR_SIMILARIDADE=0.5,
        TAMANHO_MAX_PERGUNTA=200,
    )


def _dados_tool(resultado: Any) -> dict[str, Any]:
    if resultado.structured_content is not None:
        return dict(resultado.structured_content)
    return json.loads(resultado.content[0].text)


def _afirmacao_do_primeiro_trecho(usuario: str, texto: str) -> dict[str, Any]:
    """Afirmação que cita a primeira linha do primeiro trecho do prompt (citação literal)."""
    trecho_id = int(usuario.split("[id=")[1].split(" ")[0])
    primeira_linha = usuario.split("[id=", 1)[1].split("\n", 1)[1].split("\n", 1)[0]
    return {"texto": texto, "trecho_id": trecho_id, "citacao": primeira_linha}


def test_mcp_em_memoria_lista_e_chama_duas_ferramentas(url_banco_teste: str) -> None:
    _popular_banco_teste(url_banco_teste)
    busca_injetada = partial(
        buscar_real,
        modelo=MODELO_TESTE,
        gerar_pergunta=lambda _p: _vetor(1.0, 0.0),
    )
    llm = LLMFalso(
        responder=lambda _s, usuario, _e: {
            "afirmacoes": [
                _afirmacao_do_primeiro_trecho(
                    usuario, "Saiu edital de enfermagem (CPF 123.456.789-00)."
                )
            ],
        }
    )
    servidor = criar_servidor_mcp(
        obter_config=lambda: _config_teste(url_banco_teste),
        obter_llm_fn=lambda _cfg: llm,
        funcao_busca=busca_injetada,
    )

    async def executar() -> None:
        async with Client(servidor) as cliente:
            listagem = await cliente.list_tools()
            nomes = {t.name for t in listagem.tools}
            assert nomes == {"buscar_diarios", "perguntar"}
            for ferramenta in listagem.tools:
                assert ferramenta.annotations is not None
                assert ferramenta.annotations.read_only_hint is True
                assert ferramenta.annotations.destructive_hint is False

            # 1) buscar_diarios com filtro de data e ocultação de CPF
            res_busca = await cliente.call_tool(
                "buscar_diarios",
                {
                    "pergunta": "concurso enfermagem CPF 999.888.777-66",
                    "data_inicio": "2026-02-01",
                    "data_fim": "2026-02-28",
                    "limite": 3,
                },
            )
            assert res_busca.is_error is False
            dados_busca = _dados_tool(res_busca)
            assert dados_busca["total"] == 1
            item = dados_busca["resultados"][0]
            assert item["municipio"] == "Maceió"
            assert item["data"] == "2026-02-10"
            assert item["pagina"] == 14
            assert item["link"] == "https://exemplo.org/diario-100.pdf"
            assert "123.456.789-00" not in item["trecho"]
            assert "[CPF ocultado]" in item["trecho"]
            assert dados_busca["aviso"] == AVISO_NAO_SUBSTITUI

            # 2) perguntar reutilizando responder_pergunta
            res_pergunta = await cliente.call_tool(
                "perguntar",
                {"pergunta": "Teve edital de enfermagem? CPF 999.888.777-66"},
            )
            assert res_pergunta.is_error is False
            dados_pergunta = _dados_tool(res_pergunta)
            assert dados_pergunta["encontrou"] is True
            assert "123.456.789-00" not in dados_pergunta["resposta"]
            assert len(dados_pergunta["fontes"]) == 1
            assert dados_pergunta["fontes"][0]["pagina"] == 14
            assert dados_pergunta["fontes"][0]["link"] == "https://exemplo.org/diario-100.pdf"
            assert "123.456.789-00" not in dados_pergunta["fontes"][0]["trecho"]
            assert dados_pergunta["aviso"] == AVISO_NAO_SUBSTITUI

    anyio.run(executar)


    with obter_conexao(url_banco_teste) as conexao:
        linha = conexao.execute(
            "SELECT pergunta, resposta, encontrou FROM consultas"
        ).fetchone()
    assert linha is not None
    assert "999.888.777-66" not in linha[0]
    assert "123.456.789-00" not in linha[1]
    assert linha[2] is True


def test_mcp_perguntar_nao_encontrei_e_llm_indisponivel(url_banco_teste: str) -> None:
    _popular_banco_teste(url_banco_teste)
    busca_sem_aderencia = partial(
        buscar_real,
        modelo=MODELO_TESTE,
        gerar_pergunta=lambda _p: _vetor(0.0, 0.0),
    )
    def _responder_nao_encontrei(_s: str, _u: str, esquema: type[Any]) -> dict[str, Any]:
        if "consulta" in esquema.model_fields:
            return {"consulta": "assunto alternativo"}
        return {"afirmacoes": []}

    servidor_nao_encontrei = criar_servidor_mcp(
        obter_config=lambda: _config_teste(url_banco_teste),
        obter_llm_fn=lambda _cfg: LLMFalso(responder=_responder_nao_encontrei),
        funcao_busca=busca_sem_aderencia,
    )

    busca_com_trecho = partial(
        buscar_real,
        modelo=MODELO_TESTE,
        gerar_pergunta=lambda _p: _vetor(1.0, 0.0),
    )
    servidor_llm_erro = criar_servidor_mcp(
        obter_config=lambda: _config_teste(url_banco_teste),
        obter_llm_fn=lambda _cfg: LLMFalso(erro=ErroLLM("segredo_interno_api")),
        funcao_busca=busca_com_trecho,
    )

    async def executar() -> None:
        async with Client(servidor_nao_encontrei) as cliente:
            res = await cliente.call_tool("perguntar", {"pergunta": "assunto inexistente"})
            assert res.is_error is False
            dados = _dados_tool(res)
            assert dados["encontrou"] is False
            assert dados["resposta"] == MENSAGEM_NAO_ENCONTREI
            assert dados["fontes"] == []

        async with Client(servidor_llm_erro) as cliente:
            res = await cliente.call_tool("perguntar", {"pergunta": "edital enfermagem"})
            assert res.is_error is False
            dados = _dados_tool(res)
            assert dados["erro"] == "llm_indisponivel"
            assert "segredo_interno_api" not in json.dumps(dados)
            assert len(dados["trechos"]) >= 1
            assert "123.456.789-00" not in dados["trechos"][0]["trecho"]

    anyio.run(executar)



def test_mcp_erros_claros_sem_detalhes_internos(url_banco_teste: str) -> None:
    def fabrica_quebrada(_url: str) -> Any:
        raise psycopg.OperationalError("postgresql://usuario:SENHA_SUPER_SECRETA@host/db")

    servidor = criar_servidor_mcp(
        obter_config=lambda: _config_teste(url_banco_teste),
        obter_llm_fn=lambda _cfg: LLMFalso(),
        fabrica_conexao=fabrica_quebrada,
    )

    async def executar() -> None:
        async with Client(servidor) as cliente:
            vazia = await cliente.call_tool("buscar_diarios", {"pergunta": "   "})
            assert vazia.is_error is True
            assert "vazia" in vazia.content[0].text

            data_ruim = await cliente.call_tool(
                "buscar_diarios",
                {"pergunta": "concurso", "data_inicio": "10/02/2026"},
            )
            assert data_ruim.is_error is True
            assert "AAAA-MM-DD" in data_ruim.content[0].text

            intervalo_invertido = await cliente.call_tool(
                "buscar_diarios",
                {
                    "pergunta": "concurso",
                    "data_inicio": "2026-03-01",
                    "data_fim": "2026-02-01",
                },
            )
            assert intervalo_invertido.is_error is True
            assert "posterior" in intervalo_invertido.content[0].text

            limite_ruim = await cliente.call_tool(
                "buscar_diarios",
                {"pergunta": "concurso", "limite": 50},
            )
            assert limite_ruim.is_error is True
            assert "limite" in limite_ruim.content[0].text

            erro_banco = await cliente.call_tool("perguntar", {"pergunta": "edital"})
            assert erro_banco.is_error is True
            texto = erro_banco.content[0].text
            assert "banco de dados" in texto.lower()
            assert "SENHA_SUPER_SECRETA" not in texto

    anyio.run(executar)



def test_mcp_stdio_real_sem_sombrear_pacote_e_chamando_ferramentas(
    url_banco_teste: str,
) -> None:
    _popular_banco_teste(url_banco_teste)

    # 1) Processo real `python -m app.mcp` (garante que app/mcp não sombreia o SDK mcp).
    env_padrao = {
        **os.environ,
        "DATABASE_URL": url_banco_teste,
        "LLM_PROVEDOR": "falso",
        "PYTHONPATH": RAIZ_PROJETO,
    }
    params_padrao = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp"],
        cwd=RAIZ_PROJETO,
        env=env_padrao,
    )

    # 2) Mesmo servidor MCP por stdio com busca determinística e LLM falso sem baixar modelo.
    codigo_stdio = f"""
import os
from functools import partial
from app.busca.buscar import buscar as buscar_real
from app.config import Configuracoes
from app.llm import LLMFalso
from app.mcp.servidor import criar_servidor_mcp

def _vetor(x):
    v = [0.0] * 256
    v[0] = x
    return v

servidor = criar_servidor_mcp(
    obter_config=lambda: Configuracoes(
        _env_file=None,
        DATABASE_URL=os.environ["DATABASE_URL"],
        LLM_PROVEDOR="falso",
        LIMIAR_SIMILARIDADE=0.5,
    ),
    obter_llm_fn=lambda _cfg: LLMFalso(
        responder=lambda _s, u, _e: {{
            "afirmacoes": [{{
                "texto": "Enfermagem encontrada.",
                "trecho_id": int(u.split("[id=")[1].split(" ")[0]),
                "citacao": u.split("[id=")[1].split("\\n")[1],
            }}],
        }}
    ),
    funcao_busca=partial(
        buscar_real,
        modelo={MODELO_TESTE!r},
        gerar_pergunta=lambda _p: _vetor(1.0),
    ),
)
servidor.run(transport="stdio")
"""
    params_integrado = StdioServerParameters(
        command=sys.executable,
        args=["-c", codigo_stdio],
        cwd=RAIZ_PROJETO,
        env=env_padrao,
    )

    async def executar() -> None:
        async with Client(params_padrao) as cliente:
            listagem = await cliente.list_tools()
            assert {t.name for t in listagem.tools} == {"buscar_diarios", "perguntar"}
            for ferramenta in listagem.tools:
                assert ferramenta.annotations is not None
                assert ferramenta.annotations.read_only_hint is True

        async with Client(params_integrado) as cliente:
            listagem = await cliente.list_tools()
            assert {t.name for t in listagem.tools} == {"buscar_diarios", "perguntar"}

            res_busca = await cliente.call_tool(
                "buscar_diarios",
                {
                    "pergunta": "enfermagem",
                    "data_inicio": "2026-02-01",
                    "data_fim": "2026-02-28",
                    "limite": 2,
                },
            )
            assert res_busca.is_error is False
            dados_busca = _dados_tool(res_busca)
            assert dados_busca["total"] == 1
            assert "[CPF ocultado]" in dados_busca["resultados"][0]["trecho"]
            assert "123.456.789-00" not in dados_busca["resultados"][0]["trecho"]

            res_pergunta = await cliente.call_tool(
                "perguntar",
                {"pergunta": "Saiu edital de enfermagem?"},
            )
            assert res_pergunta.is_error is False
            dados_pergunta = _dados_tool(res_pergunta)
            assert dados_pergunta["encontrou"] is True
            assert dados_pergunta["fontes"][0]["pagina"] == 14

    anyio.run(executar)


def test_mcp_repassa_agente_modo_para_responder(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _popular_banco_teste(url_banco_teste)
    busca_injetada = partial(
        buscar_real,
        modelo=MODELO_TESTE,
        gerar_pergunta=lambda _p: _vetor(1.0, 0.0),
    )
    llm = LLMFalso(
        responder=lambda _s, usuario, _e: {
            "afirmacoes": [
                _afirmacao_do_primeiro_trecho(usuario, "Saiu edital de enfermagem.")
            ],
        }
    )

    # 1) Padrão (sem agente_modo e sem AGENTE_MODO): usa "grafo".
    monkeypatch.delenv("AGENTE_MODO", raising=False)
    servidor_padrao = criar_servidor_mcp(
        obter_config=lambda: _config_teste(url_banco_teste),
        obter_llm_fn=lambda _cfg: llm,
        funcao_busca=busca_injetada,
    )

    # 2) Via variável de ambiente AGENTE_MODO="simples".
    servidor_env_simples = criar_servidor_mcp(
        obter_config=lambda: _config_teste(url_banco_teste),
        obter_llm_fn=lambda _cfg: llm,
        funcao_busca=busca_injetada,
    )

    # 3) Via atributo config.agente_modo (tem precedência sobre o ambiente).
    class _ConfigComModo:
        def __init__(self, base: Configuracoes, agente_modo: str) -> None:
            self._base = base
            self.agente_modo = agente_modo

        def __getattr__(self, nome: str) -> Any:
            return getattr(self._base, nome)

    servidor_cfg_simples = criar_servidor_mcp(
        obter_config=lambda: _ConfigComModo(_config_teste(url_banco_teste), "simples"),
        obter_llm_fn=lambda _cfg: llm,
        funcao_busca=busca_injetada,
    )

    servidor_invalido = criar_servidor_mcp(
        obter_config=lambda: _ConfigComModo(_config_teste(url_banco_teste), "invalido"),
        obter_llm_fn=lambda _cfg: llm,
        funcao_busca=busca_injetada,
    )

    async def executar() -> None:
        async with Client(servidor_padrao) as cliente:
            res = await cliente.call_tool("perguntar", {"pergunta": "enfermagem padrão"})
            assert res.is_error is False
            assert _dados_tool(res)["encontrou"] is True

        monkeypatch.setenv("AGENTE_MODO", "simples")
        async with Client(servidor_env_simples) as cliente:
            res = await cliente.call_tool("perguntar", {"pergunta": "enfermagem env simples"})
            assert res.is_error is False
            assert _dados_tool(res)["encontrou"] is True

        monkeypatch.setenv("AGENTE_MODO", "grafo")
        async with Client(servidor_cfg_simples) as cliente:
            res = await cliente.call_tool("perguntar", {"pergunta": "enfermagem cfg simples"})
            assert res.is_error is False
            assert _dados_tool(res)["encontrou"] is True

        async with Client(servidor_invalido) as cliente:
            res = await cliente.call_tool("perguntar", {"pergunta": "enfermagem invalido"})
            assert res.is_error is True
            assert "modo" in res.content[0].text.lower()

    anyio.run(executar)

    with obter_conexao(url_banco_teste) as conexao:
        modos = conexao.execute(
            "SELECT pergunta, modo FROM consultas ORDER BY id"
        ).fetchall()
    assert modos == [
        ("enfermagem padrão", "grafo"),
        ("enfermagem env simples", "simples"),
        ("enfermagem cfg simples", "simples"),
    ]
