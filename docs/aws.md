# Guia de publicação na AWS: Lambda + Neon (iniciante)

> **Decisão atual (30/12/2026):** a hospedagem em produção usa **AWS Lambda** (imagem de contêiner `arm64`) + **Neon** (PostgreSQL com pgvector, plano gratuito), substituindo EC2, Elastic IP, security group, Caddy e `docker-compose.producao.yml`. Veja [hospedagem-lambda-neon.md](../hospedagem-lambda-neon.md) e as medições em [medicoes-lambda.md](medicoes-lambda.md).

> **Pare antes de começar:**
> 1. **Só publique na AWS depois que a parte 1 cumprir as metas de avaliação** (`evals/perguntas.jsonl`).
> 2. **Cada passo que gera custo está marcado com `precisa do ok do Micael`.** Nada foi criado na AWS nem no Neon por este guia.
> 3. **Prazo da conta gratuita AWS:** o plano gratuito termina em **12/03/2027**. Sem mudar para o plano pago antes dessa data, a conta fecha e o site cai. No plano pago, os créditos continuam valendo até vencer, mas o que passar deles é cobrado. **Só o Micael decide e faz essa mudança.**

---

## O que já existe na conta AWS

| Item | Situação |
|---|---|
| **Região** | `us-east-1` (US East — N. Virginia) |
| **Crédito** | US$ 100 sem uso, vence em **12/09/2027** (inclui Bedrock e Lambda acima da cota grátis) |
| **Orçamento** | `diario-aberto-mensal` — US$ 5/mês, alertas por e-mail em 50%, 80% e 100% (conta antes dos créditos) |
| **Modelo Bedrock liberado** | `amazon.nova-lite-v1:0` |
| **Função IAM** | `diario-aberto-lambda` — permite só chamar o Nova Lite em `us-east-1` e gravar logs no CloudWatch (não crie chave de acesso) |
| **Limite da conta** | 10 execuções simultâneas do Lambda |

**Ainda não existe:** projeto no Neon, repositório no ECR, função Lambda nem Function URL.

### Custos esperados

- **Lambda:** [1 milhão de chamadas e 400 mil GB-segundo/mês grátis](https://aws.amazon.com/free/compute/).
- **Neon gratuito:** [1 GB por projeto](https://neon.com/pricing), sem cartão. Dorme após 5 min parado e acorda sozinho.
- **ECR:** cerca de [US$ 0,10 por GB-mês](https://aws.amazon.com/ecr/pricing/) (a imagem comprimida tem ~**1,61 GB**, ou seja, ~**US$ 0,16/mês** saindo do crédito).
- **Nova Lite (Bedrock):** pago por uso, protegido pelo `TETO_DIARIO_LLM_USD=0.50` no banco.

---

## Passo 1 — Trocar o token do Hugging Face (custo zero)

Antes de montar a imagem para publicar:

1. No Hugging Face, crie um **novo token de leitura** só para montar a imagem de produção.
2. Confirme que a conta continua com a licença de `google/embeddinggemma-300m` aceita.
3. Guarde o novo token no `.env` local (nunca no repositório) e **revogue** o token antigo se ele tiver sido usado em testes ou compartilhado.

> O token é usado **somente na montagem** da imagem Docker (via `--secret` do BuildKit). Ele **não** vai nas variáveis de ambiente do Lambda porque a imagem já roda com `HF_HUB_OFFLINE=1` e o modelo gravado dentro dela.

---

## Passo 2 — Criar o banco no Neon e salvar as URLs no `.env` (custo zero)

1. Crie uma conta gratuita em https://neon.com (sem cartão).
2. Crie um projeto na região mais próxima de `us-east-1` (AWS US East N. Virginia), para reduzir a latência entre Lambda e Neon.
3. No painel do Neon, copie **duas** connection strings:
   - **Pooled** (o host termina com **`-pooler`**, com `sslmode=require`) → salve em **`DATABASE_URL`** (usada pelo Lambda em produção).
   - **Direct / unpooled** (o host **não** tem `-pooler`, com `sslmode=require`) → salve em **`DATABASE_URL_DIRETA`** (usada no seu computador para migrações e coleta).
4. Salve as duas no `.env` local (que está no `.gitignore` e nunca vai para o Git):

```env
DATABASE_URL=postgresql://USUARIO:SENHA@ep-EXEMPLO-pooler.us-east-1.aws.neon.tech/neondb?sslmode=require
DATABASE_URL_DIRETA=postgresql://USUARIO:SENHA@ep-EXEMPLO.us-east-1.aws.neon.tech/neondb?sslmode=require
```

> **Por que duas URLs?** O Lambda abre conexões curtas e frequentes atrás do pooler (PgBouncer em modo transação). No código, `app/db.py` já desliga os prepared statements automáticos (`prepare_threshold=None`) e as rotas públicas não usam estado de sessão. Já `app/migrar.py` usa `pg_advisory_lock` (nível de sessão), por isso prefere `DATABASE_URL_DIRETA` e só cai em `DATABASE_URL` se ela estiver vazia.

---

## Passo 3 — Rodar migrações, coleta e indexação do computador para o Neon (custo zero)

A coleta e a indexação **não** rodam no Lambda; rodam no seu computador gravando direto no Neon.

Com o `.env` preenchido, exporte as URLs só na sessão do terminal (sem imprimir valores) e rode:

```bash
set -a; . ./.env; set +a

# 1) Cria extensão vector e tabelas (app/migrar.py já prefere DATABASE_URL_DIRETA)
uv run --no-sync python -m app.migrar

# 2) Coleta diários do período desejado usando a conexão direta (sem pool)
DATABASE_URL="$DATABASE_URL_DIRETA" uv run --no-sync python -m app.coleta.coletar \
  --desde 2026-11-01 --ate 2026-12-30

# 3) Gera embeddings e grava no Neon (use --lote menor se a conexão cair)
DATABASE_URL="$DATABASE_URL_DIRETA" uv run --no-sync python -m app.busca.indexar --lote 32
```

*(As migrações são idempotentes; rodar a coleta duas vezes no mesmo período não duplica diários.)*

---

## Passo 4 — Montar e conferir a imagem do Lambda no computador (custo zero)

```bash
set -a; . ./.env; set +a
DOCKER_BUILDKIT=1 docker build \
  --platform linux/arm64 \
  -f Dockerfile.lambda \
  --secret id=hf_token,env=HF_TOKEN \
  -t diario-aberto-lambda:latest \
  .
```

> **Nunca** passe o token como `--build-arg` nem em `ENV`. O `Dockerfile.lambda` lê o segredo de `/run/secrets/hf_token` apenas na etapa `builder` e copia só `/app/.venv` e `/cache/huggingface` para a imagem final.

Confira o tamanho e a arquitetura:

```bash
docker image inspect diario-aberto-lambda:latest \
  --format 'Arch={{.Architecture}} OS={{.Os}} Size={{.Size}}'
docker history diario-aberto-lambda:latest
```

Resultado já medido localmente em [medicoes-lambda.md](medicoes-lambda.md):

- Tamanho comprimido: **~1,61 GB** (descompactado ~2,9 GB, limite do Lambda é 10 GB).
- Token do Hugging Face: **0 ocorrências** em todas as camadas e metadados.
- `GET /saude`: **0,86–1,63 s** (cabe nos 10 s de inicialização do Lambda).
- Memória real (`VmRSS`): **~1,25 GiB** após carregar o EmbeddingGemma.

---

## Passo 5 — Criar repositório no ECR e enviar a imagem (`precisa do ok do Micael`)

O armazenamento no ECR custa ~US$ 0,10/GB-mês (~**US$ 0,16/mês** para ~1,61 GB, saindo do crédito).

1. No console da AWS (**região `us-east-1`**), abra **Amazon ECR → Repositories → Create repository**:
   - Visibilidade: **Private**
   - Nome: `diario-aberto-api`
   - Anote a URI do repositório: `<ID_DA_CONTA>.dkr.ecr.us-east-1.amazonaws.com/diario-aberto-api`.
2. Pelo terminal (com AWS CLI já autenticado pelo Micael — sem criar chave salva no projeto):

```bash
REGIAO="us-east-1"
CONTA="<ID_DA_CONTA>"
REPO="${CONTA}.dkr.ecr.${REGIAO}.amazonaws.com/diario-aberto-api"

aws ecr get-login-password --region "$REGIAO" \
  | docker login --username AWS --password-stdin "${CONTA}.dkr.ecr.${REGIAO}.amazonaws.com"

docker tag diario-aberto-lambda:latest "${REPO}:v1"
docker push "${REPO}:v1"
```

---

## Passo 6 — Criar a função Lambda `arm64` (`precisa do ok do Micael`)

Cobra apenas por uso (com cota grátis mensal de 1 milhão de chamadas e 400 mil GB-segundo).

1. No console da AWS (**região `us-east-1`**), abra **AWS Lambda → Create function**.
2. Escolha **Container image**:
   - **Function name:** `diario-aberto-api`
   - **Container image URI:** selecione `diario-aberto-api:v1` no ECR.
   - **Architecture:** **`arm64`**.
   - **Execution role:** escolha **Use an existing role** → **`diario-aberto-lambda`**.
3. Depois de criar, abra **Configuration → General configuration → Edit**:
   - **Memory:** **`2048 MB`** (mínimo seguro pela medição) ou **`3008 MB`** (melhor velocidade de cold start, se o limite da conta permitir).
   - **Timeout:** **`60 seconds`** (folga para carga preguiçosa do modelo + despertar do Neon + chamada ao Nova Lite).
   - **Ephemeral storage:** `512 MB` (padrão; o modelo já está dentro da imagem, não é gravado em `/tmp`).
4. **Concorrência reservada:** hoje a conta já tem limite de **10 execuções simultâneas**, o que segura o gasto. Se a AWS aumentar esse limite no futuro, abra **Configuration → Concurrency → Edit** e defina uma concorrência reservada menor que 10 (ex.: **`5`**) só para esta função.

---

## Passo 7 — Configurar variáveis de ambiente no Lambda

Em **Configuration → Environment variables**, adicione:

| Variável | Valor | Observação |
|---|---|---|
| `AMBIENTE` | `producao` | Já vem na imagem; bloqueia qualquer LLM diferente de Bedrock + Nova Lite. |
| `LLM_PROVEDOR` | `bedrock` | Já vem na imagem. |
| `LLM_MODELO` | `amazon.nova-lite-v1:0` | Modelo liberado na conta em `us-east-1`. |
| `AWS_REGION` | `us-east-1` | Mesma região da função IAM e do Bedrock. |
| `DATABASE_URL` | *(URL pooled do Neon com `-pooler` e `sslmode=require`)* | Nunca coloque `DATABASE_URL_DIRETA` no Lambda. |
| `SAL_IP` | *(gerar com `openssl rand -hex 32`)* | **Obrigatório.** Sem ele, cada instância do Lambda gera um sal em memória diferente e o limite por IP não funciona direito. |
| `CONFIAR_PROXY` | `true` | Necessário para ler o IP real do cliente (veja o Passo 8). |
| `CORS_ORIGENS` | `https://micaeltoscano.github.io` | Origens permitidas no navegador (separadas por vírgula, sem barra no final). Sem esta variável, o padrão do código é `https://micaeltoscano.github.io,http://localhost:5173,http://127.0.0.1:5173`. Em produção, restrinja ao domínio do site publicado. |
| `LIMITE_PERGUNTAS_POR_IP_HORA` | `10` | Proteção contra abuso. |
| `TETO_DIARIO_LLM_USD` | `0.50` | Trava o gasto diário com o LLM no banco. |
| `AGENTE_MODO` | `grafo` | Padrão do projeto. |
| `MUNICIPIO` | `Maceió` | Ajuste se o recorte mudar. |
| `TERRITORIO_ID` | `2704302` | Código IBGE do município. |

**NÃO defina no Lambda:** `HF_TOKEN` (modelo já está na imagem com `HF_HUB_OFFLINE=1`), `TOKEN_INTERNO` (deixa `/interno/*` fechado com `503`), `ANTHROPIC_API_KEY`, `AWS_ACCESS_KEY_ID` nem `AWS_SECRET_ACCESS_KEY`.

Já vêm gravadas no `Dockerfile.lambda`: `HF_HOME=/cache/huggingface`, `HF_HUB_OFFLINE=1`, `TRANSFORMERS_OFFLINE=1`, `PORT=8000`, `AWS_LWA_PORT=8000`, `AWS_LWA_READINESS_CHECK_PROTOCOL=tcp`.

---

## Passo 8 — Criar a Function URL pública com HTTPS (sem CORS na AWS) (`precisa do ok do Micael`)

A Function URL em si não tem custo fixo além das chamadas ao Lambda, mas **torna a API acessível na internet pública**.

1. Na função `diario-aberto-api`, abra **Configuration → Function URL → Create function URL**.
2. Configurações:
   - **Auth type:** `NONE` (endpoint público; a proteção vem de `LIMITE_PERGUNTAS_POR_IP_HORA` e `TETO_DIARIO_LLM_USD`).
   - **Invoke mode:** `BUFFERED` (padrão).
   - **CORS:** **deixe desmarcado (SEM CORS na Function URL).** O CORS já é tratado pelo próprio FastAPI via `CORS_ORIGENS` (Passo 7), que libera só `GET /saude` e `POST /perguntas` (métodos `GET`/`POST`/`OPTIONS`, cabeçalho `Content-Type`, sem credenciais), expõe `Retry-After` para a contagem do erro `429` no navegador e mantém `/interno/*` sem CORS. **Ligar CORS nos dois lugares (Function URL e FastAPI) duplica os cabeçalhos `Access-Control-Allow-Origin` e o navegador recusa a resposta.**
3. Copie a URL gerada: `https://<id>.lambda-url.us-east-1.on.aws/`.

> **Lembrete:** CORS não protege a API contra chamadas diretas (`curl` ou scripts). Quem limita abuso e custo são `LIMITE_PERGUNTAS_POR_IP_HORA` e `TETO_DIARIO_LLM_USD` no backend.

### Como o IP do cliente chega (`CONFIAR_PROXY=true`)

Conferido na documentação oficial da AWS:

- Em **Lambda Function URL** (formato de payload 2.0, [Invoking Lambda function URLs](https://docs.aws.amazon.com/lambda/latest/dg/urls-invocation.html)), o IP real da conexão TCP vem em **`requestContext.http.sourceIp`**. A página não documenta `X-Forwarded-For` como cabeçalho sanitizado para Function URL.
- O **AWS Lambda Web Adapter v1.1.0** grava `requestContext` no cabeçalho interno **`x-amzn-request-context`** (sobrescrevendo qualquer valor enviado pelo cliente).
- Já em **Lambda Web Functions** ([HTTP requests and responses](https://docs.aws.amazon.com/lambda/latest/dg/web-functions-http.html)), a AWS documenta que o IP do cliente é anexado como o **último** valor de `X-Forwarded-For`.

Por isso, com **`CONFIAR_PROXY=true`**, `app/api/limites.py`:

1. Lê **primeiro** `x-amzn-request-context` → `http.sourceIp` (imune a `X-Forwarded-For` forjado em Function URL).
2. Se esse cabeçalho não existir, lê o **último** IP válido de `X-Forwarded-For` (funciona com Caddy, ALB e Lambda Web Functions).

> **Atenção:** se no futuro colocar o **CloudFront** na frente da Function URL, tanto `http.sourceIp` quanto o último IP de `X-Forwarded-For` passarão a ser o IP da borda do CloudFront.

---

## Passo 9 — Conferir funcionamento, limites e registros (antes de divulgar o link)

Substitua `<URL>` pela Function URL gerada:

```bash
# 1) Saúde (também acorda o Neon se estiver parado)
curl -i "https://<URL>/saude"

# 2) Rotas internas devem permanecer fechadas (HTTP 503)
curl -i "https://<URL>/interno/alertas/pendentes"

# 3) Uma pergunta real
curl -i -X POST "https://<URL>/perguntas" \
  -H "Content-Type: application/json" \
  -d '{"pergunta": "Teve concurso recentemente?"}'

# 4) Preflight CORS (origem permitida -> 204 com UM único Access-Control-Allow-Origin; não consome limite)
curl -i -X OPTIONS "https://<URL>/perguntas" \
  -H "Origin: https://micaeltoscano.github.io" \
  -H "Access-Control-Request-Method: POST" \
  -H "Access-Control-Request-Headers: Content-Type"

# 5) Origem fora da lista -> não deve retornar Access-Control-Allow-Origin
curl -i "https://<URL>/saude" -H "Origin: https://origem-nao-permitida.example"
```

No console da AWS, abra **Monitor → View CloudWatch logs**:

- Confira a linha `REPORT` da primeira pergunta e anote **`Max Memory Used`** e **`Duration`**.
  - Se `Max Memory Used` ficar perto do limite configurado, aumente a memória.
- Confira que **nenhum** log contém texto da pergunta, resposta, CPF ou IP puro.
- Faça 11 perguntas seguidas do mesmo IP (depois volte o teste) para confirmar que a 11ª devolve **HTTP 429** com cabeçalho `Retry-After`.
- Confirme no e-mail que o orçamento `diario-aberto-mensal` continua ativo.

---

## Passo 10 — Limpeza de consultas com mais de 30 dias e monitoramento

**Escolha mais simples:** rodar os comandos **do computador do Micael** (custo zero, sem criar EventBridge nem segunda função Lambda). Basta rodar uma vez por semana ou por mês:

```bash
set -a; . ./.env; set +a

# Apaga consultas com mais de 30 dias (mantém diários, páginas e trechos)
DATABASE_URL="$DATABASE_URL_DIRETA" uv run --no-sync python -m app.agente.limpar --dias 30

# Resumo de uso, latência, erros e custo dos últimos 7 dias
DATABASE_URL="$DATABASE_URL_DIRETA" uv run --no-sync python -m app.monitoramento.resumo --dias 7
```

Se preferir automatizar no seu computador (macOS/Linux), adicione no `crontab -e` uma execução mensal/semanal chamando o mesmo script. Se no futuro quiser 100% na nuvem, pode-se criar um agendamento com EventBridge — não incluído agora para manter custo e complexidade mínimos.

---

## Passo 11 — Como trocar o token do Hugging Face depois

1. Crie o novo token de leitura no Hugging Face e atualize o `.env` local.
2. Remonte a imagem (`Passo 4`), envie nova tag (`:v2`) ao ECR (`Passo 5`) e atualize a imagem da função Lambda (**Code → Deploy new image**).
3. Revogue o token antigo no Hugging Face.

*(Não é preciso mexer nas variáveis de ambiente do Lambda.)*

---

## Passo 12 — Prazos críticos e fim dos créditos

- **Até 12/03/2027:** decidir se vai mudar a conta AWS para o **plano pago** (só o Micael faz essa mudança). Sem isso, a conta gratuita fecha e o site cai.
- **Até 12/09/2027 (ou quando o crédito acabar):**
  1. Faça um backup final do Neon do seu computador:
     ```bash
     set -a; . ./.env; set +a
     pg_dump "$DATABASE_URL_DIRETA" --no-owner | gzip > "backup_diario_$(date +%Y-%m-%d).sql.gz"
     ```
  2. Grave um **vídeo curto** mostrando o projeto funcionando (para o portfólio sobreviver ao desligamento).
  3. Confira no `README.md` se a execução local com `LLM_PROVEDOR=falso` continua funcionando.
  4. Para encerrar os gastos na AWS:
     - Apague a **Function URL** e a **função Lambda** `diario-aberto-api`.
     - Apague o repositório **ECR** `diario-aberto-api` (evita cobrança mensal de armazenamento).
     - Revogue o token de leitura do Hugging Face se não for mais usá-lo.
     - Confira em **Billing and Cost Management** nos dias seguintes se a cobrança zerou.
