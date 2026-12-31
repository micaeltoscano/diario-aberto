"""Compara o EmbeddingGemma do PyTorch (usado na indexação) com as versões ONNX.

Mede semelhança dos vetores das perguntas e se a ordem da busca continua a mesma.
Uso (precisa de HF_TOKEN): python ferramentas/comparar_onnx.py
"""

import json
import os
import resource
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

import numpy as np

REPO = "onnx-community/embeddinggemma-300m-ONNX"
PREFIXO_PERGUNTA = "task: search result | query: "
VARIANTES = {
    "q8": ["onnx/model_quantized.onnx", "onnx/model_quantized.onnx_data"],
    "q4": ["onnx/model_q4.onnx", "onnx/model_q4.onnx_data"],
    "fp32": ["onnx/model.onnx", "onnx/model.onnx_data"],
}
EXTRAS = ["oi", "tem vaga?", "em joao pesso tem concurso?", "MACEIO CONCURSO GUARDA", "e o salário?",
          "vaga pra professor em itaporanga", "quando sai o resultado", "estagio maceio", "nomeação"]


def normalizar(m):
    m = np.asarray(m, dtype=np.float32)[:, :256]
    return m / np.linalg.norm(m, axis=1, keepdims=True)


def trechos(perguntas, maximo=700):
    links = sorted({p["link"] for p in perguntas if p.get("link")})
    saida = []
    for link in links:
        with tempfile.TemporaryDirectory() as d:
            pdf = Path(d) / "a.pdf"
            with urllib.request.urlopen(link, timeout=60) as r:
                pdf.write_bytes(r.read())
            txt = subprocess.run(["pdftotext", str(pdf), "-"], capture_output=True, text=True).stdout
        partes = [txt[i:i + 1200] for i in range(0, len(txt), 1000)]
        saida += partes[:: max(1, len(partes) // (maximo // len(links)))]
    return saida[:maximo]


def filho(nome):
    from huggingface_hub import hf_hub_download, snapshot_download
    pasta = snapshot_download(REPO, allow_patterns=["tokenizer.json"] + VARIANTES[nome])
    del hf_hub_download
    textos = json.load(sys.stdin)
    t0 = time.monotonic()
    import onnxruntime as ort
    from tokenizers import Tokenizer
    op = ort.SessionOptions()
    op.intra_op_num_threads = 2
    s = ort.InferenceSession(f"{pasta}/{VARIANTES[nome][0]}", op, providers=["CPUExecutionProvider"])
    tok = Tokenizer.from_file(f"{pasta}/tokenizer.json")
    carga = time.monotonic() - t0
    vet = []
    t0 = time.monotonic()
    for t in textos:
        ids = tok.encode(PREFIXO_PERGUNTA + t).ids
        a = np.array([ids], dtype=np.int64)
        saidas = s.run(["sentence_embedding"], {"input_ids": a, "attention_mask": np.ones_like(a)})
        vet.append(saidas[0][0].tolist())
    print(json.dumps({"carga_s": carga, "por_pergunta_s": (time.monotonic() - t0) / len(textos),
                      "rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
                      "tam_mb": sum(os.path.getsize(f"{pasta}/{a}") for a in VARIANTES[nome]
                                    if os.path.exists(f"{pasta}/{a}")) // 10**6,
                      "ids": tok.encode(PREFIXO_PERGUNTA + textos[0]).ids[:12], "vet": vet}))


def main():
    perguntas = [json.loads(x) for x in Path("evals/perguntas.jsonl").read_text().splitlines() if x.strip()]
    textos = [p["pergunta"] for p in perguntas] + EXTRAS
    import torch
    from sentence_transformers import SentenceTransformer
    m = SentenceTransformer("google/embeddinggemma-300m", token=os.environ["HF_TOKEN"],
                            model_kwargs={"dtype": torch.float32})
    print("prompts", m.prompts, flush=True)
    print("ids torch", m.tokenizer(PREFIXO_PERGUNTA + textos[0])["input_ids"][:12])
    ref = normalizar(m.encode_query(textos))
    docs = normalizar(m.encode_document(trechos(perguntas), batch_size=16))
    print("docs", docs.shape, flush=True)
    sims_ref = ref @ docs.T
    for nome in VARIANTES:
        r = subprocess.run([sys.executable, __file__, nome], input=json.dumps(textos),
                           capture_output=True, text=True)
        if r.returncode:
            print(nome, "FALHOU", r.stderr[-600:])
            continue
        d = json.loads(r.stdout.strip().splitlines()[-1])
        v = normalizar(d.pop("vet"))
        cos = (v * ref).sum(1)
        s = v @ docs.T
        top5 = np.mean([len(set(np.argsort(-a)[:5]) & set(np.argsort(-b)[:5])) / 5 for a, b in zip(s, sims_ref)])
        top1 = np.mean(s.argmax(1) == sims_ref.argmax(1))
        dif = s.max(1) - sims_ref.max(1)
        print(nome, json.dumps(d), f"cos min={cos.min():.4f} media={cos.mean():.4f} top5={top5:.3f} "
              f"top1={top1:.3f} dif_melhor media={dif.mean():.4f} min={dif.min():.4f} max={dif.max():.4f}", flush=True)


if __name__ == "__main__":
    filho(sys.argv[1]) if len(sys.argv) > 1 else main()
