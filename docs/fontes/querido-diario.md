# R1 — Querido Diário a fundo

**Data da pesquisa:** 30/12/2026. **Escopo:** API pública, cobertura real, `txt_url` × PDF, raspadores Scrapy, bases em lote e estabilidade.
**Legenda:** `[MEDIDO]` = testado em 30/12/2026; `[CITAÇÃO]` = documentação/código/site com link. **Sem dados pessoais registrados.**

## Resumo executivo

- **Cobertura nominal:** 5.570 municípios em `/cities`, mas só **510 (9,2%)** estão no nível 3 (com API) `[MEDIDO]`.
- **Cobertura viva:** na amostra de 1 cidade nível 3 por UF (26 UFs; AC tem 0), só **8 de 19** que responderam tiveram diário em dez/2026 (**7 deram timeout >20 s**) `[MEDIDO]`.
- **Página do PDF:** `txt_url` **não preserva página** (sem `\f`, extraído via Apache Tika `--text`). Para citar página é obrigatório extrair do PDF em `url` `[MEDIDO]` `[CITAÇÃO]`.
- **Estabilidade:** API sem chave e rápida quando responde (~0,2 s), porém **instável hoje** (~27% de timeout na amostra de 26 UFs, mais um HTTP 500 e timeouts em `/openapi.json`, `/cities?levels=0` e `/aggregates/BA`) `[MEDIDO]`.
- **Escala nacional grátis:** a API sozinha **não cobre o Brasil**. O maior ganho de código aberto são as **22 classes-base** de raspadores (principalmente `sigpub`, `doem`, `dosp`) `[MEDIDO]`.

## 1. Endpoints, hosts e formato

- **API ativa:** `https://api.queridodiario.org.br` (HTTP 200). `queridodiario.ok.org.br/api/...` redireciona (302) para `.org.br` `[MEDIDO]`.
- **Arquivos (S3/CloudFront):** `https://data.queridodiario.ok.org.br/...` funciona (HTTP 200 para PDF/TXT/ZIP direto; raiz retorna 403). `https://data.queridodiario.org.br/` falha no TLS `[MEDIDO]`.
- **Formato:** JSON em `/cities`, `/cities/{ibge}`, `/gazettes`, `/gazettes/by_theme/{tema}`, `/aggregates/{UF}`; arquivos brutos em PDF e `.txt` `[MEDIDO]` `[CITAÇÃO: api.py]`.

## 2. (a) Cobertura real hoje

**Comando `[MEDIDO]`:** `curl -sS https://api.queridodiario.org.br/cities` (711 KB, HTTP 200 em 0,44 s) e `/cities?levels={0..3}`.

| Nível (`level`) | Qtd. | `%` dos 5.570 | Com `publication_urls` | Com `availability_date` | Significado observado `[MEDIDO]` |
|---|---:|---:|---:|---:|---|
| `0` | 4.615 | 82,9% | 0 | 0 | Sem URL de publicação mapeada no CSV da API |
| `1` | 445 | 8,0% | 443 | 0 | URL mapeada, mas ainda sem raspador na API |
| `2` | 0 | 0,0% | 0 | 0 | Reservado no enum `CityLevel` (`api.py`), sem uso hoje |
| `3` | 510 | 9,2% | 510 | 510 | Integrado à API (não garante coleta ativa!) |

- `/cities?levels=1` → 445; `levels=2` → 0; `levels=3` → 510; `levels=0` → **timeout (>15 s)** `[MEDIDO]`.
- **Total de diários em dezembro/2026 no Brasil `[MEDIDO]`:** `GET /gazettes?published_since=2026-12-01&published_until=2026-12-31&size=1` → **`total_gazettes = 6.526`** (HTTP 200 em 0,27 s).

**Amostra por estado (1 cidade nível 3 por UF; preferindo capital) `[MEDIDO]`**
Comando: `GET /gazettes?territory_ids={ibge}&sort_by=descending_date&size=1` (pausa de 1,1 s entre chamadas, timeout 20 s):

| UF | L3 | Spiders* | Amostra (IBGE) | Total | Último diário | `scraped_at` | Tempo / status |
|---|---:|---:|---|---:|---|---|---|
| AC | 0 | 0 | — | — | — | — | Sem cidade L3 |
| AL | 94 | 4 | Maceió (2704302) | 3.897 | 2026-12-30 | 2026-12-30 | 0,18 s (vivo) |
| AM | 1 | 1 | Manaus (1302603) | 7.517 | 2025-12-03 | 2025-12-05 | 13,21 s (parado) |
| AP | 3 | 3 | Macapá (1600303) | 1.019 | 2025-01-09 | 2025-01-11 | 0,38 s (parado) |
| BA | 66 | 74 | Salvador (2927408) | — | — | — | timeout >20 s |
| CE | 13 | 13 | Aurora (2301703) | 1.060 | 2026-01-28 | 2026-01-28 | 11,07 s (parado) |
| DF | 1 | 1 | Brasília (5300108) | 1.455 | 2025-03-28 | 2025-03-29 | 0,18 s (parado) |
| ES | 3 | 3 | Vitória (3205309) | 3.779 | 2026-10-21 | 2026-10-22 | 18,43 s (parado) |
| GO | 2 | 2 | Goiânia (5208707) | 9.107 | 2026-12-29 | 2026-12-30 | 0,19 s (vivo) |
| MA | 28 | 29 | São Luís (2111300) | 9.716 | 2026-05-11 | 2026-05-12 | 11,03 s (parado) |
| MG | 20 | 21 | Belo Horizonte (3106200) | 4.052 | 2026-03-25 | 2026-03-25 | 0,18 s (parado) |
| MS | 10 | 10 | Campo Grande (5002704) | 10.000† | 2026-12-30 | 2026-12-30 | 0,24 s (vivo) |
| MT | 3 | 3 | Cuiabá (5103403) | 10.000† | 2026-06-02 | 2026-06-02 | 9,16 s (parado) |
| PA | 3 | 3 | Belém (1501402) | — | — | — | timeout >20 s |
| PB | 10 | 10 | João Pessoa (2507507) | — | — | — | timeout >20 s (2×)‡ |
| PE | 5 | 6 | Recife (2611606) | 1.859 | 2026-10-20 | 2026-10-22 | 0,18 s (parado) |
| PI | 1 | 1 | Teresina (2211001) | 3.363 | 2025-12-05 | 2025-12-06 | 0,40 s (parado) |
| PR | 23 | 27 | Curitiba (4106902) | 9.292 | 2026-12-30 | 2026-12-30 | 6,83 s (vivo) |
| RJ | 26 | 33 | Rio de Janeiro (3304557) | 6.412 | 2026-12-17 | 2026-12-19 | 0,35 s (vivo) |
| RN | 6 | 8 | Natal (2408102) | 5.574 | 2026-04-23 | 2026-04-24 | 6,14 s (parado) |
| RO | 1 | 1 | Jaru (1100114) | — | — | — | timeout >20 s |
| RR | 1 | 1 | Boa Vista (1400100) | 3.964 | 2026-12-09 | 2026-12-09 | 0,19 s (vivo) |
| RS | 21 | 21 | Porto Alegre (4314902) | — | — | — | timeout >20 s |
| SC | 2 | 3 | Florianópolis (4205407) | 4.312 | 2026-12-18 | 2026-12-19 | 12,51 s (vivo) |
| SE | 29 | 29 | Aracaju (2800308) | — | — | — | timeout >20 s |
| SP | 112 | 116 | Adolfo (3500204) | 1.782 | 2026-12-23 | 2026-12-23 | 16,09 s (vivo) |
| TO | 26 | 26 | Palmas (1721000) | — | — | — | timeout >20 s |
| **Total** | **510** | **449** | **26 amostradas** | — | **8 vivos** | **0–2 d atraso** | **7/26 timeout** |

*Arquivos `.py` em `spiders/<uf>/`, excluindo `__init__.py` e `base/` (22 arquivos). †Provável teto `track_total_hits=10000` do OpenSearch. ‡João Pessoa falhou também em nova tentativa com timeout de 25 s.
- **Resumo da amostra:** 8 vivos (dez/2026), 7 parados durante 2026 (jan–out), 4 abandonados em 2025, 7 timeouts `[MEDIDO]`.
- **Atraso típico quando vivo:** `scraped_at − date` entre **0 e 2 dias** (Maceió/MS/PR/RR/SP = 0 d; GO = 1 d; RJ/SC/PE = 2 d) `[MEDIDO]`.

## 3. (b) Busca nacional sem `territory_ids`

- **Funciona?** **Sim.** Sem nenhum filtro (`/gazettes?size=1`), retorna `total_gazettes: 0` porque `GazetteQueryBuilder` executa `match_none_query()` `[MEDIDO]` `[CITAÇÃO: gazette_access.py]`.
- **Consulta `[MEDIDO]`:** `GET /gazettes?published_since=2026-12-23&published_until=2026-12-30&querystring=%22concurso+p%C3%BAblico%22&size=100&excerpt_size=50`
  - **Resultado:** HTTP 200 em 0,88 s → **88 diários**, **60 municípios únicos**, **12 UFs**: SP (32), RJ (13), PR (10), BA (7), RS (7), AL (5), SE (4), MG (3), MS (3), PE (2), PA (1), RN (1).
  - Uma chamada anterior com `excerpt_size=10` devolveu **HTTP 500** `[MEDIDO]`.

## 4. (c) `txt_url` × PDF: dá para ter página?

- **Não pelo `txt_url`:** o pipeline usa `ApacheTikaExtractor` com `--encoding=UTF-8 --text`, sem separador de página `[CITAÇÃO: apache_tika_text_extractor.py]`.
- **Amostras medidas `[MEDIDO]`:**
  - Maceió (`2704302`, 2026-12-30): TXT de 319 KB → **0 `\f`** e **0** ocorrências de `Página N`. PDF (`771.756` bytes, `WeasyPrint 70.0; pyHanko 0.38.2`) → **56/56 páginas com texto selecionável** (`pypdf`: 2.008–7.608 chars/pág., média 5.321; pág. 1 via `pdftotext` = 3.203 bytes).
  - Curitiba (`4106902`, 2026-12-01): TXT de 421 KB → **0 `\f`**, 164 matches de `Página N` (apenas porque o rodapé da prefeitura imprime o número).
  - Viçosa (`2709400`, 2026-12-23): TXT de 111 KB → **0 `\f`**, 1 match. **Cuidado:** `url` aponta para o PDF **agregado** estadual da AMA (`2700000/...pdf`, 1,63 MB), enquanto `txt_url` aponta para o recorte da cidade (`2709400/...txt`).

## 5. (d) Raspadores abertos (`okfn-brasil/querido-diario`, Scrapy)

- **Licença:** código sob **MIT** (`LICENSE.md` em `querido-diario`, `-api`, `-data-processing`, `-toolbox`); dados/conteúdo sob **CC-BY 4.0** `[CITAÇÃO: GitHub/site OKBR, 30/12/2026]`.
- **Último push:** `querido-diario` (2026-10-12, 1.442⭐), `-api` (2026-10-31), `-data-processing` (2026-11-25) `[MEDIDO: GitHub API]`.
- **Como rodar localmente** `[CITAÇÃO: README.md, pyproject.toml]` (Python ≥ 3.13, Scrapy 2.14.2):
  ```bash
  cd querido_diario_raspadores
  uv run scrapy crawl <spider> -a start=AAAA-MM-DD -a end=AAAA-MM-DD -o saida.csv
  ```
- **Sistemas compartilhados e associações:** há **22 classes-base** em `gazette/spiders/base/` (`sigpub`, `doem`, `dosp`, `instar`, `dioenet`, `adiarios_v1/v2`, `atende_v2`, `municipioonline`, `diariooficialbr`, `adminlte`, `aplus`, `aratext`, `barcodigital`, `diof`, `dionet`, `imprensa_oficial`, `modernizacao`, `portalgov`, `ptio`, `siganet`, `administracaopublica`). Só há **1 spider de associação estadual** no repo: `al_associacao_municipios.py` (`BaseSigpubSpider`, cobrindo ~90 municípios de AL — por isso AL tem 94 L3 e só 4 spiders) `[MEDIDO]`.
- **Maiores domínios compartilhados em `/cities` (L1+L3) `[MEDIDO]`:** `diariomunicipal.com.br` (152), `imprensaoficialmunicipal.com.br` (115, somando com `www`), `diariomunicipal.sc.gov.br` (67), `doem.org.br` (54), `municipioonline.com.br` (26).
- **Custo para rodar nós mesmos:**
  - **Local / máquina própria:** R$ 0 (ou VM barata), sem proxy pago.
  - **Scrapy Cloud (Zyte):** grátis = 1 unidade reduzida (1 h/job, 7 d retenção); pago = **US$ 9/mês** por unidade cheia `[CITAÇÃO: zyte.com, 30/12/2026]`.
  - **Proxy (`ZyteSmartProxyMiddleware`):** US$ 0,13–1,27 / 1.000 req HTTP ou US$ 1,01–16,08 / 1.000 browser (PAYG) `[CITAÇÃO: fastcrw.com/zyte, 30/12/2026]`. **Detalhe crucial:** o comentário em `BaseGazetteSpider` diz que o Zyte é usado principalmente porque o Scrapy Cloud fica fora do Brasil e sites bloqueiam IP estrangeiro (ex.: `pb_joao_pessoa.py` e `ba_salvador.py` ativam `zyte_smartproxy_enabled = True`). Rodando de IP brasileiro, parte desse custo cai `[CITAÇÃO: GitHub]`.

## 6. (e) Dump / base aberta em lote

- **Não existe dump único** (SQL/CSV completo do Brasil) `[CITAÇÃO: docs/busca]`.
- **Existem ZIPs anuais por UF** via `GET /aggregates/{UF}` em `data.queridodiario.ok.org.br/aggregates/{UF}/{UF}_{ANO}.zip` `[MEDIDO]`:
  - AL: 13 arquivos; `AL_2025.zip` (1,84 MB, HTTP 200, atualizado `2025-12-09`). `AL_2026.zip` → **403** (não existe).
  - PB: 34 arquivos; `PB_2025.zip` (3,27 MB, `2025-07-29`). RJ: 23 (`118,02 MB`, `2025-07-22`). SP: 31 (`203,25 MB`, `2025-08-12`). BA: **timeout >25 s**.
  - **Bug na API:** `file_path` omite `/` (`data.queridodiario.ok.org.braggregates/...`), em `database/postgresql.py:239-240` `[MEDIDO]` `[CITAÇÃO]`.
- **Base dos Dados:** tem DOU (2019–2024) e DOEs de SP/RS (2000–2020), **não** hospeda o Querido Diário municipal `[CITAÇÃO: basedosdados.org, 30/12/2026]`.

## 7. (f) Limites, termos, `robots.txt` e estabilidade

- **Termos / limites:** sem API key, sem pagamento; doc pede bom senso e cita **60 req/min** como referência `[CITAÇÃO: docs.queridodiario.ok.org.br, 30/12/2026]`.
- **`robots.txt`** (`api.queridodiario.org.br` e `queridodiario.org.br`, Cloudflare): `User-agent: *` → `Allow: /` e `Content-Signal: search=yes,ai-train=no,use=reference`; bloqueia crawlers de treino (GPTBot, ClaudeBot, CCBot, etc.). `ai-input` (RAG) não é explicitamente restrito nem liberado `[MEDIDO]`.
- **Atenção:** `querido_diario_raspadores/gazette/settings.py` define **`ROBOTSTXT_OBEY = False`** `[CITAÇÃO]`.
- **Estabilidade medida (30/12/2026):** não vimos `"no available server"` nesta rodada, mas houve **alta instabilidade**: `/openapi.json` timeout (>20 s), `/cities?levels=0` timeout (>15 s), `/aggregates/BA` timeout (>25 s), 1× HTTP 500 em `/gazettes?size=100&excerpt_size=10`, **7/26 (26,9%) timeouts >20 s** na amostra por UF (e mais 7 respostas entre 6 e 18 s).

## 8. Esforço estimado e riscos

- **Esforço de integração:** (1) API para descoberta + download de PDF + extração por página: **6–10 h** (já inclui retry/backoff e dedup por hash); (2) rodar raspadores existentes localmente para municípios parados/fora da API (ex.: `pb_joao_pessoa`, `al_maceio`): **4–8 h**; (3) estender spiders `sigpub`/`doem`/`dosp` para associações ainda sem cobertura: **8–20 h por sistema** (alavanca de centenas de cidades).
- **Riscos:** instabilidade da API pública; quebra silenciosa de raspadores por mudança de HTML/Cloudflare Turnstile (`blocking.py`); `ROBOTSTXT_OBEY = False` (revisar `robots.txt` de cada prefeitura antes de raspar); PDFs escaneados sem texto (exigiriam OCR); diários agregados (AMA/AL) exigindo segmentação e citação do PDF estadual; dados pessoais (CPFs/RGs/nomes — mascarar nas respostas, conforme LGPD e `descricao-do-projeto.md`).

## 9. Recomendação ordenada

1. **Curto prazo (Portfólio / Parte 1):** manter **Maceió** (vivo, `2026-12-30`, PDF digital 56/56 págs., 0 d atraso) ou usar **busca nacional** na API (`querystring="concurso público"`) só para descoberta com retry/backoff e timeout ≥ 30 s, **sempre baixando o PDF oficial** para extrair texto por página. Corrigir o host para `api.queridodiario.org.br`.
2. **Médio prazo (concursos Brasil inteiro sem pagar proxy):** reutilizar as **classes-base MIT** de `okfn-brasil/querido-diario` rodando de **IP brasileiro** (começando por `BaseSigpubSpider` para outras associações estaduais em `diariomunicipal.com.br`, `diariomunicipal.sc.gov.br`, `doem.org.br` e `dosp`), ativando `ROBOTSTXT_OBEY = True` onde couber e respeitando pausas.
3. **NÃO depender** dos ZIPs `/aggregates/{UF}` (pararam em 2025 e têm bug de URL) nem da API do Querido Diário como fonte única para 5.570 municípios (cobre ~9% nominal e parte está abandonada ou lenta).
4. **Se o foco for João Pessoa:** conferir o raspador `pb_joao_pessoa` direto de IP brasileiro antes de pagar proxy, já que a API deu 2× timeout para `2507507`.

## 10. Referências (consultadas em 30/12/2026)

- API e docs: `https://api.queridodiario.org.br/` | `https://docs.queridodiario.ok.org.br/en/latest/using/public-api.html` | `https://api.queridodiario.org.br/robots.txt`
- Código-fonte (MIT): `https://github.com/okfn-brasil/querido-diario` (`README.md`, `LICENSE.md`, `pyproject.toml`, `gazette/settings.py`, `gazette/spiders/base/__init__.py`, `gazette/utils/blocking.py`, `gazette/spiders/al/al_associacao_municipios.py`, `gazette/spiders/pb/pb_joao_pessoa.py`, `gazette/spiders/ba/ba_salvador.py`)
- API repo (MIT): `https://github.com/okfn-brasil/querido-diario-api` (`api/api.py`, `gazettes/gazette_access.py`, `database/postgresql.py:239-240`)
- Extração de texto (MIT): `https://github.com/okfn-brasil/querido-diario-toolbox` (`querido_diario_toolbox/etl/apache_tika_text_extractor.py`) | `https://github.com/okfn-brasil/querido-diario-data-processing`
- Dados/licença CC-BY 4.0 e Base dos Dados: `https://queridodiario.org.br/` | `https://basedosdados.org/` (DOU 2019–2024; DOEs SP/RS 2000–2020)
- Preços Zyte (Scrapy Cloud / API): `https://www.zyte.com/scrapy-cloud/` | `https://fastcrw.com/` (consulta via busca web em 30/12/2026)
