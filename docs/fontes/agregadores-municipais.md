# Agregadores municipais e plataformas compartilhadas (fora do Querido Diário)

Pesquisa realizada em **30/12/2026** (somente leitura, sem login/cadastro, ~1 req/s). Convenção: **`[M]`** = medido diretamente nesta pesquisa; **`[C]`** = citação de fonte externa.

> **Achado principal:** apenas **2 plataformas** já alcançam **~2.564 municípios (~46% do Brasil)** sem depender do Querido Diário: a rede **SIGPub** (`diariomunicipal.com.br`, **2.273 prefeituras/municípios medidos `[M]`** em 22 portais/20 UFs) e o **DOM/SC** via dados abertos do **CIGA** (`dados.ciga.sc.gov.br`, **291/295 municípios `[C]`**).

## 1. Cobertura por UF (27 UFs — total IBGE: 5.569 municípios + DF/FN)

Contagens SIGPub **`[M]`** foram obtidas extraindo `<select id="busca_avancada_entidade">` de `https://www.diariomunicipal.com.br/{slug}/pesquisar` e filtrando nomes iniciados por `Prefeitura` ou `Município de` (exclui câmaras, consórcios e autarquias). Exemplo: `curl -sL .../amm-mg/pesquisar`.

| UF | Total | Principal agregador | Municípios cobertos | Link | Formato | Viabilidade |
|---|---:|---|---|---|---|---|
| AC | 22 | DOE-AC (não há DOM estadual) `[C]` | N/D (prefeituras publicam no DOE) | https://diario.ac.gov.br | PDF (portal estadual) | Média (exige validar PDF/robots) |
| AL | 102 | SIGPub / AMA | **95** `[M]` (108 entidades) | https://www.diariomunicipal.com.br/ama/ | JSON+PDF (texto) | **Alta** (Maceió tem slug `/maceio/` `[M]`) |
| AP | 16 | Diário Eletrônico AMEAP / DIOFE `[C]` | N/D | https://ameap.ap.gov.br | Portal próprio | Baixa–média (poucos municípios) |
| AM | 62 | SIGPub / AAM | **61** `[M]` (153 entidades) | https://www.diariomunicipal.com.br/aam/ | JSON+PDF (texto) | **Alta** (obs.: `diariomunicipalaam.org.br` deu 403/CF `[M]`) |
| BA | 417 | Fragmentado: DOEM, IMAP, Procede, SIGPub | **15** `[M]` (AMURC); **0** pref. (AMURB `[M]`); demais em DOEM/IMAP `[C]` | https://www.diariomunicipal.com.br/amurc/ · https://doem.org.br | PDF / HTML (`doem.org.br`: **Bot Detection** `[M]`) | Baixa no DOEM (bloqueado); Alta no AMURC |
| CE | 184 | SIGPub / APRECE | **109** `[M]` (110 entidades) | https://www.diariomunicipal.com.br/aprece/ | JSON+PDF (texto) | **Alta** |
| DF | 0 | Ente único: DODF (sem municípios) | — | https://dodf.df.gov.br | Portal distrital | Fora de escopo municipal |
| ES | 78 | IOES (DOM-AMUNES) `[M]` | **1** `[M]` no SIGPub; resto no IOES (`dados.ciga` parou em 08/2021 `[M]`) | https://ioes.dio.es.gov.br/dom | HTML/PDF | Média (validar edição atual no IOES) |
| GO | 246 | SIGPub / AGM + FGM | **171** `[M]` (AGM: 115, FGM: 60; 4 sobreposições) | https://www.diariomunicipal.com.br/agm/ · `/fgm/` | JSON+PDF (texto) | **Alta** |
| MA | 217 | FAMEM (Siganet) | **217** filiados `[C]`; **25** pref. no índice #4009 `[M]` | https://diariooficial.famem.org.br/ | PDF assinado (texto + índice!) | **Alta** (sem `robots.txt`, HTTP 404 `[M]`) |
| MT | 142 | SIGPub / AMM-MT | **141** `[M]` (167 entidades) | https://www.diariomunicipal.com.br/amm-mt/ | JSON+PDF (texto) | **Alta** (~99% do estado) |
| MS | 79 | SIGPub / ASSOMASUL | **57** `[M]` (59 no `diariooficialms.com.br` `[M]`) | https://www.diariomunicipal.com.br/ms/ · https://diariooficialms.com.br/assomasul | JSON+PDF (texto) | **Alta** (`robots.txt` livre em ambos `[M]`) |
| MG | 853 | SIGPub / AMM-MG | **477** `[M]` (754 entidades) | https://www.diariomunicipal.com.br/amm-mg/ | JSON+PDF (texto) | **Alta** (maior agregador do país) |
| PA | 144 | SIGPub / FAMEP | **109** `[M]` (206 entidades) | https://www.diariomunicipal.com.br/famep/ | JSON+PDF (texto) | **Alta** |
| PB | 223 | SIGPub / FAMUP | **122** `[M]` (124 entidades) | https://www.diariomunicipal.com.br/famup/ | JSON+PDF (texto) | **Alta** (obs.: JP não verificada aqui) |
| PR | 399 | SIGPub / AMP | **183** `[M]` (189 entidades) | https://www.diariomunicipal.com.br/amp/ | JSON+PDF (texto) | **Alta** |
| PE | 184 | SIGPub / AMUPE | **175** `[M]` (193 entidades) | https://www.diariomunicipal.com.br/amupe/ | JSON+PDF (texto) | **Alta** (~95% do estado) |
| PI | 224 | APPM (`diarioficialdosmunicipios.org`) + SIGPub + DOEMPI | **32** `[M]` no SIGPub; resto em APPM/DOEMPI `[C]` | https://www.diarioficialdosmunicipios.org/ · https://www.diariomunicipal.com.br/appm/ | HTML/PDF | Média (`robots.txt` libera `Allow: /` `[M]`) |
| RJ | 92 | SIGPub / AEMERJ | **10** `[M]` (14 entidades) | https://www.diariomunicipal.com.br/aemerj/ | JSON+PDF (texto) | Alta p/ os 10; resto descentralizado |
| RN | 167 | SIGPub / FEMURN | **158** `[M]` (243 entidades) | https://www.diariomunicipal.com.br/femurn/ | JSON+PDF (texto) | **Alta** (PDF gigante: 2.824 págs/dia `[M]`) |
| RS | 497 | SIGPub / FAMURS | **273** `[M]` (307 entidades) | https://www.diariomunicipal.com.br/famurs/ | JSON+PDF (texto) | **Alta** |
| RO | 52 | SIGPub / AROM | **52** `[M]` (55 entidades) | https://www.diariomunicipal.com.br/arom/ | JSON+PDF (texto) | **Alta** (100% do estado!) |
| RR | 15 | SIGPub / AMR | **15** `[M]` (32 entidades) | https://www.diariomunicipal.com.br/amr/ | JSON+PDF (texto) | **Alta** (100% do estado!) |
| SC | 295 | DOM/SC (CIGA Dados) | **291** `[C]` (`consorciociga.gov.br`, 30/12/2026); 85 ativos numa janela de 4h `[M]` | https://dados.ciga.sc.gov.br/dataset/?groups=diario-oficial-dos-municipios-ciga-diario | ZIP→JSON com `#page=N` | **Alta via dados abertos** (`diariomunicipal.sc.gov.br` bloqueia `*`) |
| SP | 645 | DOE-SP (caderno Municípios) + plataformas | **7** `[M]` no SIGPub; resto em DOE-SP/Instar/próprios `[C]` | https://www.doe.sp.gov.br/ · https://www.diariomunicipal.com.br/apm/ | Web SPA (Next.js) / API Prodesp `[C]` | Baixa–média (fragmentado; exige investigar API Prodesp) |
| SE | 75 | SIGPub / Sergipe | **10** `[M]` (12 entidades) | https://www.diariomunicipal.com.br/sergipe/ | JSON+PDF (texto) | Alta p/ os 10; resto descentralizado |
| TO | 139 | Diários próprios / DOE-TO `[C]` | N/D (não está no SIGPub `[M]`) | https://diariooficial.to.gov.br/ | Portais individuais | Baixa (sem agregador único) |

**Total SIGPub `[M]`:** 2.277 entradas `Prefeitura`/`Município de` brutas; descontando 4 sobreposições AGM×FGM em GO = **2.273 municípios (~40,8% de 5.570)**. Observação: slugs `/ac/`, `/amac/`, `/ap/`, `/ameap/`, `/to/`, `/atm/`, `/df/`, `/sc/`, `/fecam/` e `/ma/` retornam HTTP 302 para `/` `[M]`.

## 2. Plataformas compartilhadas de software (fornecedores)

| Plataforma | Perfil e alcance | Situação e acesso técnico |
|---|---|---|
| **SIGPub (Vox Tecnologia)** | 22 portais estaduais (20 UFs) + portais avulsos (ex.: Maceió, Monte Alto, Macatuba) `[M]` | **Melhor custo-benefício.** Mesmo parser serve ~2.273 municípios `[M]`. |
| **Atende.Net (IPM Sistemas)** | ERP usado por ">1.000 clientes governamentais" (prefeituras, câmaras, autarquias) `[C]` (`ipm.com.br`, 30/12/2026); forte em SC, PR, RS. Em SC, integra ao DOM/CIGA `[C]`. | Sem portal único; cada prefeitura usa subdomínio próprio (coleta exige lista de URLs). |
| **DOEM / INDAP** | Diário oficial eletrônico usado por dezenas/centenas de prefeituras (forte na BA/PI) `[C]` (`indap.org.br`, `doempi.org`, 30/12/2026). | **`doem.org.br` exibiu `<title>Bot Detection</title>` `[M]`** (apesar de `robots.txt` liberar tudo). Não contornar. |
| **IMAP (`*.ba.io.org.br`)** | Atende centenas de entes públicos na BA `[C]` (`imap.org.br`, 30/12/2026). | Domínios individuais por prefeitura (`municipio.ba.io.org.br`). |
| **Procede Bahia** | Portal e diário oficial para dezenas de municípios baianos `[C]` (`procedebahia.com.br`, 30/12/2026). | Domínios individuais por prefeitura. |
| **Instar Tecnologia / Portal Fácil** | Portais e diários de dezenas de prefeituras (SP, MG, RJ, ES) `[C]` (`instartecnologia.com.br`, `portalfacil.com.br`, 30/12/2026). | Sem contagem oficial pública; cada prefeitura tem subdomínio próprio. |
| **DIONET** | API interna `/apifront/portal/edicoes/...` em cidades médias (ex.: SJC-SP, Corumbá-MS) `[C]` (`github.com/okfn-brasil/querido-diario`, 30/12/2026). | Boa padronização técnica, porém exige lista de prefeituras. |
| **GOVBR** | Software de gestão pública; `govbr.com.br` não respondeu (HTTP 000) `[M]`. | Inconclusivo para coleta direta. |

## 3. Inspeção técnica dos 5 maiores agregadores (edições de 29–30/12/2026) `[M]`

Todos os PDFs abaixo foram inspecionados com `pdfinfo` e `pdftotext` (amostras apagadas após o teste).

| # | Agregador (UF) | Municípios | Amostra aberta (HTTP 200) | Texto selecionável? | Página / separação por município | API / JSON oculto? | `robots.txt` e termos |
|---|---|---:|---|---|---|---|---|
| 1 | **SIGPub / AMM-MG** | 477 `[M]` | 30/12/2026 · **718 págs · 5,46 MB** · `pyHanko 0.38.2` | **Sim** (3,08M chars; p.1=3.647, p.50=6.858, p.718=2.060) | PDF único com vários municípios. Cabeçalho `ESTADO DE MINAS GERAIS / PREFEITURA MUNICIPAL DE ...` + **1.032** `Código Identificador:` (`pdftotext`) | **Sim!** `POST /{slug}/materia/calendario` (c/ cookie + CSRF `calendar[_token]`) devolve JSON com `numero_edicao`, `data_circulacao`, `url_arquivos`, `link_diario` → `.pdf` e `.pdf.xml` | `Disallow:` (libera tudo). Sem página de termos/LGPD no menu público `[M]`. |
| 2 | **DOM/SC (CIGA Dados)** | 291 `[C]` | ZIP `2026_12_30_1200_1559.zip` · **1,45 MB** → JSON 11,6 MB | **Sim** (HTML completo já extraído em `texto` + PDF oficial) | **Excelente!** 3 ZIPs/dia. `autopublicacoes` (444 atos, 85 municípios nessa janela) tem `municipio`, `entidade`, `url` (PDF do ato). `edicao_ordinaria` (300 atos) traz `url` com **`#page=186`**! | Dataset CKAN 2.9.2 (`dados.ciga.sc.gov.br/dataset/domsc-publicacoes-MM-AAAA`). **Não usar `/api/`** (bloqueado em `robots.txt`). | `diariomunicipal.sc.gov.br`: **`Disallow: /`** p/ `*` (`Crawl-delay: 10`). `dados.ciga.sc.gov.br`: libera `/dataset/`, **bloqueia `/api/`**, `Crawl-Delay: 10`. Licença: "Nenhuma Licença Fornecida" `[M]`. |
| 3 | **SIGPub / FAMURS (RS)** | 273 `[M]` | 30/12/2026 · **320 págs · 2,43 MB** · `pyHanko 0.38.2` | **Sim** (1,43M chars; p.1=4.943, p.2=5.124) | Mesmo padrão SIGPub: **740** `Código Identificador:` e ~125 blocos de cabeçalho estadual/municipal | Mesmo `POST /famurs/materia/calendario` (CSRF) + `/famurs/pesquisar` com filtro por entidade e paginação | Mesmo `robots.txt` de `diariomunicipal.com.br` (`Disallow:`). |
| 4 | **SIGPub / AMP (PR)** | 183 `[M]` | 30/12/2026 · **684 págs · 5,37 MB** · `pyHanko 0.38.2` | **Sim** (2,76M chars; p.1=4.562, p.2=5.839) | Mesmo padrão SIGPub: **502** `Código Identificador:` e ~105 blocos de cabeçalho | Mesmo endpoint JSON `/amp/materia/calendario` | Mesmo `robots.txt` (`Disallow:`). |
| 5 | **SIGPub / AMUPE (PE)** | 175 `[M]` | 30/12/2026 · **621 págs · 4,67 MB** · `pyHanko 0.38.2` | **Sim** (3,23M chars; p.1=3.809, p.2=4.802) | Mesmo padrão SIGPub: **800** `Código Identificador:` e ~119 blocos de cabeçalho | Mesmo endpoint JSON `/amupe/materia/calendario` | Mesmo `robots.txt` (`Disallow:`). |

*Amostra extra — 6º SIGPub e FAMEM-MA `[M]`:*
- **FEMURN (RN, 158 pref.)**: edição 30/12/2026 tem **2.824 págs · 20,4 MB** (9,85M chars, 896 `Código Identificador:`, texto selecionável).
- **FAMEM (MA, `diariooficial.famem.org.br`)**: edição #4009 (30/12/2026) em `painel.siganet.net.br` tem **40 págs · 500 KB**, texto selecionável, **índice estruturado na pág. 1** listando 25 prefeituras e página exata de cada ato (incluindo edital de concurso!). `robots.txt` retorna HTTP 404.

## 4. Frequência, atraso, esforço e riscos

- **Frequência e atraso `[M]`:** SIGPub, DOM/SC e FAMEM publicam em dias úteis com **atraso de horas (mesmo dia)** — edições de 30/12/2026 foram fechadas em 29/12 à tarde (SIGPub) ou 30/12 às 05h30 (FAMEM) e 16h12 (CIGA, em 3 janelas/dia).
- **Esforço estimado de integração (coletor Python para texto por página + filtro por município):**
  - **Conector SIGPub único (20 UFs, ~2.273 municípios):** **12–20 h** (sessão CSRF + download diário do PDF + `pdftotext`/PyMuPDF por página + parser de cabeçalho/`Código Identificador:`).
  - **DOM/SC via `dados.ciga.sc.gov.br` (291 municípios):** **6–10 h** (raspar links ZIP da página HTML respeitando `Crawl-Delay: 10`, ler JSON com `#page=N` direto).
  - **FAMEM-MA (até 217 filiados):** **4–8 h** (extrair links PDF da home + parsear índice da pág. 1).
  - **Restante (~2.700 municípios em portais próprios/BA/SP/ES/PI/TO/AC/AP):** **alto esforço** (dezenas de coletores ou lista curada de subdomínios de fornecedores).
- **Riscos:**
  - **Armazenamento (crítico no Neon grátis de 1 GB):** um único dia de AMM-MG (3,08M chars) + FEMURN (9,85M chars) gera vários MB só de texto; com embeddings `vector(768)` de todos os atos, 1 GB enche em dias. **Mitigação:** filtrar na coleta por tema (ex.: concursos/processos seletivos) antes de gerar embeddings, e rodar a coleta fora do Lambda.
  - **Separação de município no SIGPub:** um PDF mistura prefeituras, câmaras e consórcios, e um ato pode cruzar páginas. Um parser impreciso pode atribuir a página/município errado — exige validação e testes com amostras reais.
  - **Bloqueios e `robots.txt`:** `doem.org.br` tem *Bot Detection*; `diariomunicipalaam.org.br` (externo) deu 403 Cloudflare; `diariomunicipal.sc.gov.br` bloqueia `User-agent: *`; `dados.ciga.sc.gov.br` bloqueia `/api/` e pede `Crawl-Delay: 10`.
  - **Legalidade e LGPD:** atos oficiais são públicos, mas sem licença aberta explícita (SIGPub e CIGA). Respeitar `robots.txt`, pausa de 1–10 s, identificar `User-Agent`, e ocultar CPFs/dados pessoais nas respostas e logs (conforme `descricao-do-projeto.md`).
  - **OCR:** nenhum dos PDFs amostrados (SIGPub Top 5 + RN + FAMEM) veio escaneado — todos tinham texto selecionável nativo. Anexos isolados enviados por prefeituras ainda podem conter imagem (marcar como `sem_texto`, sem OCR na parte 1).

## 5. Recomendação ordenada

1. **SIGPub (`diariomunicipal.com.br`) — Prioridade 1.** Um único coletor cobre **2.273 municípios (40,8% do Brasil)**, incluindo **PB (122)**, **AL (95, + `/maceio/`)**, **PE (175)**, **RN (158)**, **MT (141)**, **RO (52)**, **RR (15)**, **MG (477)**, **RS (273)** e **PR (183)**, com PDF digital, texto selecionável, endpoint JSON de calendário e `robots.txt` aberto.
2. **DOM/SC via `dados.ciga.sc.gov.br` — Prioridade 2.** Entrega JSON estruturado já com `#page=N` para `edicao_ordinaria` (291 municípios), bastando ler a listagem HTML com `Crawl-Delay: 10` (sem tocar em `/api/` nem em `diariomunicipal.sc.gov.br`).
3. **FAMEM-MA (`diariooficial.famem.org.br`) — Prioridade 3.** PDF leve (500 KB/dia), texto selecionável e índice com página exata na capa.
4. **APPM-PI (`diarioficialdosmunicipios.org`) e IOES-ES (`ioes.dio.es.gov.br/dom`) — Prioridade 4.** Validar formato de página e volume de municípios ativos antes de integrar.
5. **Fornecedores avulsos e BA/SP/TO/AC/AP — Prioridade 5.** Usar Querido Diário onde já houver cobertura (SP/BA/capitais) e evitar `doem.org.br` enquanto mantiver *Bot Detection*.

## Fontes principais consultadas (30/12/2026)

- `https://www.diariomunicipal.com.br/` e `/robots.txt` · `/{slug}/pesquisar` · `/{slug}/materia/calendario` `[M]`
- `https://dados.ciga.sc.gov.br/robots.txt`, `/dataset/domsc-publicacoes-de-12-2026` `[M]` · `https://www.diariomunicipal.sc.gov.br/robots.txt` `[M]` · `https://consorciociga.gov.br` (291 municípios SC) `[C]`
- `https://diariooficial.famem.org.br/` `[M]` · `https://famem.org.br` (217 filiados MA) `[C]`
- `https://diariooficialms.com.br/robots.txt` e `/assomasul?pagina=filtro-avancado` `[M]` · `https://www.diarioficialdosmunicipios.org/robots.txt` `[M]` · `https://doem.org.br/` e `/robots.txt` `[M]`
- `https://www.ipm.com.br/`, `https://www.imap.org.br/`, `https://www.procedebahia.com.br/`, `https://www.instartecnologia.com.br/`, `https://www.portalfacil.com.br/` `[C]`
