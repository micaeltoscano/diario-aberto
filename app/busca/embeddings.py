"""Geração de embeddings locais com EmbeddingGemma 300M (carregamento preguiçoso).

Cuidados importantes do modelo google/embeddinggemma-300m:
- Gera vetores de 768 dimensões e suporta Matryoshka (MRL) para 256 dimensões
  via truncate_dim=256 + normalize_embeddings=True.
- Perguntas e documentos usam formatos diferentes: encode_query e encode_document.
- Não funciona em float16; usamos float32.
- Exige aceitar a licença Gemma no Hugging Face antes de baixar os pesos.
"""

from __future__ import annotations

import math
import os
import threading
from pathlib import Path
from typing import Any

from app.config import carregar_configuracoes

MODELO = "google/embeddinggemma-300m"
DIMENSOES = 768
DIMENSOES_SUPORTADAS = (768, 256)

_modelo_carregado: Any | None = None

# Na API publicada, a pergunta usa a versão ONNX de 8 bits do mesmo modelo: 309 MB em vez de
# 1,2 GB de pesos mais o PyTorch, para o servidor acordar rápido. Os trechos do diário continuam
# indexados com o modelo original; os vetores são quase iguais (cosseno médio 0,994, ver
# ferramentas/comparar_onnx.py).
VARIAVEL_PASTA_ONNX = "EMBEDDINGS_ONNX_DIR"
PREFIXO_PERGUNTA = "task: search result | query: "
_onnx_carregado: tuple[Any, Any] | None = None
_trava_onnx = threading.Lock()

_INSTRUCOES_ACESSO = (
    f"Não foi possível acessar o modelo '{MODELO}' no Hugging Face.\n"
    "Esse modelo exige que você aceite a licença antes de baixar os pesos.\n"
    "Passos para liberar o acesso:\n"
    f"  1. Entre na sua conta em https://huggingface.co/{MODELO} e aceite a licença.\n"
    "  2. Crie um token de leitura em https://huggingface.co/settings/tokens.\n"
    "  3. Coloque o token no arquivo .env (sem salvá-lo no repositório):\n"
    "     HF_TOKEN=seu_token_aqui\n"
    "     (alternativa no terminal: hf auth login).\n"
    "  4. Rode o comando novamente."
)


_INSTRUCOES_CACHE_E_TOKEN = (
    f"O modelo '{MODELO}' não está no cache local e nenhum HF_TOKEN foi configurado.\n"
    "Esse modelo exige que você aceite a licença antes de baixar os pesos.\n"
    "Passos para liberar o acesso e baixar o modelo uma única vez:\n"
    f"  1. Entre na sua conta em https://huggingface.co/{MODELO} e aceite a licença.\n"
    "  2. Crie um token de leitura em https://huggingface.co/settings/tokens.\n"
    "  3. Coloque o token no arquivo .env (sem salvá-lo no repositório):\n"
    "     HF_TOKEN=seu_token_aqui\n"
    "     (alternativa no terminal: hf auth login).\n"
    "  4. Rode o comando novamente com acesso à internet."
)


class ErroAcessoModelo(RuntimeError):
    """Lançado quando falta autenticação ou aceite da licença no Hugging Face."""


def _parece_erro_de_acesso(erro: BaseException) -> bool:
    """Identifica falhas típicas de repositório restrito (401/403/gated) do Hugging Face."""
    nome = erro.__class__.__name__.lower()
    if nome in {"gatedrepoerror", "repositorynotfounderror"}:
        return True

    texto = str(erro).lower()
    sinais = (
        "gated repo",
        "access to model",
        "restricted",
        "401 client error",
        "403 client error",
        "unauthorized",
        "must have access",
        "hf_token",
    )
    return any(sinal in texto for sinal in sinais)


def _parece_modelo_ausente_no_cache(erro: BaseException) -> bool:
    """Identifica quando o modelo ainda não existe nos arquivos locais do cache."""
    if isinstance(erro, (FileNotFoundError, OSError)):
        return True

    nome = erro.__class__.__name__.lower()
    if "localentrynotfound" in nome or "offline" in nome:
        return True

    texto = str(erro).lower()
    sinais = (
        "local_files_only",
        "cached files",
        "disk cache",
        "not found in cache",
        "cannot find the requested files",
    )
    return any(sinal in texto for sinal in sinais)


def _obter_modelo() -> Any:
    """Carrega o SentenceTransformer apenas na primeira chamada (carregamento preguiçoso).

    Tenta primeiro abrir somente do cache local (local_files_only=True) para não
    consultar o Hugging Face a cada execução. Só baixa da rede se o modelo não
    estiver disponível localmente.
    """
    global _modelo_carregado
    if _modelo_carregado is not None:
        return _modelo_carregado

    import torch
    from sentence_transformers import SentenceTransformer

    # float32 evita o problema do EmbeddingGemma em float16 e funciona bem em CPU.
    model_kwargs = {"dtype": torch.float32}

    try:
        modelo = SentenceTransformer(
            MODELO,
            model_kwargs=model_kwargs,
            local_files_only=True,
        )
    except Exception as erro_local:
        ausente_no_cache = _parece_modelo_ausente_no_cache(erro_local) or (
            erro_local.__cause__ is not None
            and _parece_modelo_ausente_no_cache(erro_local.__cause__)
        )
        if not ausente_no_cache:
            if _parece_erro_de_acesso(erro_local) or (
                erro_local.__cause__ is not None
                and _parece_erro_de_acesso(erro_local.__cause__)
            ):
                raise ErroAcessoModelo(_INSTRUCOES_ACESSO) from None
            raise

        config = carregar_configuracoes()
        token = config.hf_token.get_secret_value() if config.hf_token is not None else None
        opcoes: dict[str, Any] = {
            "model_kwargs": model_kwargs,
        }
        if token is not None:
            opcoes["token"] = token

        try:
            modelo = SentenceTransformer(MODELO, **opcoes)
        except Exception as erro:
            if token is None:
                raise ErroAcessoModelo(_INSTRUCOES_CACHE_E_TOKEN) from None
            if _parece_erro_de_acesso(erro) or (
                erro.__cause__ is not None and _parece_erro_de_acesso(erro.__cause__)
            ):
                raise ErroAcessoModelo(_INSTRUCOES_ACESSO) from None
            if token in str(erro):
                raise RuntimeError(str(erro).replace(token, "***")) from None
            raise

    _modelo_carregado = modelo
    return _modelo_carregado


def validar_dimensoes(dimensoes: int) -> int:
    """Valida que a dimensão solicitada é suportada pelo projeto (768 ou 256)."""
    if dimensoes not in DIMENSOES_SUPORTADAS:
        raise ValueError(
            f"Dimensão inválida '{dimensoes}'. Use uma de: {DIMENSOES_SUPORTADAS}."
        )
    return dimensoes


def truncar_e_normalizar(vetor: list[float], dimensoes: int = 256) -> list[float]:
    """Trunca um vetor Matryoshka para `dimensoes` e renormaliza em norma L2."""
    alvo = validar_dimensoes(dimensoes)
    if len(vetor) < alvo:
        raise ValueError(
            f"O vetor tem {len(vetor)} dimensões e não pode ser truncado para {alvo}."
        )
    truncado = [float(x) for x in vetor[:alvo]]
    norma = math.sqrt(sum(x * x for x in truncado))
    if norma == 0.0:
        return truncado
    return [x / norma for x in truncado]


def _validar_dimensao(vetor: list[float], dimensoes: int = DIMENSOES) -> list[float]:
    if len(vetor) != dimensoes:
        raise ValueError(
            f"O modelo '{MODELO}' retornou {len(vetor)} dimensões; o esperado é {dimensoes}."
        )
    return vetor


def gerar_documentos(
    textos: list[str],
    *,
    dimensoes: int | None = None,
) -> list[list[float]]:
    """Gera embeddings para uma lista de trechos de diário usando encode_document.

    Quando `dimensoes=256`, usa o recurso Matryoshka do EmbeddingGemma
    (`truncate_dim=256` e `normalize_embeddings=True`).
    """
    alvo = validar_dimensoes(DIMENSOES if dimensoes is None else dimensoes)
    if not textos:
        return []

    modelo = _obter_modelo()
    opcoes: dict[str, Any] = {
        "convert_to_numpy": True,
        "show_progress_bar": False,
    }
    if alvo != DIMENSOES:
        opcoes["truncate_dim"] = alvo
        opcoes["normalize_embeddings"] = True

    matriz = modelo.encode_document(textos, **opcoes)
    return [_validar_dimensao(linha.tolist(), alvo) for linha in matriz]


def _pasta_onnx() -> Path | None:
    valor = os.environ.get(VARIAVEL_PASTA_ONNX, "").strip()
    return Path(valor) if valor else None


def _obter_onnx(pasta: Path) -> tuple[Any, Any]:
    """Carrega a sessão ONNX uma vez só, mesmo com pedidos ao mesmo tempo."""
    global _onnx_carregado
    with _trava_onnx:
        if _onnx_carregado is None:
            import onnxruntime
            from tokenizers import Tokenizer

            opcoes = onnxruntime.SessionOptions()
            opcoes.intra_op_num_threads = min(4, os.cpu_count() or 1)
            sessao = onnxruntime.InferenceSession(
                str(pasta / "onnx" / "model_quantized.onnx"),
                opcoes,
                providers=["CPUExecutionProvider"],
            )
            _onnx_carregado = (sessao, Tokenizer.from_file(str(pasta / "tokenizer.json")))
        return _onnx_carregado


def _gerar_pergunta_onnx(texto: str, pasta: Path, dimensoes: int) -> list[float]:
    import numpy as np

    sessao, tokenizador = _obter_onnx(pasta)
    ids = np.array([tokenizador.encode(PREFIXO_PERGUNTA + texto).ids], dtype=np.int64)
    saida = sessao.run(
        ["sentence_embedding"], {"input_ids": ids, "attention_mask": np.ones_like(ids)}
    )
    return truncar_e_normalizar([float(x) for x in saida[0][0]], dimensoes)


def gerar_pergunta(
    texto: str,
    *,
    dimensoes: int | None = None,
) -> list[float]:
    """Gera o embedding de uma pergunta usando encode_query.

    Quando `dimensoes=256`, usa o recurso Matryoshka do EmbeddingGemma
    (`truncate_dim=256` e `normalize_embeddings=True`).
    """
    alvo = validar_dimensoes(DIMENSOES if dimensoes is None else dimensoes)
    pergunta = texto.strip()
    if not pergunta:
        raise ValueError("A pergunta não pode ser vazia.")

    pasta = _pasta_onnx()
    if pasta is not None:
        return _validar_dimensao(_gerar_pergunta_onnx(pergunta, pasta, alvo), alvo)

    modelo = _obter_modelo()
    opcoes: dict[str, Any] = {
        "convert_to_numpy": True,
        "show_progress_bar": False,
    }
    if alvo != DIMENSOES:
        opcoes["truncate_dim"] = alvo
        opcoes["normalize_embeddings"] = True

    vetor = modelo.encode_query(pergunta, **opcoes)
    return _validar_dimensao(vetor.tolist(), alvo)
