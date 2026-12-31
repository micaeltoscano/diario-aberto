"""Roda as perguntas contra a API publicada (conta no limite por IP e no teto diário).

Uso:
    python -m evals.avaliar_api --api https://... --conjunto avaliacao --saida antes.json
    python -m evals.avaliar_api --api https://... --conjunto usuario
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

import httpx

ARQUIVOS = {
    "avaliacao": Path("evals/perguntas.jsonl"),
    "usuario": Path("evals/bateria_usuario.jsonl"),
}


def perguntar(cliente: httpx.Client, api: str, pergunta: str) -> dict[str, Any]:
    """Faz a pergunta e espera quando a API pede (429)."""
    while True:
        inicio = time.monotonic()
        r = cliente.post(f"{api}/perguntas", json={"pergunta": pergunta})
        if r.status_code == 429:
            espera = int(r.headers.get("retry-after", "60"))
            print(f"limite por hora: esperando {espera}s", flush=True)
            time.sleep(espera + 1)
            continue
        corpo = r.json() if "json" in r.headers.get("content-type", "") else {}
        return {"status": r.status_code, "segundos": round(time.monotonic() - inicio, 2), **corpo}


def fonte_certa(item: dict[str, Any], resposta: dict[str, Any]) -> bool:
    aceitas = {(item["data"], item["pagina"], item["link"])}
    aceitas |= {(p["data"], p["pagina"], p["link"]) for p in item.get("paginas_aceitas") or []}
    return any((f["data"], f["pagina"], f["link"]) in aceitas for f in resposta.get("fontes") or [])


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--api", required=True)
    ap.add_argument("--conjunto", choices=ARQUIVOS, required=True)
    ap.add_argument("--ids", default="", help="Só estes ids, separados por vírgula")
    ap.add_argument("--saida", default="")
    args = ap.parse_args()
    itens = [json.loads(x) for x in ARQUIVOS[args.conjunto].read_text().splitlines() if x.strip()]
    if args.ids:
        itens = [i for i in itens if i["id"] in args.ids.split(",")]

    resultados, certas, nao_achou, com, sem = [], 0, 0, 0, 0
    with httpx.Client(timeout=200) as cliente:
        for item in itens:
            r = perguntar(cliente, args.api.rstrip("/"), item["pergunta"])
            linha = {"id": item["id"], "pergunta": item["pergunta"], **r}
            marca = ""
            if args.conjunto == "avaliacao":
                if item["tem_resposta"]:
                    com += 1
                    linha["fonte_certa"] = bool(r.get("encontrou")) and fonte_certa(item, r)
                    certas += linha["fonte_certa"]
                    marca = "OK " if linha["fonte_certa"] else "ERR"
                    linha["resposta_esperada"] = item["resposta_esperada"]
                else:
                    sem += 1
                    nao_achou += not r.get("encontrou")
                    marca = "OK " if not r.get("encontrou") else "ERR"
            else:
                linha["espera"] = item["espera"]
            resultados.append(linha)
            fontes = [f"{f['municipio']} {f['data']} p{f['pagina']}" for f in r.get("fontes") or []]
            print(f"{item['id']} {marca} {r['status']} {r['segundos']}s | {item['pergunta'][:90]}\n"
                  f"    -> [{r.get('encontrou')}] {r.get('resposta') or r.get('erro')} {fontes}", flush=True)
    if args.conjunto == "avaliacao":
        print(f"fonte certa {certas}/{com} | não encontrei certo {nao_achou}/{sem}")
    if args.saida:
        Path(args.saida).write_text(json.dumps(resultados, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
