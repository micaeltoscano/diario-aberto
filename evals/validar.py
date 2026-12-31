"""Valida o formato, as contagens e as evidências literais de evals/perguntas.jsonl.

Uso:
    uv run --no-sync python -m evals.validar
    uv run --no-sync python -m evals.validar --arquivo evals/perguntas.jsonl
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any

import psycopg

from app.coleta.gravar import reconstruir_texto_pagina
from app.config import carregar_configuracoes

CAMINHO_PADRAO = Path("evals/perguntas.jsonl")
CAMPOS_OBRIGATORIOS = (
    "id",
    "pergunta",
    "tem_resposta",
    "resposta_esperada",
    "diario_id",
    "data",
    "pagina",
    "link",
    "evidencia",
    "paginas_aceitas",
    "conferida_pelo_micael",
)


def normalizar_espacos(texto: str) -> str:
    """Reduz qualquer sequência de espaços e quebras de linha a um único espaço."""
    return re.sub(r"\s+", " ", texto).strip()


def normalizar_texto_comparacao(texto: str) -> str:
    """Normaliza hifenização de fim de linha e espaços para comparar citações."""
    sem_hifen_quebra = re.sub(r"(?<=\w)-\s*[\r\n]+\s*(?=\w)", "", texto)
    return normalizar_espacos(sem_hifen_quebra)


def carregar_perguntas(caminho: Path) -> list[dict[str, Any]]:
    """Lê um arquivo JSONL e devolve a lista de registros."""
    if not caminho.exists():
        raise FileNotFoundError(f"Arquivo não encontrado: {caminho}")

    perguntas: list[dict[str, Any]] = []
    with caminho.open("r", encoding="utf-8") as arquivo:
        for numero_linha, linha in enumerate(arquivo, start=1):
            conteudo = linha.strip()
            if not conteudo:
                continue
            try:
                registro = json.loads(conteudo)
            except json.JSONDecodeError as erro:
                raise ValueError(f"Linha {numero_linha}: JSON inválido ({erro}).") from erro
            if not isinstance(registro, dict):
                raise ValueError(f"Linha {numero_linha}: cada linha deve ser um objeto JSON.")
            perguntas.append(registro)
    return perguntas


def _validar_data_iso(valor: Any) -> bool:
    if not isinstance(valor, str):
        return False
    try:
        date.fromisoformat(valor)
    except ValueError:
        return False
    return True


def _buscar_pagina_no_banco(
    conn: psycopg.Connection,
    data_str: str,
    link: str,
    pagina: int,
) -> tuple[int, date, str, str] | None:
    linha = conn.execute(
        """
        SELECT d.id, d.data, d.url,
               COALESCE(
                   array_agg(t.texto ORDER BY t.ordem) FILTER (WHERE t.id IS NOT NULL),
                   ARRAY[]::text[]
               ) AS textos_trechos
        FROM paginas AS p
        JOIN diarios AS d ON d.id = p.diario_id
        LEFT JOIN trechos AS t ON t.pagina_id = p.id
        WHERE d.data = %s AND d.url = %s AND p.numero = %s
        GROUP BY d.id, d.data, d.url
        """,
        (data_str, link, pagina),
    ).fetchone()
    if linha is None:
        return None
    id_db, data_db, url_db, textos_trechos = linha
    return int(id_db), data_db, str(url_db), reconstruir_texto_pagina(textos_trechos or [])


def validar_perguntas(
    perguntas: list[dict[str, Any]],
    conn: psycopg.Connection | None = None,
    *,
    esperar_com_resposta: int | None = 20,
    esperar_sem_resposta: int | None = 10,
) -> list[str]:
    """Confere esquema, contagens e correspondência literal no banco.

    Devolve uma lista de mensagens de erro; lista vazia significa validação aprovada.
    """
    erros: list[str] = []
    ids_vistos: set[str] = set()
    com_resposta = 0
    sem_resposta = 0

    for indice, item in enumerate(perguntas, start=1):
        rotulo = item.get("id") or f"linha {indice}"
        faltando = [campo for campo in CAMPOS_OBRIGATORIOS if campo not in item]
        if faltando:
            erros.append(f"[{rotulo}] campos obrigatórios ausentes: {', '.join(faltando)}.")
            continue

        item_id = item["id"]
        if not isinstance(item_id, str) or not item_id.strip():
            erros.append(f"[{rotulo}] 'id' deve ser uma string não vazia.")
        elif item_id in ids_vistos:
            erros.append(f"[{rotulo}] 'id' duplicado: {item_id!r}.")
        else:
            ids_vistos.add(item_id)

        if not isinstance(item["pergunta"], str) or not item["pergunta"].strip():
            erros.append(f"[{rotulo}] 'pergunta' deve ser uma string não vazia.")

        if not isinstance(item["resposta_esperada"], str) or not item["resposta_esperada"].strip():
            erros.append(f"[{rotulo}] 'resposta_esperada' deve ser uma string não vazia.")

        if not isinstance(item["tem_resposta"], bool):
            erros.append(f"[{rotulo}] 'tem_resposta' deve ser booleano.")
            continue

        if not isinstance(item["conferida_pelo_micael"], bool):
            erros.append(f"[{rotulo}] 'conferida_pelo_micael' deve ser booleano.")

        paginas_aceitas = item["paginas_aceitas"]
        if not isinstance(paginas_aceitas, list):
            erros.append(f"[{rotulo}] 'paginas_aceitas' deve ser uma lista.")
            continue

        if item["tem_resposta"]:
            com_resposta += 1
            _validar_item_com_resposta(rotulo, item, conn, erros)
        else:
            sem_resposta += 1
            _validar_item_sem_resposta(rotulo, item, erros)

    if esperar_com_resposta is not None and com_resposta != esperar_com_resposta:
        erros.append(
            f"Contagem inválida de perguntas com resposta: {com_resposta} "
            f"(esperado: {esperar_com_resposta})."
        )
    if esperar_sem_resposta is not None and sem_resposta != esperar_sem_resposta:
        erros.append(
            f"Contagem inválida de perguntas sem resposta: {sem_resposta} "
            f"(esperado: {esperar_sem_resposta})."
        )

    return erros


def _validar_item_com_resposta(
    rotulo: str,
    item: dict[str, Any],
    conn: psycopg.Connection | None,
    erros: list[str],
) -> None:
    diario_id = item["diario_id"]
    data_str = item["data"]
    pagina = item["pagina"]
    link = item["link"]
    evidencia = item["evidencia"]

    if not isinstance(diario_id, int) or isinstance(diario_id, bool) or diario_id <= 0:
        erros.append(f"[{rotulo}] 'diario_id' deve ser um inteiro positivo.")
    if not _validar_data_iso(data_str):
        erros.append(f"[{rotulo}] 'data' deve estar no formato AAAA-MM-DD.")
    if not isinstance(pagina, int) or isinstance(pagina, bool) or pagina <= 0:
        erros.append(f"[{rotulo}] 'pagina' deve ser um inteiro positivo.")
    if not isinstance(link, str) or not link.strip():
        erros.append(f"[{rotulo}] 'link' deve ser uma string não vazia.")
    if not isinstance(evidencia, str) or not evidencia.strip():
        erros.append(f"[{rotulo}] 'evidencia' deve ser uma string não vazia.")

    if (
        conn is not None
        and _validar_data_iso(data_str)
        and isinstance(link, str)
        and link.strip()
        and isinstance(pagina, int)
        and not isinstance(pagina, bool)
        and pagina > 0
    ):
        encontrado = _buscar_pagina_no_banco(conn, data_str, link, pagina)
        if encontrado is None:
            erros.append(
                f"[{rotulo}] página (data={data_str}, link={link}, p.{pagina}) não existe no banco."
            )
        else:
            id_db, data_db, url_db, texto_db = encontrado
            if data_db.isoformat() != data_str:
                erros.append(
                    f"[{rotulo}] 'data' ({data_str}) difere do banco ({data_db.isoformat()})."
                )
            if url_db != link:
                erros.append(f"[{rotulo}] 'link' ({link}) difere do banco ({url_db}).")
            if isinstance(evidencia, str) and evidencia.strip():
                # Aceita tanto a comparação por espaços simples (preserva "- " de
                # hifenização vinda da fonte) quanto com hifenização de fim de linha unida.
                bateu_espacos = normalizar_espacos(evidencia) in normalizar_espacos(texto_db)
                bateu_sem_hifen = normalizar_texto_comparacao(
                    evidencia
                ) in normalizar_texto_comparacao(texto_db)
                if not (bateu_espacos or bateu_sem_hifen):
                    erros.append(
                        f"[{rotulo}] 'evidencia' não foi encontrada na página "
                        f"data={data_str}, link={link}, diario_id_db={id_db}, pagina={pagina}."
                    )

    for pos, alt in enumerate(item["paginas_aceitas"], start=1):
        if not isinstance(alt, dict):
            erros.append(f"[{rotulo}] paginas_aceitas[{pos}] deve ser um objeto.")
            continue
        alt_diario = alt.get("diario_id")
        alt_data = alt.get("data")
        alt_pagina = alt.get("pagina")
        alt_link = alt.get("link")
        if (
            not isinstance(alt_diario, int)
            or isinstance(alt_diario, bool)
            or not _validar_data_iso(alt_data)
            or not isinstance(alt_pagina, int)
            or isinstance(alt_pagina, bool)
            or not isinstance(alt_link, str)
            or not alt_link.strip()
        ):
            erros.append(
                f"[{rotulo}] paginas_aceitas[{pos}] precisa de diario_id, data, pagina e link válidos."
            )
            continue
        if conn is not None:
            encontrado_alt = _buscar_pagina_no_banco(conn, alt_data, alt_link, alt_pagina)
            if encontrado_alt is None:
                erros.append(
                    f"[{rotulo}] paginas_aceitas[{pos}] (data={alt_data}, link={alt_link}, "
                    f"p.{alt_pagina}) não existe no banco."
                )
            else:
                _, data_db, url_db, _ = encontrado_alt
                if data_db.isoformat() != alt_data or url_db != alt_link:
                    erros.append(
                        f"[{rotulo}] paginas_aceitas[{pos}] diverge do banco "
                        f"(data={data_db.isoformat()}, url={url_db})."
                    )


def _validar_item_sem_resposta(
    rotulo: str,
    item: dict[str, Any],
    erros: list[str],
) -> None:
    for campo in ("diario_id", "data", "pagina", "link", "evidencia"):
        if item[campo] is not None:
            erros.append(f"[{rotulo}] pergunta sem resposta deve ter '{campo}' igual a null.")
    if item["paginas_aceitas"]:
        erros.append(f"[{rotulo}] pergunta sem resposta deve ter 'paginas_aceitas' vazio.")


def _ler_argumentos(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Valida o arquivo de perguntas de avaliação contra o banco."
    )
    parser.add_argument(
        "--arquivo",
        type=Path,
        default=CAMINHO_PADRAO,
        help=f"Caminho do JSONL (padrão: {CAMINHO_PADRAO}).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _ler_argumentos(argv)
    try:
        perguntas = carregar_perguntas(args.arquivo)
    except (FileNotFoundError, ValueError) as erro:
        print(f"Erro ao carregar perguntas: {erro}", file=sys.stderr)
        return 1

    config = carregar_configuracoes()
    try:
        with psycopg.connect(
            config.DATABASE_URL,
            options="-c default_transaction_read_only=on",
            connect_timeout=5,
        ) as conn:
            erros = validar_perguntas(perguntas, conn)
    except (psycopg.Error, OSError) as erro:
        print(f"Erro ao acessar o banco de dados: {erro}", file=sys.stderr)
        return 1

    if erros:
        print(f"Validação falhou com {len(erros)} erro(s):", file=sys.stderr)
        for erro in erros:
            print(f"  - {erro}", file=sys.stderr)
        return 1

    com_resp = sum(1 for p in perguntas if p["tem_resposta"])
    sem_resp = len(perguntas) - com_resp
    conferidas = sum(1 for p in perguntas if p["conferida_pelo_micael"])
    print(
        f"OK: {len(perguntas)} perguntas validadas ({com_resp} com resposta, "
        f"{sem_resp} sem resposta; {conferidas} conferidas pelo Micael)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
