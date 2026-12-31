"""Executa as avaliações de busca (sem LLM) e ponta a ponta (com LLM).

Uso:
    uv run --no-sync python -m evals.avaliar --etapa busca
    uv run --no-sync python -m evals.avaliar --etapa completa --modo simples
    uv run --no-sync python -m evals.avaliar --etapa completa --modo grafo --confirmar-custo
"""

from __future__ import annotations

import argparse
import inspect
import json
import re
import statistics
import sys
import time
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import psycopg

from app.agente.datas import interpretar_periodo
from app.busca import embeddings
from app.busca.buscar import buscar
from app.config import Configuracoes, carregar_configuracoes
from app.db import obter_conexao
from evals.validar import CAMINHO_PADRAO, carregar_perguntas

DATA_REFERENCIA_FIXA = date(2026, 12, 30)
FUSO_FORTALEZA = ZoneInfo("America/Fortaleza")
DIR_RESULTADOS_PADRAO = Path("evals/resultados")
PROVEDORES_GRATUITOS = {"falso"}

META_PAGINA = 16
META_FONTE = 16
META_NAO_ENCONTREI = 9


class _ConexaoSemCommit:
    """Envolve a conexão do banco para impedir commits durante a avaliação.

    Assim, mesmo que o agente grave na tabela `consultas`, o rollback ao final
    desfaz tudo e o banco `diario_aberto` continua limpo.
    """

    def __init__(self, conn: psycopg.Connection) -> None:
        self._conn = conn

    def commit(self) -> None:
        # Ignora commits internos do agente; tudo é revertido ao final.
        return None

    def rollback(self) -> None:
        self._conn.rollback()

    def __getattr__(self, nome: str) -> Any:
        return getattr(self._conn, nome)


def sanitizar_nome_arquivo(texto: str) -> str:
    """Remove caracteres problemáticos para nomes de arquivo."""
    limpo = re.sub(r"[^a-zA-Z0-9._-]+", "-", texto.strip())
    return limpo.strip("-") or "desconhecido"


def chaves_paginas_aceitas(item: dict[str, Any]) -> set[tuple[str, int, str]]:
    """Devolve o conjunto de (data_iso, pagina, link) aceitos para a pergunta."""
    chaves: set[tuple[str, int, str]] = set()
    if item.get("tem_resposta"):
        chaves.add((item["data"], int(item["pagina"]), item["link"]))
        for alt in item.get("paginas_aceitas") or []:
            chaves.add((alt["data"], int(alt["pagina"]), alt["link"]))
    return chaves


def _resumir_valores(valores: list[float]) -> dict[str, float | int | None]:
    if not valores:
        return {"n": 0, "min": None, "mediana": None, "media": None, "max": None}
    return {
        "n": len(valores),
        "min": round(min(valores), 4),
        "mediana": round(statistics.median(valores), 4),
        "media": round(statistics.fmean(valores), 4),
        "max": round(max(valores), 4),
    }


def _chamar_buscador(
    buscador: Any,
    conn: psycopg.Connection,
    pergunta: str,
    *,
    data_inicio: date | None,
    data_fim: date | None,
    limite: int,
    busca_modo: str,
    embedding_dimensoes: int,
) -> Any:
    """Chama a função de busca passando `modo` e `dimensoes` apenas se ela aceitar."""
    assinatura = inspect.signature(buscador)
    aceita_kwargs = any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in assinatura.parameters.values()
    )
    kwargs: dict[str, Any] = {
        "data_inicio": data_inicio,
        "data_fim": data_fim,
        "limite": limite,
    }
    if "modo" in assinatura.parameters or aceita_kwargs:
        kwargs["modo"] = busca_modo
    if "dimensoes" in assinatura.parameters or aceita_kwargs:
        kwargs["dimensoes"] = embedding_dimensoes
    return buscador(conn, pergunta, **kwargs)


def avaliar_busca(
    conn: psycopg.Connection,
    perguntas: list[dict[str, Any]],
    *,
    limite: int = 5,
    limiar: float = 0.5,
    data_referencia: date = DATA_REFERENCIA_FIXA,
    funcao_busca: Any = None,
    modelo_embedding: str | None = None,
    busca_modo: str | None = None,
    embedding_dimensoes: int | None = None,
) -> dict[str, Any]:
    """Avalia somente a recuperação (sem chamar LLM), em modo vetorial ou híbrido."""
    buscador = funcao_busca if funcao_busca is not None else buscar
    cfg = carregar_configuracoes()
    nome_modelo_emb = modelo_embedding or embeddings.MODELO
    modo_busca = (busca_modo or cfg.BUSCA_MODO).strip().lower()
    dimensoes_emb = (
        int(embedding_dimensoes)
        if embedding_dimensoes is not None
        else int(cfg.EMBEDDING_DIMENSOES)
    )

    itens: list[dict[str, Any]] = []
    posicoes: Counter[int] = Counter()
    sims_com: list[float] = []
    sims_sem: list[float] = []
    tempos_ms: list[int] = []
    erros: list[dict[str, Any]] = []

    acertos_pagina = 0
    total_com = 0
    total_sem = 0

    for item in perguntas:
        inicio = time.monotonic()
        data_inicio, data_fim = interpretar_periodo(item["pergunta"], referencia=data_referencia)
        trechos = _chamar_buscador(
            buscador,
            conn,
            item["pergunta"],
            data_inicio=data_inicio,
            data_fim=data_fim,
            limite=limite,
            busca_modo=modo_busca,
            embedding_dimensoes=dimensoes_emb,
        )
        tempo_ms = int((time.monotonic() - inicio) * 1000)
        tempos_ms.append(tempo_ms)

        melhor_sim = max((float(t.similaridade) for t in trechos), default=None)
        top_k = [
            {
                "posicao": pos,
                "trecho_id": int(t.id),
                "data": t.data.isoformat(),
                "pagina": int(t.pagina),
                "link": t.link,
                "similaridade": round(float(t.similaridade), 4),
            }
            for pos, t in enumerate(trechos, start=1)
        ]

        registro: dict[str, Any] = {
            "id": item["id"],
            "categoria": item.get("categoria"),
            "pergunta": item["pergunta"],
            "tem_resposta": item["tem_resposta"],
            "data_inicio": data_inicio.isoformat() if data_inicio else None,
            "data_fim": data_fim.isoformat() if data_fim else None,
            "melhor_similaridade": round(melhor_sim, 4) if melhor_sim is not None else None,
            "tempo_ms": tempo_ms,
            "top_k": top_k,
        }

        if item["tem_resposta"]:
            total_com += 1
            if melhor_sim is not None:
                sims_com.append(melhor_sim)
            aceitas = chaves_paginas_aceitas(item)
            posicao_certa: int | None = None
            for entrada in top_k:
                chave = (entrada["data"], entrada["pagina"], entrada["link"])
                if chave in aceitas:
                    posicao_certa = entrada["posicao"]
                    break
            acertou = posicao_certa is not None
            if acertou:
                acertos_pagina += 1
                posicoes[posicao_certa] += 1
            else:
                erros.append(
                    {
                        "id": item["id"],
                        "pergunta": item["pergunta"],
                        "esperado": sorted(list(aceitas)),
                        "melhor_similaridade": registro["melhor_similaridade"],
                        "encontrados": [
                            {"posicao": e["posicao"], "data": e["data"], "pagina": e["pagina"], "similaridade": e["similaridade"]}
                            for e in top_k
                        ],
                    }
                )
            registro["acertou_pagina"] = acertou
            registro["posicao_certa"] = posicao_certa
            registro["esperado"] = sorted(list(aceitas))
        else:
            total_sem += 1
            if melhor_sim is not None:
                sims_sem.append(melhor_sim)
            registro["acima_do_limiar"] = bool(melhor_sim is not None and melhor_sim >= limiar)

        itens.append(registro)

    return {
        "etapa": "busca",
        "modo": "sem_llm",
        "nao_mede_qualidade": False,
        "executado_em": datetime.now(FUSO_FORTALEZA).isoformat(),
        "data_referencia": data_referencia.isoformat(),
        "configuracao": {
            "modelo_embedding": nome_modelo_emb,
            "embedding_dimensoes": dimensoes_emb,
            "busca_modo": modo_busca,
            "limiar_similaridade": limiar,
            "limite": limite,
        },
        "resumo": {
            "total_perguntas": len(perguntas),
            "total_com_resposta": total_com,
            "total_sem_resposta": total_sem,
            "pagina_certa_top_k": acertos_pagina,
            "meta_pagina": META_PAGINA,
            "atingiu_meta_pagina": acertos_pagina >= META_PAGINA,
            "distribuicao_posicoes": {str(k): v for k, v in sorted(posicoes.items())},
            "tempo_total_ms": sum(tempos_ms),
            "tempo_medio_ms": round(sum(tempos_ms) / len(tempos_ms), 1) if tempos_ms else 0.0,
            "melhor_similaridade_com_resposta": _resumir_valores(sims_com),
            "melhor_similaridade_sem_resposta": _resumir_valores(sims_sem),
            "erros": erros,
        },
        "itens": itens,
    }


def _chamar_responder(
    funcao_responder: Any,
    conexao: Any,
    pergunta: str,
    *,
    llm: Any,
    limiar: float,
    modo: str,
    data_referencia: date,
) -> Any:
    """Chama app.agente.responder respeitando os parâmetros que ele aceitar."""
    assinatura = inspect.signature(funcao_responder)
    kwargs: dict[str, Any] = {
        "llm": llm,
        "limiar_similaridade": limiar,
        "data_referencia": data_referencia,
    }
    if "modo" in assinatura.parameters or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in assinatura.parameters.values()
    ):
        kwargs["modo"] = modo
    return funcao_responder(conexao, pergunta, **kwargs)


def _eh_provedor_pago(config: Configuracoes) -> bool:
    return config.LLM_PROVEDOR.strip().lower() not in PROVEDORES_GRATUITOS


def _carregar_agente_responder() -> Any:
    """Importa app.agente.responder apenas quando a etapa completa for executada."""
    import app.agente as modulo_agente

    funcao = getattr(modulo_agente, "responder", None)
    if funcao is None:
        raise RuntimeError(
            "A função app.agente.responder ainda não está disponível neste repositório. "
            "Aguarde a conclusão da etapa do agente antes de rodar '--etapa completa'."
        )
    return funcao


class _LLMContador:
    """Envolve o LLM para somar tokens e custo de cada chamada (a resposta do agente não os traz)."""

    def __init__(self, llm: Any) -> None:
        self._llm = llm
        self.modelo = getattr(llm, "modelo", None)
        self.custo = 0.0
        self.custo_desconhecido = False
        self.tokens_entrada = 0
        self.tokens_saida = 0
        self.chamadas = 0

    def gerar_json(self, *args: Any, **kwargs: Any) -> Any:
        resposta = self._llm.gerar_json(*args, **kwargs)
        self.chamadas += 1
        self.tokens_entrada += int(getattr(resposta, "tokens_entrada", 0) or 0)
        self.tokens_saida += int(getattr(resposta, "tokens_saida", 0) or 0)
        custo = getattr(resposta, "custo", None)
        if custo is None:
            self.custo_desconhecido = True
        else:
            self.custo += float(custo)
        return resposta

    def __getattr__(self, nome: str) -> Any:
        return getattr(self._llm, nome)


def avaliar_completa(
    conn: psycopg.Connection,
    perguntas: list[dict[str, Any]],
    *,
    config: Configuracoes,
    modo: str,
    limite: int = 5,
    limiar: float = 0.5,
    data_referencia: date = DATA_REFERENCIA_FIXA,
    confirmar_custo: bool = False,
    llm: Any = None,
    funcao_responder: Any = None,
    modelo_embedding: str | None = None,
    teto_custo: float | None = None,
) -> dict[str, Any]:
    """Avalia o fluxo completo com LLM, sem persistir nada em `consultas`.

    Com `teto_custo`, para antes da próxima pergunta quando o custo somado chega ao teto.
    """
    provedor = config.LLM_PROVEDOR.strip().lower()
    usando_falso = provedor in PROVEDORES_GRATUITOS and llm is None
    if llm is None and _eh_provedor_pago(config) and not confirmar_custo:
        raise PermissionError(
            f"O provedor LLM '{config.LLM_PROVEDOR}' pode gerar custo. "
            "Passe --confirmar-custo para executar a etapa completa."
        )

    if llm is None:
        from app.llm import criar_llm

        llm = criar_llm(config)

    nome_modelo_llm = getattr(llm, "modelo", None) or config.LLM_MODELO or provedor
    if hasattr(llm, "modelo") and str(llm.modelo).lower().startswith("falso"):
        usando_falso = True

    llm = _LLMContador(llm)
    interrompido_por_teto = False

    responder = funcao_responder if funcao_responder is not None else _carregar_agente_responder()
    conexao_protegida = _ConexaoSemCommit(conn)

    itens: list[dict[str, Any]] = []
    revisao_manual: list[dict[str, Any]] = []
    acertos_fonte = 0
    acertos_nao_encontrei = 0
    total_com = 0
    total_sem = 0
    custo_total = 0.0
    custo_desconhecido = False
    tempo_total_ms = 0

    try:
        for item in perguntas:
            if teto_custo is not None and llm.custo >= teto_custo:
                interrompido_por_teto = True
                break
            custo_antes = llm.custo
            tokens_antes = (llm.tokens_entrada, llm.tokens_saida)
            desconhecido_antes = llm.custo_desconhecido
            inicio = time.monotonic()
            erro_texto: str | None = None
            resultado: Any = None
            try:
                resultado = _chamar_responder(
                    responder,
                    conexao_protegida,
                    item["pergunta"],
                    llm=llm,
                    limiar=limiar,
                    modo=modo,
                    data_referencia=data_referencia,
                )
            except Exception as erro:  # noqa: BLE001 — registra falha por pergunta e continua
                erro_texto = f"{erro.__class__.__name__}: {erro}"
            tempo_ms = int((time.monotonic() - inicio) * 1000)
            tempo_total_ms += tempo_ms

            encontrou = bool(getattr(resultado, "encontrou", False)) if resultado is not None else False
            resposta_texto = str(getattr(resultado, "resposta", "")) if resultado is not None else ""
            fontes_raw = getattr(resultado, "fontes", []) if resultado is not None else []
            fontes = [
                {
                    "municipio": f.municipio,
                    "data": f.data.isoformat() if hasattr(f.data, "isoformat") else str(f.data),
                    "pagina": int(f.pagina),
                    "link": f.link,
                    "trecho": f.trecho,
                }
                for f in fontes_raw
            ]

            custo_item = getattr(resultado, "custo", None)
            if custo_item is None and not (llm.custo_desconhecido and not desconhecido_antes):
                custo_item = round(llm.custo - custo_antes, 8)
            if custo_item is None:
                custo_desconhecido = True
            else:
                custo_total += float(custo_item)

            registro: dict[str, Any] = {
                "id": item["id"],
                "categoria": item.get("categoria"),
                "pergunta": item["pergunta"],
                "tem_resposta": item["tem_resposta"],
                "encontrou": encontrou,
                "resposta": resposta_texto,
                "fontes": fontes,
                "tempo_ms": tempo_ms,
                "custo": custo_item,
                "tokens_entrada": llm.tokens_entrada - tokens_antes[0],
                "tokens_saida": llm.tokens_saida - tokens_antes[1],
                "erro": erro_texto,
            }

            if item["tem_resposta"]:
                total_com += 1
                aceitas = chaves_paginas_aceitas(item)
                bateu_fonte = encontrou and any(
                    (f["data"], f["pagina"], f["link"]) in aceitas for f in fontes
                )
                if bateu_fonte:
                    acertos_fonte += 1
                registro["acertou_fonte"] = bateu_fonte
                registro["esperado"] = sorted(list(aceitas))
            else:
                total_sem += 1
                correto = (not encontrou) and erro_texto is None
                if correto:
                    acertos_nao_encontrei += 1
                registro["acertou_nao_encontrei"] = correto

            if encontrou:
                revisao_manual.append(
                    {
                        "id": item["id"],
                        "tem_resposta": item["tem_resposta"],
                        "pergunta": item["pergunta"],
                        "resposta": resposta_texto,
                        "fontes": fontes,
                        "afirmacao_sem_apoio": None,
                    }
                )

            itens.append(registro)
    finally:
        # Desfaz qualquer escrita em `consultas` feita durante a avaliação.
        conn.rollback()

    aviso_qualidade = (
        "LLM falso: este resultado serve apenas para testar o fluxo e NÃO mede qualidade."
        if usando_falso
        else None
    )

    return {
        "etapa": "completa",
        "modo": modo,
        "nao_mede_qualidade": usando_falso,
        "aviso_qualidade": aviso_qualidade,
        "executado_em": datetime.now(FUSO_FORTALEZA).isoformat(),
        "data_referencia": data_referencia.isoformat(),
        "configuracao": {
            "modelo_embedding": modelo_embedding or embeddings.MODELO,
            "llm_provedor": provedor,
            "llm_modelo": nome_modelo_llm,
            "limiar_similaridade": limiar,
            "limite": limite,
            "modo": modo,
        },
        "resumo": {
            "total_perguntas": len(perguntas),
            "total_com_resposta": total_com,
            "total_sem_resposta": total_sem,
            "fonte_certa": acertos_fonte,
            "meta_fonte": META_FONTE,
            "atingiu_meta_fonte": acertos_fonte >= META_FONTE,
            "nao_encontrei_certo": acertos_nao_encontrei,
            "meta_nao_encontrei": META_NAO_ENCONTREI,
            "atingiu_meta_nao_encontrei": acertos_nao_encontrei >= META_NAO_ENCONTREI,
            "custo_total": None if custo_desconhecido else round(custo_total, 6),
            "tokens_entrada": llm.tokens_entrada,
            "tokens_saida": llm.tokens_saida,
            "chamadas_llm": llm.chamadas,
            "teto_custo": teto_custo,
            "interrompido_por_teto": interrompido_por_teto,
            "perguntas_avaliadas": len(itens),
            "tempo_total_ms": tempo_total_ms,
            "tempo_medio_ms": round(tempo_total_ms / len(perguntas), 1) if perguntas else 0.0,
            "quantidade_para_revisao_manual": len(revisao_manual),
        },
        "revisao_manual": revisao_manual,
        "itens": itens,
    }


def salvar_resultado(resultado: dict[str, Any], dir_saida: Path) -> Path:
    """Grava o JSON de resultado com nome padronizado e retorna o caminho."""
    dir_saida.mkdir(parents=True, exist_ok=True)
    agora = datetime.now(FUSO_FORTALEZA).strftime("%Y%m%d-%H%M%S")
    etapa = sanitizar_nome_arquivo(resultado["etapa"])
    modo = sanitizar_nome_arquivo(resultado["modo"])
    cfg = resultado["configuracao"]
    modelo_bruto = cfg.get("llm_modelo") or cfg.get("modelo_embedding") or "modelo"
    modelo = sanitizar_nome_arquivo(str(modelo_bruto))
    busca_modo = cfg.get("busca_modo")
    dimensoes_emb = cfg.get("embedding_dimensoes")
    partes_sufixo: list[str] = []
    if etapa == "busca" and busca_modo:
        partes_sufixo.append(sanitizar_nome_arquivo(str(busca_modo)))
    if etapa == "busca" and dimensoes_emb and int(dimensoes_emb) != carregar_configuracoes().EMBEDDING_DIMENSOES:
        partes_sufixo.append(f"{int(dimensoes_emb)}d")
    sufixo_busca = ("_" + "_".join(partes_sufixo)) if partes_sufixo else ""
    caminho = dir_saida / f"{agora}_{etapa}_{modo}{sufixo_busca}_{modelo}.json"
    caminho.write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")
    return caminho


def _imprimir_resumo_busca(resultado: dict[str, Any], caminho: Path) -> None:
    r = resultado["resumo"]
    cfg = resultado["configuracao"]
    print(
        f"Etapa: busca | busca_modo={cfg.get('busca_modo', 'vetorial')} | "
        f"dimensoes={cfg.get('embedding_dimensoes', embeddings.DIMENSOES)} | "
        f"modelo_embedding={cfg['modelo_embedding']}"
    )
    print(f"Data de referência fixa: {resultado['data_referencia']} | limite={cfg['limite']}")
    print(
        f"Página certa entre os {cfg['limite']} trechos: "
        f"{r['pagina_certa_top_k']}/{r['total_com_resposta']} (meta: {r['meta_pagina']}/20)"
    )
    print(f"Distribuição de posições: {r['distribuicao_posicoes']}")
    print(
        f"Tempo total: {r.get('tempo_total_ms', 0)} ms "
        f"(média: {r.get('tempo_medio_ms', 0.0)} ms)"
    )
    print(f"Similaridade (com resposta): {r['melhor_similaridade_com_resposta']}")
    print(f"Similaridade (sem resposta): {r['melhor_similaridade_sem_resposta']}")
    print(f"Erros: {len(r['erros'])}")
    for erro in r["erros"]:
        print(
            f"  - [{erro['id']}] melhor_sim={erro['melhor_similaridade']} | {erro['pergunta']}"
        )
    print(f"Resultado salvo em: {caminho}")


def _imprimir_resumo_completa(resultado: dict[str, Any], caminho: Path) -> None:
    r = resultado["resumo"]
    if resultado["nao_mede_qualidade"]:
        print(f"AVISO: {resultado['aviso_qualidade']}")
    print(
        f"Etapa: completa | modo={resultado['modo']} | "
        f"provedor={resultado['configuracao']['llm_provedor']} | "
        f"modelo={resultado['configuracao']['llm_modelo']}"
    )
    print(f"Fonte certa: {r['fonte_certa']}/{r['total_com_resposta']} (meta: {r['meta_fonte']}/20)")
    print(
        f"'Não encontrei' certo: {r['nao_encontrei_certo']}/{r['total_sem_resposta']} "
        f"(meta: {r['meta_nao_encontrei']}/10)"
    )
    print(
        f"Tempo total: {r['tempo_total_ms']} ms (média: {r['tempo_medio_ms']} ms) | "
        f"custo total: {r['custo_total']}"
    )
    print(f"Respostas para revisão manual: {r['quantidade_para_revisao_manual']}")
    print(f"Resultado salvo em: {caminho}")


def _ler_argumentos(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Executa avaliações do Diário Aberto.")
    parser.add_argument(
        "--etapa",
        choices=("busca", "completa"),
        required=True,
        help="Qual etapa avaliar: 'busca' (sem LLM) ou 'completa' (com LLM).",
    )
    parser.add_argument(
        "--modo",
        choices=("simples", "grafo"),
        default="simples",
        help="Modo do agente na etapa completa (padrão: simples).",
    )
    parser.add_argument(
        "--busca-modo",
        choices=("vetorial", "hibrida"),
        default=None,
        help="Modo de busca na etapa busca (padrão: BUSCA_MODO da configuração).",
    )
    parser.add_argument(
        "--dimensoes",
        type=int,
        default=None,
        help="Dimensão do embedding na etapa busca: somente 256 (padrão: EMBEDDING_DIMENSOES).",
    )
    parser.add_argument(
        "--arquivo",
        type=Path,
        default=CAMINHO_PADRAO,
        help=f"Caminho do arquivo JSONL (padrão: {CAMINHO_PADRAO}).",
    )
    parser.add_argument(
        "--limite",
        type=int,
        default=5,
        help="Quantidade de trechos buscados por pergunta (padrão: 5).",
    )
    parser.add_argument(
        "--limiar",
        type=float,
        default=None,
        help="Limiar de similaridade (padrão: LIMIAR_SIMILARIDADE da configuração).",
    )
    parser.add_argument(
        "--confirmar-custo",
        action="store_true",
        help="Obrigatório para rodar --etapa completa com provedor de LLM pago.",
    )
    parser.add_argument(
        "--teto-custo",
        type=float,
        default=0.10,
        help="Para antes da próxima pergunta quando o custo somado chega a este valor em US$ (padrão: 0.10).",
    )
    parser.add_argument(
        "--saida-dir",
        type=Path,
        default=DIR_RESULTADOS_PADRAO,
        help=f"Diretório onde salvar os JSONs (padrão: {DIR_RESULTADOS_PADRAO}).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _ler_argumentos(argv)
    config = carregar_configuracoes()
    limiar = args.limiar if args.limiar is not None else config.LIMIAR_SIMILARIDADE

    try:
        if args.dimensoes is not None:
            embeddings.validar_dimensoes(args.dimensoes)
        perguntas = carregar_perguntas(args.arquivo)
    except (FileNotFoundError, ValueError) as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1

    if args.etapa == "completa" and _eh_provedor_pago(config) and not args.confirmar_custo:
        print(
            f"Bloqueado: o provedor '{config.LLM_PROVEDOR}' pode gerar custo. "
            "Use --confirmar-custo se quiser prosseguir.",
            file=sys.stderr,
        )
        return 1

    try:
        with obter_conexao(config.DATABASE_URL) as conn:
            if args.etapa == "busca":
                resultado = avaliar_busca(
                    conn,
                    perguntas,
                    limite=args.limite,
                    limiar=limiar,
                    data_referencia=DATA_REFERENCIA_FIXA,
                    busca_modo=args.busca_modo,
                    embedding_dimensoes=args.dimensoes,
                )
                conn.rollback()
            else:
                resultado = avaliar_completa(
                    conn,
                    perguntas,
                    config=config,
                    modo=args.modo,
                    limite=args.limite,
                    limiar=limiar,
                    data_referencia=DATA_REFERENCIA_FIXA,
                    confirmar_custo=args.confirmar_custo,
                    teto_custo=args.teto_custo,
                )
    except (PermissionError, RuntimeError, ValueError, embeddings.ErroAcessoModelo) as erro:
        print(f"Erro: {erro}", file=sys.stderr)
        return 1
    except (psycopg.Error, OSError) as erro:
        print(f"Erro ao acessar o banco de dados: {erro}", file=sys.stderr)
        return 1

    caminho = salvar_resultado(resultado, args.saida_dir)
    if args.etapa == "busca":
        _imprimir_resumo_busca(resultado, caminho)
    else:
        _imprimir_resumo_completa(resultado, caminho)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
