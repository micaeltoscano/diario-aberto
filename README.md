# Diário Aberto

O **Diário Aberto** responde perguntas sobre diários oficiais de municípios brasileiros e sempre mostra a data, a página e o link de onde tirou a resposta. Quando não encontra base nos diários coletados, responde que não encontrou.

> **Versão em testes. As respostas podem conter erros, confira sempre a fonte.**
>
> **Avisos importantes:**
> - **As respostas não substituem a leitura do diário oficial.**
> - **As perguntas enviadas são registradas para monitoramento e apagadas após 30 dias.**

## Estado atual: resultado real da avaliação (31/12/2026)

Site: https://micaeltoscano.github.io/diario-aberto

As 30 perguntas de `evals/perguntas.jsonl` (20 com resposta e 10 sem resposta, conferidas no PDF) foram feitas à API publicada, com o **Amazon Nova Lite**. As respostas e a contagem saem de `python -m evals.avaliar_api --conjunto avaliacao`.

| Meta | 30/12, modo grafo | 31/12, modo assistido | Meta | Bateu? |
|---|---|---|---|---|
| Resposta com a fonte certa | 14/20 | 18/20 e 19/20 (duas rodadas seguidas) | 16/20 | Sim |
| "Não encontrei" quando não há resposta | 10/10 | 10/10 | 9/10 | Sim |
| Afirmações sem apoio no trecho (revisão manual) | 3 | não refeita por completo | 0 | **Não** |

**Como ler estes números:** as melhorias de 31/12 foram feitas olhando os erros destas mesmas 30 perguntas. O gabarito e os textos enviados ao modelo não contêm as respostas, mas o resultado em perguntas novas tende a ser menor. Falta medir com um conjunto novo.

Além delas, `evals/bateria_usuario.jsonl` guarda 70 mensagens escritas como gente de verdade escreve: com erro de digitação, sem cidade, com várias perguntas juntas ou fora do assunto. Elas não têm gabarito: a leitura é manual.

Erros conhecidos:

- **p13:** a resposta está na página seguinte à que a busca encontra, e o modelo ainda não a vê.
- **p04:** às vezes responde certo, às vezes diz que não encontrou.
- **p05:** cita a página certa, mas a resposta muda entre rodadas e pode sair sem o "Não" que o parecer afirma.

### Como o modo assistido evita respostas erradas

1. O lugar é resolvido pelo código: cidade com erro de digitação, estado, região, apelido e cidades de mesmo nome.
2. O modelo precisa copiar a frase do diário que apoia a resposta, e o código confere se ela existe no trecho.
3. Uma segunda leitura, sem ver a primeira resposta, confirma se o trecho traz o dado pedido.
4. Listas de concursos são montadas pelo código, com o prazo lido do próprio edital.
5. Quando o teto diário de gasto com o modelo acaba, o site responde só com a lista feita pelo código, avisa a pessoa e não faz nenhuma chamada paga.

## Visão geral e arquitetura

O PostgreSQL com `pgvector` fica no centro: a coleta escreve nele, e as perguntas, alertas, servidor MCP e tela web leem dele.

```text
Coleta        Querido Diário -> PDF/texto por página -> trechos -> embeddings (EmbeddingGemma 300M) -> PostgreSQL/pgvector
                                                                                                            |
Perguntas     pessoa -> Tela web (TypeScript) ou cliente MCP ou curl                                        |
                     -> FastAPI (POST /perguntas)                                                           |
                     -> agente (LangGraph: interpreta data -> busca -> avalia -> 1 nova tentativa)          |
                     -> LLM responde em JSON com IDs -> código confere IDs e monta fontes do banco <--------+

Alertas       n8n (agenda diária 8h America/Fortaleza)
(parte 2)     -> POST /interno/coletas -> coleta + embeddings + compara temas
              -> LLM confere relevância e resume -> GET /interno/alertas/pendentes
              -> n8n agrupa por destinatário, envia e-mail SMTP -> POST /interno/alertas/{id}/enviado
```

### Entregas do projeto

- **Parte 1 (concluída em código):** coleta do Querido Diário, extração por página, divisão em trechos, embeddings com `google/embeddinggemma-300m`, busca vetorial exata, agente com LangGraph, API FastAPI (`/saude` e `/perguntas`), provedores de LLM atrás da interface única (`falso`, `bedrock` e `anthropic`), conjunto de avaliação (`evals/`) e testes automatizados.
- **Parte 2 — Alertas com n8n:** detalhada em [`docs/alertas.md`](docs/alertas.md).
- **Parte 3 — Monitoramento, limites e publicação na AWS:** detalhada em [`docs/aws.md`](docs/aws.md).
- **Parte 4 — Servidor MCP e tela web em TypeScript:** detalhada em [`docs/mcp-e-tela.md`](docs/mcp-e-tela.md).

## Estrutura do repositório

```text
app/
  api/            rotas FastAPI (/saude, /perguntas, /interno/*) e limites de uso
  coleta/         cliente Querido Diário, extração de PDF e divisão em trechos
  busca/          EmbeddingGemma 300M, indexação em lotes e busca híbrida (vetorial + textual com RRF)
  agente/         interpretação de datas, resposta estruturada, LangGraph, privacidade e limpeza
  llm/            interface única (base.py) e provedores (falso.py, bedrock.py, anthropic.py)
  alertas/        temas, geração de alertas e CLI (parte 2)
  mcp/            servidor MCP somente leitura via stdio (parte 4)
  monitoramento/  resumo de uso, latência, erros, tokens e custo
migracoes/        arquivos SQL versionados
evals/            perguntas de avaliação, validação, calibração e resultados
n8n/              fluxo exportado sem credenciais (parte 2)
web/              tela em TypeScript + Vite (parte 4)
docs/             guias de alertas, MCP/tela e publicação na AWS (Lambda + Neon)
tests/            testes automatizados com pytest (sem custo de API)
```

## Como subir localmente

### 1. Pré-requisitos

- Docker e Docker Compose v2
- Python 3.12 e [`uv`](https://docs.astral.sh/uv/) (para rodar comandos de coleta, indexação, testes e avaliações fora do container)
- [Poppler](https://poppler.freedesktop.org/) (`pdftotext`) para extrair texto dos PDFs na coleta local (`brew install poppler` no macOS ou `sudo apt install poppler-utils` no Linux) — evita texto corrompido (bytes nulos e espaços quebrados) e preserva a ordem de leitura em colunas; sem ele, o código usa `pypdf` com aviso no log.
- Conta no Hugging Face para baixar os pesos do modelo de embeddings

### 2. Aceitar a licença Gemma e configurar o `.env`

O modelo `google/embeddinggemma-300m` exige aceite de licença antes do download:

1. Acesse [huggingface.co/google/embeddinggemma-300m](https://huggingface.co/google/embeddinggemma-300m), entre na sua conta e aceite a licença.
2. Crie um **token de leitura** em [huggingface.co/settings/tokens](https://huggingface.co/settings/tokens).
3. Copie o arquivo de exemplo e preencha o token no seu `.env` local (nunca versione o `.env`):

   ```bash
   cp .env.example .env
   ```

   Edite `.env` e preencha:

   ```env
   HF_TOKEN=seu_token_de_leitura
   LLM_PROVEDOR=falso
   ```

   Com `LLM_PROVEDOR=falso` você roda todo o projeto localmente sem gastar nada. Para usar provedor pago depois, configure `LLM_PROVEDOR=bedrock` (com credenciais AWS pela cadeia padrão e `AWS_REGION`) ou `LLM_PROVEDOR=anthropic` (com `ANTHROPIC_API_KEY`).

### 3. Subir banco e API

```bash
docker compose up -d --build --wait
```

As migrações SQL rodam automaticamente na subida da API. As portas ficam publicadas somente em `127.0.0.1` (`8000` para a API e `5432` para o banco).

Confira se está tudo no ar:

```bash
curl -i http://127.0.0.1:8000/saude
```

Para instalar as dependências locais do Python com `uv`:

```bash
uv sync
```

*(Para aplicar migrações manualmente: `uv run --no-sync python -m app.migrar`.)*

## Cobertura e coleta

O Diário Aberto deixou de coletar apenas Maceió e passou a cobrir municípios de todo o Brasil a partir de quatro fontes municipais oficiais/abertas, além do Diário Oficial da União. A coleta diária roda no **GitHub Actions** (`.github/workflows/coleta-diaria.yml`, com várias tentativas por dia a partir das 6h17 de Fortaleza; a primeira faz a coleta do dia e as outras trazem dias antigos até completar 90), nunca no AWS Lambda. Os sites da Prefeitura de João Pessoa e da Imprensa Nacional recusam acessos do GitHub, então essas duas fontes ficam desativadas ali (`FONTES_DESATIVADAS`): o que existe delas no banco veio de coletas locais.

### Fontes integradas e cobertura medida (30/12/2026)

| Fonte | Módulo | Cobertura potencial | Cobertura medida no banco `diario_aberto` | Período testado |
|---|---|---|---|---|
| **Querido Diário nacional** | `app/coleta/fontes/querido_diario_nacional.py` | 510 municípios nível 3 (445 parciais) | **48 municípios** em **10 UFs** (165 diários, 3.593 págs., 11.722 trechos — inclui o histórico de Maceió/AL sem filtro de tema) | `2026-10-01` a `2026-12-30` |
| **SIGPub / FAMUP** | `app/coleta/fontes/sigpub.py` | 2.273 municípios em 20 UFs (21 portais cadastrados; 122 prefeituras na FAMUP/PB) | **94 municípios** da PB (387 diários, 202 págs., 589 trechos após o refiltro de tema)* | `2026-12-01` a `2026-12-30` |
| **DOM/SC (CIGA Dados)** | `app/coleta/fontes/dom_sc.py` | ~291 municípios de SC (via ZIPs em `dados.ciga.sc.gov.br`, sem `/api/`, `Crawl-Delay: 10`) | **116 municípios** de SC (343 diários, 250 págs., 2.265 trechos) | `2026-12-29` a `2026-12-30` |
| **João Pessoa (DOE-JP)** | `app/coleta/fontes/joao_pessoa.py` | 1 município (capital da PB, fora da FAMUP; adaptado de `pb_joao_pessoa.py` sem Zyte) | **1 município** (30 diários, 22 págs., 115 trechos) | `2026-12-01` a `2026-12-30` |

*\*Na coleta inicial da FAMUP/PB foram vistas 107 entidades municipais e 94 tiveram páginas aceitas pelo filtro antigo (676 páginas / 1.932 trechos); após o refiltro de tema (`app.coleta.refiltrar_tema`), restaram 202 páginas / 589 trechos sem licitações. No total, as 4 fontes municipais cobrem **259 municípios em 12 UFs**.*

As pesquisas completas de cobertura e termos estão em [`docs/ampliar-cobertura.md`](docs/ampliar-cobertura.md) e [`docs/fontes/`](docs/fontes/).

### Como rodar a coleta diária e cada coletor

1. **Coleta diária unificada (recomendada)** — roda as 4 fontes em sequência (tolerando falha de uma fonte), prioriza municípios mais pedidos em `pedidos_municipio`, indexa trechos pendentes (`app.busca.indexar`), aplica a janela de retenção (`app.coleta.limpar_antigos`), marca pedidos atendidos (`app.coleta.pedidos --marcar-atendidos`), registra a execução em `execucoes_coleta` e impede duas execuções simultâneas com `advisory lock`:

   ```bash
   uv run --no-sync python -m app.coleta.diaria --dias 3
   # Opções: --fontes querido_diario,sigpub,dom_sc,joao_pessoa --portais famup --simular
   ```

2. **Coletores individuais** (todos aceitam `--simular` para não gravar no banco):

   ```bash
   # Querido Diário nacional (busca por termos do tema em todo o Brasil)
   uv run --no-sync python -m app.coleta.fontes.querido_diario_nacional --desde 2026-12-29 --ate 2026-12-30

   # SIGPub (ex.: FAMUP/PB; outros portais em PORTAIS_SIGPUB)
   uv run --no-sync python -m app.coleta.fontes.sigpub --portal famup --desde 2026-12-29 --ate 2026-12-30

   # DOM/SC via pacotes ZIP abertos do CIGA (respeita Crawl-Delay: 10 s)
   uv run --no-sync python -m app.coleta.fontes.dom_sc --desde 2026-12-29 --ate 2026-12-30

   # João Pessoa (DOE-JP, respeita robots.txt e 1 req/s)
   uv run --no-sync python -m app.coleta.fontes.joao_pessoa --desde 2026-12-29 --ate 2026-12-30

   # Coletor legado de um único município (TERRITORIO_ID)
   uv run --no-sync python -m app.coleta.coletar --desde 2026-10-01 --ate 2026-12-30
   ```

3. **Gerar embeddings dos trechos pendentes** (padrão: `EMBEDDING_DIMENSOES=256` em `halfvec(256)`):

   ```bash
   uv run --no-sync python -m app.busca.indexar --lote 32
   ```

4. **Testar a busca diretamente no terminal** (sem LLM; padrão `BUSCA_MODO=hibrida`):

   ```bash
   uv run --no-sync python -m app.busca.buscar "edital de concurso" --limite 5
   ```

   Aceita filtros opcionais `--data-inicio AAAA-MM-DD` e `--data-fim AAAA-MM-DD`.

### Filtro do tema, janela de dias e fila de pedidos

- **Filtro do tema (`app/coleta/tema.py`):** grava apenas páginas sobre concursos e processos seletivos, mantendo o número real da página no PDF (`#page=N`). Termos fortes (`concurso público`, `processo seletivo`, `seleção simplificada`, `PSS`, `convocação/nomeação/posse de aprovados`, `homologação/resultado de concurso`, `edital de abertura de concurso`, `estágio`, `residência médica/jurídica/multiprofissional`) aceitam a página sozinhos; termos fracos (`edital`, `homologação`, `convocação`, `nomeação`) exigem contexto do tema (~200 caracteres) e não podem estar em contexto de licitação/pregão/Lei 14.133 nem de cargo em comissão. Tolera PDFs que perderam a letra `"s"`.
- **Janela de retenção (`JANELA_DIAS=90`):** mantém somente os últimos 90 dias de diários (em cascata, remove `paginas` e `trechos` antigos). Para inspecionar ou rodar manualmente:

  ```bash
  uv run --no-sync python -m app.coleta.limpar_antigos --dias 90 --simular
  uv run --no-sync python -m app.coleta.limpar_antigos --dias 90
  ```

- **Fila de pedidos de municípios (`app/coleta/pedidos.py`):** quando alguém pergunta sobre um município ainda sem diários no banco, apenas o código IBGE e o contador agregado são registrados em `pedidos_municipio` (sem IP nem texto da pergunta). A coleta diária prioriza os municípios mais pedidos e marca como atendidos os que passam a ter diários:

  ```bash
  uv run --no-sync python -m app.coleta.pedidos --listar
  uv run --no-sync python -m app.coleta.pedidos --marcar-atendidos
  ```

### Limite de 1 GB do Neon e espaço medido

O plano gratuito do Neon oferece **1 GB**. Os números reais medidos no banco local `diario_aberto` em 30/12/2026 explicam por que o filtro de tema, a janela de 90 dias e os vetores de 256 dimensões são obrigatórios:

- **Maceió sem filtro (3 meses):** 98 diários, 10.735 trechos, **86 MB** só na tabela `trechos` — apenas **1.493 trechos (14%)** tratam de concursos/processos seletivos.
- **Vetor `embedding vector(768)` × `embedding_256 halfvec(256)`:** **3.076 bytes/trecho** contra **520 bytes/trecho** (~**5,9× menor**).
- **Médias medidas por trecho:** `texto` = **1.153 bytes**, `texto_tsv` = **1.721 bytes**, `embedding_256` = **520 bytes** (legado `embedding` 768d = **3.076 bytes**).
- **Tamanho total do banco local em 30/12/2026 (com as 4 fontes + histórico Maceió + DOU em teste):** **155 MB** (`trechos`: 130 MB, sendo 33 MB tabela + 22 MB índices + TOAST com os vetores legados 768d; `paginas`: 15 MB; `diarios`: 776 kB; `municipios`: 608 kB). Sem a coluna legada 768d e sem o histórico sem filtro de Maceió, o custo por município fica bem menor.

## Como perguntar pela API

```bash
curl -s -X POST http://127.0.0.1:8000/perguntas \
  -H "Content-Type: application/json" \
  -d '{"pergunta": "Quais editais de processo seletivo saíram recentemente?"}'
```

Exemplo de resposta (dados fictícios):

```json
{
  "encontrou": true,
  "resposta": "Saiu um processo seletivo para enfermagem, com 12 vagas.",
  "fontes": [
    {
      "municipio": "Cidade Exemplo",
      "data": "2026-01-15",
      "pagina": 47,
      "link": "https://exemplo.org/diario.pdf",
      "trecho": "Fica aberto o processo seletivo..."
    }
  ],
  "aviso": "Esta resposta é gerada automaticamente e não substitui a leitura do diário oficial. As perguntas são registradas e apagadas após 30 dias."
}
```

Se o LLM estiver fora do ar, a API responde `503` e, quando possível, inclui os trechos encontrados sem resumo.

## Como rodar testes

Os testes automatizados usam apenas o LLM falso e clientes simulados (sem chamadas pagas). Informe um banco de teste separado para nunca alterar o banco de desenvolvimento:

```bash
TEST_DATABASE_URL="postgresql://diario:diario@127.0.0.1:5432/diario_aberto_teste" \
  uv run --no-sync pytest -q
```

Para testar apenas a camada de LLM:

```bash
TEST_DATABASE_URL="postgresql://diario:diario@127.0.0.1:5432/diario_aberto_teste" \
  uv run --no-sync pytest tests/test_llm.py -q
```

Para validar os arquivos Compose:

```bash
docker compose config -q
```

## Avaliações

O roteiro completo de validação, busca, calibração e revisão humana está em [`evals/README.md`](evals/README.md).

Comandos principais:

```bash
uv run --no-sync python -m evals.validar
uv run --no-sync python -m evals.avaliar --etapa busca
uv run --no-sync python -m evals.calibrar
uv run --no-sync python -m evals.avaliar --etapa completa --modo grafo
```

### Escolha da busca híbrida como padrão

A busca híbrida (`BUSCA_MODO=hibrida`, combinando similaridade vetorial exata e busca textual `OR` do PostgreSQL via RRF) passou a ser o padrão após superar a vetorial pura na avaliação de busca. A migração `migracoes/007_tsvector_trechos.sql` adiciona a coluna gerada armazenada `texto_tsv` com índice GIN, evitando recomputar `to_tsvector` dentro de `ts_rank` (com o mesmo `top-5` nas 30 perguntas, 0 diferenças):

| Modo / etapa | Página certa no top-5 (meta 16/20) | Tempo total (30 perguntas) | Média por pergunta | Média após aquecimento (`p02`–`p30`) |
|---|---|---|---|---|
| `vetorial` | 15/20 | 7.898 ms | 263,3 ms | 51,8 ms |
| `hibrida` (sem índice textual) | 19/20 | 64.987 ms | 2.166,2 ms | 2.039,8 ms |
| `hibrida` (índice GIN de expressão, 006) | 19/20 | 22.940 ms | 764,7 ms | 594,4 ms |
| `hibrida` (coluna `texto_tsv` + GIN, 007) | 19/20 | 7.618 ms | 253,9 ms | 82,6 ms |

O limiar sugerido por `evals.calibrar` sobre a similaridade vetorial da híbrida foi `0,5846` (18/20 perguntas com resposta aceitas e 6/10 sem resposta bloqueadas).

> **Aviso:** tanto a escolha da busca híbrida quanto o limiar sugerido foram medidos nas **mesmas 30 perguntas** que guiaram a decisão (risco de superajuste). Valide em perguntas novas antes de fixar o limiar em produção.

## Comparação de LLMs

A mesma interface (`app/llm/base.py`) suporta **Amazon Nova Lite** (`bedrock`, padrão `amazon.nova-lite-v1:0`) e **Claude Haiku 5.5** (`anthropic`, padrão `claude-haiku-5-5`). Em produção (`AMBIENTE=producao`), só o Amazon Nova Lite via créditos AWS é aceito, com teto diário (`TETO_DIARIO_LLM_USD`); o Claude Haiku serve apenas para a comparação local, que exige ok de custo.

| Provedor / Modelo | Preço de referência (entrada / saída por 1M tokens) | Acerto de página (meta 16/20) | Fonte certa (meta 16/20) | "Não encontrei" (meta 9/10) | Custo total (30 perguntas) | Tempo médio / pergunta |
|---|---|---|---|---|---|---|
| Amazon Nova Lite (`bedrock`) | US$ 0,06 / US$ 0,24 ([conferir na AWS](https://aws.amazon.com/bedrock/pricing/)) | não medido | não medido | não medido | não medido | não medido |
| Claude Haiku 5.5 (`anthropic`) | US$ 0,10 / US$ 0,50 até 100k tokens ([conferir na Anthropic](https://platform.claude.com/docs/en/about-claude/pricing)) | não medido | não medido | não medido | não medido | não medido |

**Por que ainda está "não medido"?** Executar a avaliação completa com modelos reais exige credenciais válidas (AWS ou `ANTHROPIC_API_KEY`) e aprovação prévia de custo de quem mantém o projeto. Os testes automatizados usam apenas `LLM_PROVEDOR=falso`.

Quando houver credenciais e aprovação de custo, rode exatamente:

```bash
# Amazon Nova Lite (AWS Bedrock)
LLM_PROVEDOR=bedrock AWS_REGION=us-east-1 \
  uv run --no-sync python -m evals.avaliar --etapa completa --modo grafo --confirmar-custo

# Claude Haiku 5.5 (API da Anthropic)
LLM_PROVEDOR=anthropic \
  uv run --no-sync python -m evals.avaliar --etapa completa --modo grafo --confirmar-custo
```

*(As respostas salvas em `evals/resultados/` trazem as métricas automáticas e a lista de respostas para revisão manual contra os trechos citados. Na Anthropic, prompts acima de 100k tokens têm faixa de preço maior — US$ 0,50 / US$ 2,50 por 1M — já considerada em `app/llm/anthropic.py`.)*

## Monitoramento e retenção

- **Resumo de uso, latência, erros, tokens e custo** (padrão: últimos 7 dias no fuso `America/Fortaleza`):

  ```bash
  uv run --no-sync python -m app.monitoramento.resumo --dias 7
  ```

- **Limpeza de perguntas antigas** (remove registros de `consultas` com mais de 30 dias, preservando diários, páginas e trechos):

  ```bash
  uv run --no-sync python -m app.agente.limpar --dias 30
  ```

- **Proteções ativas em `POST /perguntas`:** limite de perguntas por IP/hora (`LIMITE_PERGUNTAS_POR_IP_HORA`, salvando apenas hash HMAC com `SAL_IP`) e teto diário de gasto com o LLM (`TETO_DIARIO_LLM_USD`). Com o teto atingido, o modo assistido segue sem o modelo e os outros modos respondem 503.

## Alertas, MCP, tela e publicação

- **Alertas com n8n (parte 2):** [`docs/alertas.md`](docs/alertas.md) — agendamento diário, rotas `/interno/*` protegidas por `TOKEN_INTERNO`, estratégia *at-least-once* para falha entre SMTP e marcação de enviado.
- **Servidor MCP e tela web em TypeScript (parte 4):** [`docs/mcp-e-tela.md`](docs/mcp-e-tela.md) — ferramentas somente leitura (`buscar_diarios` e `perguntar`) e interface web sem login reutilizando a mesma API.
- **Publicação na AWS (parte 3):** [`hospedagem-lambda-neon.md`](hospedagem-lambda-neon.md) e [`docs/aws.md`](docs/aws.md) — arquitetura em AWS Lambda (imagem de contêiner) + Neon grátis (PostgreSQL/pgvector), checklist de créditos, AWS Budgets, função IAM mínima para Bedrock e desligamento.

## Link público e troca de hospedagem

A tela estática fica fixa no **GitHub Pages** (`https://micaeltoscano.github.io/diario-aberto`). O endereço da API usada pelo site em produção fica **em um único lugar**: a variável `VITE_API_URL` dentro de `web/.env.production`.

- **Trocar o backend (Lambda ou outro serviço com HTTPS):** suba a nova API com as mesmas variáveis de ambiente (incluindo `DATABASE_URL`, `SAL_IP`, `CONFIAR_PROXY`, `LIMITE_PERGUNTAS_POR_IP_HORA`, `TETO_DIARIO_LLM_USD` e `CORS_ORIGENS`). Se usar Lambda Function URL, deixe o CORS **desligado** na AWS para não duplicar cabeçalhos com o FastAPI.
- **Trocar o banco (Neon ou outro PostgreSQL com `pgvector`):** atualize `DATABASE_URL` (conexão com pool para a API) e `DATABASE_URL_DIRETA` (conexão direta sem pool para migrações e coleta). Rode `app.migrar` e `app.coleta.diaria` (que já inclui indexação, janela e pedidos) apontando para o novo banco antes de virar a API.
- **Trocar o endereço da API:** mude apenas `VITE_API_URL` em `web/.env.production` e republique a tela no GitHub Pages.

### Ordem segura para fazer a troca

1. Subir o backend novo (e preparar o banco novo com migrações, coleta e indexação, se ele também mudar).
2. Testar `GET /saude` e uma pergunta real em `POST /perguntas` no endereço novo.
3. Atualizar `CORS_ORIGENS` no backend **se** o domínio do site mudar (padrão: `https://micaeltoscano.github.io,http://localhost:5173,http://127.0.0.1:5173`).
4. Atualizar `VITE_API_URL` em `web/.env.production`.
5. Publicar o site estático no GitHub Pages.

> **Segurança:** tudo o que vai para o frontend (`web/`, incluindo `VITE_API_URL`) é público no código servido ao navegador — nunca coloque chaves ou tokens lá. Além disso, **CORS não protege a API** (ele só instrui o navegador; scripts e `curl` ignoram CORS): quem protege contra abuso e gasto são o limite por IP (`LIMITE_PERGUNTAS_POR_IP_HORA`) e o teto diário (`TETO_DIARIO_LLM_USD`) no backend.

## Limites conhecidos e escolhas

- **Recorte e cobertura:** começou com Maceió (`2704302`) e hoje coleta municípios de todo o Brasil pelas fontes `querido_diario`, `sigpub` (`famup`/PB e mais 20 portais cadastrados), `dom_sc` e `joao_pessoa`, filtrando apenas páginas do tema de concursos e processos seletivos em uma janela de 90 dias (`JANELA_DIAS`).
- **Sem OCR:** PDFs escaneados sem texto selecionável ficam registrados como `sem_texto` no banco e no relatório da coleta, sem serem ignorados em silêncio.
- **Busca híbrida com vetorial exata:** padrão `BUSCA_MODO=hibrida` (RRF entre `pgvector` exato sem HNSW e busca textual na coluna gerada `texto_tsv` com índice GIN). O modo `vetorial` continua disponível por configuração.
- **Prevenção de alucinação e injeção de prompt:** o texto do diário é tratado como dado, nunca instrução; o LLM nunca devolve links; o código confere se cada ID retornado estava nos trechos enviados e monta data, página e link direto do banco.
- **Privacidade:** CPFs são ocultados nas respostas e nos resumos de alerta; o IP nunca é salvo em texto puro (somente hash HMAC); não há busca voltada a pessoas; perguntas ficam retidas por 30 dias.
- **API do Querido Diário:** usa `https://api.queridodiario.org.br` (o host `.ok.org.br` falha na validação TLS).
- **Preços estimados no código:** tanto `app/llm/bedrock.py` quanto `app/llm/anthropic.py` trazem valores de referência consultados em 2026-12-30; confirme sempre nas páginas oficiais antes de depender da estimativa em produção.

## Próximos passos

- Refazer a revisão manual das afirmações sem apoio no trecho, agora no modo assistido.
- Rodar a comparação real entre Amazon Nova Lite e Claude Haiku 5.5 após aprovação de custo e atualizar a tabela acima.
- Validar a busca híbrida e o limiar de similaridade em um conjunto novo de perguntas (fora das 30 usadas na calibração).
- Adicionar OCR para diários marcados como `sem_texto`.
- Ampliar a cobertura para mais municípios e **outros estados** brasileiros.
- Incluir confirmação de cadastro e link de cancelamento antes de abrir alertas por e-mail para terceiros.
- Medir as respostas com um conjunto novo de perguntas, fora das 30 usadas para melhorar.
