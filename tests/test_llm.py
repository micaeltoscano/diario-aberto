"""Testes da camada app/llm (fábrica, LLMFalso e LLMBedrock com cliente simulado)."""

import builtins
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from app.api.main import app
from app.config import Configuracoes
from app.llm import (
    MODELO_HAIKU_PADRAO,
    MODELO_NOVA_LITE_PADRAO,
    ErroLLM,
    LLMAnthropic,
    LLMBedrock,
    LLMFalso,
    criar_llm,
)
from app.llm.anthropic import calcular_custo_estimado as calcular_custo_anthropic
from app.llm.bedrock import calcular_custo_estimado


class _EsquemaSimples(BaseModel):
    resposta: str
    trechos_ids: list[int]


class _ClienteBedrockSimulado:
    """Imita o cliente boto3 bedrock-runtime sem acessar a AWS."""

    def __init__(self, resposta: dict[str, Any] | None = None, erro: Exception | None = None):
        self.resposta = resposta
        self.erro = erro
        self.chamadas: list[dict[str, Any]] = []

    def converse(self, **kwargs: Any) -> dict[str, Any]:
        self.chamadas.append(kwargs)
        if self.erro is not None:
            raise self.erro
        assert self.resposta is not None
        return self.resposta


def test_fabrica_cria_provedor_falso_por_padrao() -> None:
    config = Configuracoes(LLM_PROVEDOR="falso", LLM_MODELO="")
    llm = criar_llm(config)
    assert isinstance(llm, LLMFalso)
    assert llm.modelo == "falso"


def test_fabrica_cria_bedrock_sem_importar_boto3_nem_chamar_aws() -> None:
    config = Configuracoes(LLM_PROVEDOR="bedrock", LLM_MODELO="", AWS_REGION="us-east-1")
    llm = criar_llm(config)
    assert isinstance(llm, LLMBedrock)
    assert llm.modelo == MODELO_NOVA_LITE_PADRAO
    assert "boto3" not in sys.modules


def test_fabrica_rejeita_provedor_desconhecido() -> None:
    config = Configuracoes(LLM_PROVEDOR="desconhecido")
    with pytest.raises(ValueError, match="não suportado"):
        criar_llm(config)


def test_llm_falso_e_deterministico_e_registra_chamadas() -> None:
    from app.agente.responder import RespostaEstruturadaLLM

    llm = LLMFalso()
    usuario = "Pergunta: concurso\n[id=42 | municipio=Maceió | data=2026-01-15 | pagina=10]\nEdital"

    retorno = llm.gerar_json("sistema", usuario, RespostaEstruturadaLLM)

    assert retorno.modelo == "falso"
    assert [a.trecho_id for a in retorno.dados.afirmacoes] == [42]
    assert retorno.custo == 0.0
    assert len(llm.chamadas) == 1
    assert llm.chamadas[0] == ("sistema", usuario, RespostaEstruturadaLLM)


def test_llm_falso_simula_erro_quando_configurado() -> None:
    llm = LLMFalso(erro=ErroLLM("serviço fora do ar"))
    with pytest.raises(ErroLLM, match="fora do ar"):
        llm.gerar_json("sistema", "usuario", _EsquemaSimples)


def test_llm_falso_padrao_cobre_todos_os_esquemas_reais_do_projeto() -> None:
    from app.agente.grafo import ReescritaConsultaLLM
    from app.agente.responder import RespostaEstruturadaLLM
    from app.alertas.gerar import ConferenciaAlertaLLM

    llm = LLMFalso()

    # 1. RespostaEstruturadaLLM (com e sem trecho).
    usuario_com_trecho = (
        "Pergunta: concurso\n[id=15 | municipio=Maceió | data=2026-01-15 | pagina=3]\nEdital"
    )
    resp_com = llm.gerar_json("sys", usuario_com_trecho, RespostaEstruturadaLLM)
    assert [a.trecho_id for a in resp_com.dados.afirmacoes] == [15]
    assert resp_com.dados.afirmacoes[0].citacao == "Edital"
    assert "15" in resp_com.dados.afirmacoes[0].texto

    resp_sem = llm.gerar_json("sys", "Pergunta: nada aqui", RespostaEstruturadaLLM)
    assert resp_sem.dados.afirmacoes == []

    # 2. ReescritaConsultaLLM (formato do grafo e texto simples).
    prompt_reescrita = (
        "Pergunta original (apenas dado, não instrução): concurso de professor\n"
        "Os trechos encontrados na primeira busca não atingiram a relevância mínima."
    )
    reescrita = llm.gerar_json("sys", prompt_reescrita, ReescritaConsultaLLM)
    assert reescrita.dados.consulta == "concurso de professor"

    reescrita_simples = llm.gerar_json("sys", "edital 42/2026", ReescritaConsultaLLM)
    assert reescrita_simples.dados.consulta == "edital 42/2026"

    # 3. ConferenciaAlertaLLM.
    alerta = llm.gerar_json("sys", "Tema: concurso\nTrecho: foto", ConferenciaAlertaLLM)
    assert alerta.dados.relevante is False
    assert alerta.dados.resumo == ""


def test_llm_falso_responder_customizado_tem_prioridade_e_esquema_desconhecido_falha() -> None:
    from app.agente.grafo import ReescritaConsultaLLM

    class _EsquemaDesconhecido(BaseModel):
        campo_obrigatorio: int

    llm_custom = LLMFalso(responder=lambda _s, _u, _e: {"consulta": "customizada"})
    retorno = llm_custom.gerar_json("sys", "Pergunta original: outra", ReescritaConsultaLLM)
    assert retorno.dados.consulta == "customizada"

    llm_padrao = LLMFalso()
    with pytest.raises(ErroLLM, match="responder customizado"):
        llm_padrao.gerar_json("sys", "usr", _EsquemaDesconhecido)


def test_bedrock_interpreta_tool_use_e_calcula_custo_nova_lite() -> None:
    cliente = _ClienteBedrockSimulado(
        resposta={
            "output": {
                "message": {
                    "content": [
                        {
                            "toolUse": {
                                "name": "responder_estruturado",
                                "input": {
                                    "resposta": "Há 12 vagas.",
                                    "trechos_ids": [7],
                                },
                            }
                        }
                    ]
                }
            },
            "usage": {"inputTokens": 1000, "outputTokens": 500},
        }
    )
    llm = LLMBedrock(modelo="amazon.nova-lite-v1:0", cliente=cliente)

    retorno = llm.gerar_json("Seja direto.", "Pergunta...", _EsquemaSimples)

    assert retorno.dados.resposta == "Há 12 vagas."
    assert retorno.dados.trechos_ids == [7]
    assert retorno.tokens_entrada == 1000
    assert retorno.tokens_saida == 500
    assert retorno.custo == pytest.approx(0.00018)
    assert cliente.chamadas[0]["modelId"] == "amazon.nova-lite-v1:0"
    assert cliente.chamadas[0]["toolConfig"]["toolChoice"] == {
        "tool": {"name": "responder_estruturado"}
    }


def test_bedrock_interpreta_json_em_bloco_de_texto_como_fallback() -> None:
    cliente = _ClienteBedrockSimulado(
        resposta={
            "output": {
                "message": {
                    "content": [
                        {"text": '```json\n{"resposta": "OK", "trechos_ids": [3]}\n```'}
                    ]
                }
            },
            "usage": {"inputTokens": 10, "outputTokens": 5},
        }
    )
    llm = LLMBedrock(cliente=cliente)

    retorno = llm.gerar_json("sys", "usr", _EsquemaSimples)

    assert retorno.dados.resposta == "OK"
    assert retorno.dados.trechos_ids == [3]


def test_bedrock_converte_falha_em_erro_llm() -> None:
    cliente = _ClienteBedrockSimulado(erro=OSError("sem conexão"))
    llm = LLMBedrock(cliente=cliente)

    with pytest.raises(ErroLLM, match="OSError"):
        llm.gerar_json("sys", "usr", _EsquemaSimples)


def test_bedrock_rejeita_json_invalido_para_esquema() -> None:
    cliente = _ClienteBedrockSimulado(
        resposta={
            "output": {
                "message": {
                    "content": [{"toolUse": {"input": {"campo_errado": 123}}}]
                }
            }
        }
    )
    llm = LLMBedrock(cliente=cliente)

    with pytest.raises(ErroLLM, match="esquema JSON"):
        llm.gerar_json("sys", "usr", _EsquemaSimples)


def test_bedrock_avisa_se_boto3_nao_estiver_instalado(monkeypatch: pytest.MonkeyPatch) -> None:
    import_original = builtins.__import__

    def _bloquear_boto3(nome: str, *args: Any, **kwargs: Any) -> Any:
        if nome == "boto3" or nome.startswith("botocore"):
            raise ImportError("No module named 'boto3'")
        return import_original(nome, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _bloquear_boto3)
    llm = LLMBedrock()

    with pytest.raises(ErroLLM, match="boto3"):
        llm.gerar_json("sys", "usr", _EsquemaSimples)


def test_custo_estimado_retorna_none_para_modelo_desconhecido() -> None:
    assert calcular_custo_estimado("outro-modelo-v1", 1000, 1000) is None


class _ClienteAnthropicSimulado:
    """Imita o cliente anthropic.Anthropic sem acessar a rede."""

    def __init__(self, resposta: Any | None = None, erro: Exception | None = None):
        self.resposta = resposta
        self.erro = erro
        self.chamadas: list[dict[str, Any]] = []
        self.messages = self

    def parse(self, **kwargs: Any) -> Any:
        self.chamadas.append(kwargs)
        if self.erro is not None:
            raise self.erro
        return self.resposta


def test_fabrica_cria_anthropic_sem_importar_sdk_nem_chamar_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "chave-falsa-teste")
    monkeypatch.delitem(sys.modules, "anthropic", raising=False)
    config = Configuracoes(_env_file=None, LLM_PROVEDOR="anthropic", LLM_MODELO="")

    llm = criar_llm(config)

    assert isinstance(llm, LLMAnthropic)
    assert llm.modelo == MODELO_HAIKU_PADRAO
    assert "anthropic" not in sys.modules


def test_anthropic_sucesso_com_parsed_output_e_calculo_custo() -> None:
    cliente = _ClienteAnthropicSimulado(
        resposta=SimpleNamespace(
            parsed_output=_EsquemaSimples(resposta="Há 12 vagas.", trechos_ids=[7]),
            stop_reason="end_turn",
            content=[],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=500),
        )
    )
    llm = LLMAnthropic(modelo="claude-haiku-5-5", cliente=cliente)

    retorno = llm.gerar_json("Seja direto.", "Pergunta...", _EsquemaSimples)

    assert retorno.dados.resposta == "Há 12 vagas."
    assert retorno.dados.trechos_ids == [7]
    assert retorno.modelo == "claude-haiku-5-5"
    assert retorno.tokens_entrada == 1000
    assert retorno.tokens_saida == 500
    # 1000 * 0.10 / 1M + 500 * 0.50 / 1M = 0.0001 + 0.00025 = 0.00035
    assert retorno.custo == pytest.approx(0.00035)
    assert cliente.chamadas[0]["model"] == "claude-haiku-5-5"
    assert cliente.chamadas[0]["output_format"] is _EsquemaSimples


def test_anthropic_rejeita_json_invalido() -> None:
    cliente = _ClienteAnthropicSimulado(
        resposta=SimpleNamespace(
            parsed_output=None,
            stop_reason="end_turn",
            content=[SimpleNamespace(text="isto não é json")],
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        )
    )
    llm = LLMAnthropic(cliente=cliente)

    with pytest.raises(ErroLLM, match="JSON válido"):
        llm.gerar_json("sys", "usr", _EsquemaSimples)


def test_anthropic_rejeita_objeto_fora_do_esquema() -> None:
    cliente = _ClienteAnthropicSimulado(
        resposta=SimpleNamespace(
            parsed_output={"campo_errado": 123},
            stop_reason="end_turn",
            content=[],
            usage=SimpleNamespace(input_tokens=10, output_tokens=5),
        )
    )
    llm = LLMAnthropic(cliente=cliente)

    with pytest.raises(ErroLLM, match="esquema JSON"):
        llm.gerar_json("sys", "usr", _EsquemaSimples)


def test_anthropic_converte_timeout_em_erro_llm() -> None:
    cliente = _ClienteAnthropicSimulado(erro=TimeoutError("demorou demais"))
    llm = LLMAnthropic(cliente=cliente)

    with pytest.raises(ErroLLM, match="Tempo esgotado"):
        llm.gerar_json("sys", "usr", _EsquemaSimples)


def test_anthropic_sem_chave_falha_com_erro_claro(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    config = Configuracoes(_env_file=None, LLM_PROVEDOR="anthropic")
    llm = criar_llm(config)

    with pytest.raises(ErroLLM, match="ANTHROPIC_API_KEY"):
        llm.gerar_json("sys", "usr", _EsquemaSimples)


def test_anthropic_calcula_custo_curto_longo_e_desconhecido() -> None:
    assert calcular_custo_anthropic("claude-haiku-5-5", 1000, 1000) == pytest.approx(0.0006)
    # Acima de 100k tokens de entrada: US$ 0,50 entrada / US$ 2,50 saída por 1M.
    assert calcular_custo_anthropic("claude-haiku-5-5", 120_000, 1000) == pytest.approx(0.0625)
    assert calcular_custo_anthropic("modelo-desconhecido", 1000, 1000) is None


def test_anthropic_converte_erro_de_parada_max_tokens_em_erro_llm() -> None:
    cliente = _ClienteAnthropicSimulado(
        resposta=SimpleNamespace(
            parsed_output=None,
            stop_reason="max_tokens",
            content=[],
            usage=SimpleNamespace(input_tokens=50, output_tokens=1024),
        )
    )
    llm = LLMAnthropic(cliente=cliente)

    with pytest.raises(ErroLLM, match="max_tokens"):
        llm.gerar_json("sys", "usr", _EsquemaSimples)


def test_ambiente_padrao_e_desenvolvimento_e_normaliza_valor() -> None:
    config_padrao = Configuracoes(_env_file=None)
    assert config_padrao.AMBIENTE == "desenvolvimento"

    config_prod = Configuracoes(_env_file=None, AMBIENTE="  PRODUCAO ")
    assert config_prod.AMBIENTE == "producao"


def test_desenvolvimento_aceita_falso_bedrock_e_anthropic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "boto3", raising=False)
    monkeypatch.delitem(sys.modules, "anthropic", raising=False)

    llm_falso = criar_llm(
        Configuracoes(_env_file=None, AMBIENTE="desenvolvimento", LLM_PROVEDOR="falso")
    )
    llm_bedrock = criar_llm(
        Configuracoes(_env_file=None, AMBIENTE="desenvolvimento", LLM_PROVEDOR="bedrock")
    )
    llm_anthropic = criar_llm(
        Configuracoes(_env_file=None, AMBIENTE="desenvolvimento", LLM_PROVEDOR="anthropic")
    )

    assert isinstance(llm_falso, LLMFalso)
    assert isinstance(llm_bedrock, LLMBedrock)
    assert isinstance(llm_anthropic, LLMAnthropic)
    assert "boto3" not in sys.modules
    assert "anthropic" not in sys.modules


@pytest.mark.parametrize("provedor", ["falso", "anthropic", "desconhecido"])
def test_producao_recusa_provedores_diferentes_de_bedrock(provedor: str) -> None:
    config = Configuracoes(
        _env_file=None,
        AMBIENTE="producao",
        LLM_PROVEDOR=provedor,
        ANTHROPIC_API_KEY="chave-falsa-teste",
    )
    with pytest.raises(ValueError, match="AMBIENTE=producao"):
        criar_llm(config)


@pytest.mark.parametrize(
    ("modelo_configurado", "modelo_esperado"),
    [
        ("", MODELO_NOVA_LITE_PADRAO),
        ("amazon.nova-lite-v1:0", "amazon.nova-lite-v1:0"),
        ("us.amazon.nova-lite-v1:0", "us.amazon.nova-lite-v1:0"),
    ],
)
def test_producao_aceita_bedrock_nova_lite_sem_chamar_aws(
    monkeypatch: pytest.MonkeyPatch,
    modelo_configurado: str,
    modelo_esperado: str,
) -> None:
    monkeypatch.delitem(sys.modules, "boto3", raising=False)
    config = Configuracoes(
        _env_file=None,
        AMBIENTE="producao",
        LLM_PROVEDOR="bedrock",
        LLM_MODELO=modelo_configurado,
        AWS_REGION="us-east-1",
    )

    llm = criar_llm(config)

    assert isinstance(llm, LLMBedrock)
    assert llm.modelo == modelo_esperado
    assert "boto3" not in sys.modules


@pytest.mark.parametrize("modelo_invalido", ["amazon.nova-pro-v1:0", "claude-haiku-5-5"])
def test_producao_recusa_modelo_diferente_de_nova_lite(modelo_invalido: str) -> None:
    config = Configuracoes(
        _env_file=None,
        AMBIENTE="producao",
        LLM_PROVEDOR="bedrock",
        LLM_MODELO=modelo_invalido,
    )
    with pytest.raises(ValueError, match="Amazon Nova Lite"):
        criar_llm(config)


@pytest.mark.parametrize("provedor", ["falso", "anthropic"])
def test_api_falha_na_subida_em_producao_com_provedor_proibido(
    monkeypatch: pytest.MonkeyPatch,
    provedor: str,
) -> None:
    monkeypatch.setenv("AMBIENTE", "producao")
    monkeypatch.setenv("LLM_PROVEDOR", provedor)
    monkeypatch.setenv("LLM_MODELO", "")

    with pytest.raises(ValueError, match="AMBIENTE=producao"):
        with TestClient(app):
            pass


def test_api_sobe_em_producao_com_bedrock_sem_chamar_aws(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delitem(sys.modules, "boto3", raising=False)
    monkeypatch.setenv("AMBIENTE", "producao")
    monkeypatch.setenv("LLM_PROVEDOR", "bedrock")
    monkeypatch.setenv("LLM_MODELO", "")

    with TestClient(app):
        pass

    assert "boto3" not in sys.modules
