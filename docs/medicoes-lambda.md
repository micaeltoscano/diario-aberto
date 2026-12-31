# Medições locais da imagem Lambda (`diario-aberto-lambda:latest`)

Data da medição: **30/12/2026** (máquina macOS arm64, Docker 29.6.1, `linux/arm64`).

Nenhuma chamada foi feita à AWS ou ao Bedrock. Todas as medições usaram um banco PostgreSQL de teste separado (`diario_aberto_medicao_lambda`, com 3 trechos fictícios, removido ao final), `HF_HUB_OFFLINE=1` e `LLM_PROVEDOR=falso` (`AMBIENTE=desenvolvimento` nas perguntas, porque produção exige Bedrock).

---

## 1. Tamanho da imagem

A imagem foi montada a partir de [Dockerfile.lambda](../Dockerfile.lambda) com `linux/arm64`, PyTorch só de CPU, AWS Lambda Web Adapter `1.1.0` e EmbeddingGemma 300M (`float32`) gravado dentro de `/cache/huggingface`.

| Medida | Valor | Como interpretar |
|---|---|---|
| **Tamanho comprimido (`docker image inspect .Size`)** | **1,61 GB** (`1.606.478.537` bytes / ~1,50 GiB) | Base aproximada do armazenamento cobrado no ECR (~US$ 0,16/mês a US$ 0,10/GB-mês). |
| **Conteúdo dentro do contêiner (`du -sh`)** | `/app` (`.venv`): **1,5 GB**<br>`/cache/huggingface`: **1,2 GB**<br>`/opt/extensions/lambda-adapter`: **2,9 MB**<br>Base `python:3.12-slim`: ~160 MB | Total descompactado ≈ **2,9 GB** (bem abaixo do limite de 10 GB do AWS Lambda). |
| **Tamanho em `docker image ls` (Docker Desktop)** | **4,57 GB** | Inclui camadas e armazenamento do containerd. Para comparação: a imagem de desenvolvimento `diario-aberto-api:latest` tem **3,81 GB** *sem* o modelo (mais **1,265 GB** no volume `diario-aberto_cache_huggingface`, totalizando ~5,08 GB). |

Camadas principais (`docker history diario-aberto-lambda:latest`):

- `COPY /app/.venv /app/.venv`: **1,54 GB** (`torch` CPU, `transformers`, `scipy`, `sympy`, `sklearn`, `numpy`, `botocore`, `langgraph`, `fastapi`, etc.; `uv` e o cache de 1,2 GB do `uv` ficaram fora da imagem; `anthropic` e `mcp` foram removidos).
- `COPY /cache/huggingface /cache/huggingface`: **1,27 GB** (EmbeddingGemma 300M em `float32`).
- `COPY /lambda-adapter /opt/extensions/lambda-adapter`: **3,05 MB** (AWS Lambda Web Adapter `1.1.0`).
- Código da API em `app/`: ~620 KB no total.

---

## 2. Prova de ausência do token do Hugging Face

O token foi passado apenas via BuildKit (`--secret id=hf_token,env=HF_TOKEN`), lido de `/run/secrets/hf_token` durante a montagem e descartado antes do estágio final.

Verificações executadas após a montagem (sem imprimir o token):

1. `docker image inspect diario-aberto-lambda:latest --format '{{.Config.Env}}'` — não contém `HF_TOKEN`.
2. `docker history --no-trunc diario-aberto-lambda:latest` — nenhum `ARG`, `ENV` ou comando com o token.
3. Varredura em streaming sobre `docker save diario-aberto-lambda:latest`, inspecionando todos os metadados, camadas e arquivos internos (arquivos grandes lidos em blocos com sobreposição, mais busca por nomes suspeitos como `token`, `stored_tokens`, `.env`):

```text
rc=0 entradas_verificadas=24 ocorrencias_token=0
PROVA: TOKEN_AUSENTE_EM_TODAS_AS_CAMADAS
```

---

## 3. Tempo de subida, latência e memória

### Subida com o padrão da imagem (`AMBIENTE=producao`, `LLM_PROVEDOR=bedrock`)

- `GET /saude` → **HTTP 200** (`{"status":"ok","banco":"ok"}`) em **0,904 s**.
- Isso confirma que `LLMBedrock` não acessa a AWS nem exige credenciais na subida do servidor.

### Medição com `POST /perguntas` (`AMBIENTE=desenvolvimento`, `LLM_PROVEDOR=falso`, `AGENTE_MODO=simples`)

| Limite `--memory` | `/saude` | 1ª pergunta (carrega modelo) | 2ª pergunta | 3ª pergunta | 4ª pergunta | `cgroup.peak` | `docker stats` pico | OOM |
|---|---|---|---|---|---|---|---|---|
| `3g` (3072 MB) | 0,873 s | **3,255 s** | 0,135 s | 0,202 s | 0,136 s | 735,6 MiB | 729,4 MiB | não |
| `2g` (2048 MB) | 0,858 s | **3,144 s** | 0,140 s | 0,089 s | 0,090 s | 841,4 MiB | 724,5 MiB | não |
| `1536m` (1536 MB) | 1,122 s | **3,533 s** | 0,202 s | 0,271 s | 0,321 s | 749,2 MiB | 730,8 MiB | não |
| `1280m` (1280 MB) | 1,634 s | **3,819 s** | 0,133 s | 0,061 s | 0,056 s | 759,8 MiB | 740,9 MiB | não |

**Nota sobre a 1ª execução em `AGENTE_MODO=grafo`:** na primeira rodada logo após o build (com `--memory=3g` e `AGENTE_MODO=grafo`), `/saude` respondeu em **1,615 s** e a 1ª `POST /perguntas` carregou o EmbeddingGemma offline e buscou os 3 trechos em **5,795 s** (2ª: **0,115 s**, 3ª: **0,073 s**). O status retornado foi `503 llm_indisponivel` porque `LLMFalso._resposta_padrao` não tem resposta padrão para um dos esquemas do modo `grafo` (o modo `simples` retornou `200 OK` em todas as chamadas acima).

### Medição detalhada de memória real (`VmRSS` vs `docker stats`)

Após a 1ª `POST /perguntas` em `3g` (`AGENTE_MODO=simples`):

```text
VmSize:   6330708 kB
VmHWM:    1283980 kB (~1254 MiB)
VmRSS:    1283980 kB (~1254 MiB)
RssAnon:   739608 kB (~722 MiB)
RssFile:   544368 kB (~532 MiB)
--- memory.stat (cgroup) ---
anon   757624832 (~722 MiB)
file    33861632 (~32 MiB)
kernel  17670144 (~17 MiB)
```

> **Por que `docker stats` subestimou a memória?** No Docker Desktop com `overlayfs`, páginas de `model.safetensors` já lidas em execuções anteriores ficam no cache de página da VM e não entram no contador `file` do cgroup do novo contêiner. No Lambda real (com ambiente frio), o processo precisa alocar **todo** o conjunto de trabalho (`RssAnon` ~722 MiB + `RssFile` ~532 MiB já somam **~1,25 GiB** antes de incluir `boto3`, o modo `grafo` e picos de requisições).

---

## 4. Cabe no AWS Lambda?

### Cabe nos 10 segundos de inicialização?

**Sim, com folga.**

- `GET /saude` ficou pronto em **0,86–1,63 s** (`0,904 s` no padrão de produção).
- O EmbeddingGemma é carregado **de forma preguiçosa** em `app/busca/embeddings.py` somente na primeira `POST /perguntas`, fora da fase de `INIT`.
- O `Dockerfile.lambda` usa `AWS_LWA_READINESS_CHECK_PROTOCOL=tcp`, então o Lambda Web Adapter considera a API pronta assim que o Uvicorn abre a porta `8000` — mesmo se o Neon estiver dormindo.

### Memória e timeout recomendados

| Configuração | Valor recomendado | Motivo |
|---|---|---|
| **Memória (mínimo seguro)** | **2048 MB** (2 GB) | Cobre ~1,25 GiB de `VmRSS` medido + margem para `boto3`, `grafo`, `model.safetensors` em cache frio e picos. |
| **Memória (melhor velocidade)** | **3008 MB** (~3 GB) | Se o limite da conta permitir: no Lambda a CPU cresce junto com a memória, acelerando o carregamento do modelo na 1ª pergunta. |
| **Timeout da função** | **60 segundos** | Dá margem para carga preguiçosa do modelo (~3–6 s local, podendo ser maior em ambiente frio), despertar do Neon (~1–5 s), chamada ao Bedrock Nova Lite e 1 possível nova tentativa do LangGraph. |

Depois da primeira chamada real no Lambda, confira o campo `Max Memory Used` na linha `REPORT` do CloudWatch Logs para ajustar a memória com precisão.

---

## 5. O que NÃO foi testado localmente e opções se apertar na AWS

Não foi possível testar sem usar AWS/Neon:

- Tempo real de cold start na infraestrutura do Lambda (download/leitura fria da imagem de 1,61 GB comprimido).
- Latência real do **Amazon Nova Lite** no Bedrock (some ~0,5–2 s por chamada do LLM).
- Tempo real para o **Neon** acordar depois de 5 minutos parado.
- Consumo exato de memória do modo `grafo` + `boto3` em execução real no Lambda.

Se na medição real no Lambda ficar lento ou não couber no limite de memória da conta, **não troque o modelo em silêncio** — apresente os números ao Micael e avalie:

1. Reduzir o tamanho da imagem separando `app/api/interno.py` de `app/api/main.py` (hoje `app/alertas`, `app/coleta` e `pypdf` vão na imagem só por causa do import no carregamento do módulo).
2. Uma versão mais leve do mesmo modelo (exige refazer embeddings e avaliação).
3. Um modelo de embeddings do Bedrock (tira PyTorch + EmbeddingGemma da imagem, mas exige refazer embeddings, avaliação e ampliar a função IAM).
