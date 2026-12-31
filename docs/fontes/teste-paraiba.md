# Teste completo da Paraíba (da capital ao interior)

**Data do teste:** 30/12/2026. **Escopo:** coleta real no portal SIGPub/FAMUP (`2026-12-01` a `2026-12-30`), mapeamento das cidades grandes e fora da FAMUP (Querido Diário, raspadores abertos e portais próprios), busca com filtro `territorio_ids`, teste da API local (`POST http://127.0.0.1:8000/perguntas`, `LLM_PROVEDOR=falso`) e conferência direta em PDFs via `pdftotext`. **Nenhum nome de pessoa ou CPF foi registrado neste relatório.**

## Resumo executivo

- **SIGPub/FAMUP funcionou com zero falhas:** `pytest tests/test_sigpub.py` passou **10/10** em 0,49 s. A coleta de `2026-12-01` a `2026-12-30` processou **39/39 edições** (3.640 páginas lidas), encontrando **107 municípios** (94 com páginas casando o filtro de tema), gravando **343 diários novos** (+43 repetidos de 29–30/12), **607 páginas** e **1.732 trechos**. Apenas **1 página** ficou sem município (a própria federação FAMUP, pulada corretamente).
- **Totais da Paraíba no banco `diario_aberto` após a coleta:** **386 diários**, **94 municípios**, **676 páginas**, **1.932 trechos** (`sigpub`, período `2026-12-01` a `2026-12-30`). O banco inteiro (AL + PB + SC + amostras QD nacional) ocupa **146 MB** (`123 MB` na tabela `trechos`).
- **Conferência nos PDFs via `pdftotext`:** **20/20 páginas conferidas** bateram município certo, palavra-chave do tema e texto exato (sobreposição de palavras de **0,98 a 1,00**), **incluindo 5 páginas de duas colunas compartilhadas** entre municípios diferentes, sem vazamento entre colunas.
- **Grandes cidades fora da FAMUP:** **João Pessoa, Campina Grande, Mamanguape, Sousa, Cajazeiras, Guarabira e Catolé do Rocha não constam** no `<select id="busca_avancada_entidade">` da FAMUP (125 entidades). As demais cidades da lista (**Patos, Rio Tinto, Pombal, Monteiro, Itaporanga e Princesa Isabel**) estão na FAMUP e tiveram páginas coletadas.
- **API do Querido Diário indisponível para a PB hoje:** `/cities`, `/gazettes` de João Pessoa (`2507507`, dez/2026 e mais recentes) e busca geral dez/2026 deram **4/4 timeouts de 60 s**. Por isso **não** foi rodada coleta de João Pessoa pelo Querido Diário nem escrito raspador novo; recomenda-se adaptar o raspador existente `pb_joao_pessoa.py` direto contra `joaopessoa.pb.gov.br/doe-jp/` a partir de IP brasileiro (sem Zyte).
- **Qualidade de busca e API:** em **10 municípios indexados da PB** (20 perguntas naturais: 1 com resposta e 1 sem resposta por município), `app.busca.buscar(territorio_ids=[...])` colocou a página certa no **top-5 em 10/10** (9/10 no top-1) e manteve **7/10** perguntas sem resposta abaixo do limiar `0.63`. Na API local (7 chamadas HTTP 200 antes do limite de 10/h retornar HTTP 429), **6/7** devolveram `encontrou=True` com a fonte exata do município; porém a API **ainda não filtra por município**.
- **Principal problema de produto encontrado:** **76,5%** das páginas PB gravadas (517/676) casaram apenas termos genéricos (`homologação`, `convocação`, `nomeação`), e **314/676 (46,4%)** são claramente **licitações/pregões/Lei 14.133**, não concursos nem processos seletivos.

---

## 1. Coleta e indexação

### Testes e coleta SIGPub/FAMUP

```text
.venv/bin/pytest tests/test_sigpub.py
10 passed in 0.49s

.venv/bin/python -m app.coleta.fontes.sigpub --portal famup --desde 2026-12-01 --ate 2026-12-30
Relatório da coleta SIGPub — famup/PB:
  edicoes_encontradas: 39
  edicoes_processadas: 39
  edicoes_falhas: 0
  paginas_lidas: 3640
  paginas_sem_municipio: 1
  paginas_entidade_pulada: 1
  municipios_vistos: 107
  municipios_com_tema: 94
  diarios_novos: 343
  diarios_repetidos: 43
  paginas_gravadas: 607
  trechos_gravados: 1732
  entidades_puladas:
    - FEDERAÇÃO DAS ASSOCIAÇÕES DE MUNICÍPIOS DA PARAÍBA - FAMUP: 1 ocorrência(s)
```

### Indexação (`app.busca.indexar`)

- Ao iniciar `.venv/bin/python -m app.busca.indexar`, constatou-se que **outro processo de indexação já estava em execução** no mesmo banco (`python -m app.busca.indexar --lote 32`, além de um worker indexando trechos `querido_diario`). Para evitar disputa de CPU/MPS e trabalho duplicado na mesma fila `ORDER BY id`, o processo duplicado foi cancelado.
- Configuração ativa no ambiente: `EMBEDDING_DIMENSOES=256` (`halfvec(256)`), `BUSCA_MODO=hibrida`, `LIMIAR_SIMILARIDADE=0.63`, `LLM_PROVEDOR=falso`.
- Situação dos embeddings da Paraíba no momento dos testes de busca: **200 de 1.932 trechos indexados em 256d** (cobrindo 37 municípios com publicações de `2026-12-29` e `2026-12-30`). Os demais **1.732 trechos** (`2026-12-01` a `2026-12-28`) aguardam conclusão do indexador que já estava em andamento.

### Precisão do filtro de tema (`app/coleta/tema.py`)

Das **676 páginas** da Paraíba gravadas no banco:

| Grupo | Páginas | `%` | Observação |
|---|---:|---:|---|
| Com termo forte (`concurso público`, `processo seletivo`, `seleção simplificada`, `edital de abertura`, `estágio`) | 159 | 23,5% | Distribuídas em **35 municípios** |
| Só termo fraco (`homologação`, `convocação`, `nomeação`) | 517 | 76,5% | **314 páginas (46,4% do total)** contêm padrões claros de licitação (`pregão eletrônico`, `concorrência eletrônica`, `dispensa de licitação`, `inexigibilidade`, `ata de registro de preços`, `Lei 14.133`) |

---

## 2. Cobertura das cidades grandes e fora da FAMUP

A checagem foi feita diretamente em `https://www.diariomunicipal.com.br/famup/pesquisar` (`<select id="busca_avancada_entidade">`, 125 opções), na API `https://api.queridodiario.org.br`, no repositório `okfn-brasil/querido-diario` (`querido_diario_raspadores/gazette/spiders/pb/`) e nos portais oficiais das prefeituras (com `robots.txt` verificado antes de baixar qualquer PDF).

### Raspadores da Paraíba no `okfn-brasil/querido-diario` (MIT)

Foram encontrados **10 raspadores** em `querido_diario_raspadores/gazette/spiders/pb/`:
- `pb_joao_pessoa.py` (`2507507`, `BaseGazetteSpider`, **`zyte_smartproxy_enabled = True`**, URL `https://www.joaopessoa.pb.gov.br/doe-jp/`)
- 9 municípios pequenos usando `BaseAdiariosV1Spider` (`zyte=False`): Jacaraú (`2507309`), Jericó (`2507408`), Marizópolis (`2509156`), Pilõezinhos (`2511707`), Riachão (`2512747`), São José dos Ramos (`2514453`), Serraria (`2515906`), Sertãozinho (`2515930`), Tacima (`2516409`).

### Situação da API do Querido Diário (`api.queridodiario.org.br`)

- `GET /cities/2507507` (João Pessoa) respondeu uma vez: `level=3`, `availability_date=2021-01-05`, `publication_urls=['http://antigo.joaopessoa.pb.gov.br/semanariooficial/', 'https://www.joaopessoa.pb.gov.br/doe-jp/']`.
- Todas as demais chamadas individuais `/cities/{ibge}` e 4 chamadas com timeout de 60 s (`/cities`, `/gazettes?territory_ids=2507507` dez/2026, `/gazettes?territory_ids=2507507` mais recentes e `/gazettes` geral dez/2026 com `"concurso público"`) retornaram **`ReadTimeout`**. Isso confirma a instabilidade já registrada em `docs/fontes/querido-diario.md`.

### Fontes oficiais das 7 cidades da lista fora da FAMUP (+ Patos)

| Município (IBGE) | Na FAMUP? | Fonte oficial encontrada | `robots.txt` / bloqueios | Atualização e formato do PDF | Coletável hoje? | Esforço estimado |
|---|---|---|---|---|---|---|
| **João Pessoa** (`2507507`) | Não | `https://www.joaopessoa.pb.gov.br/doe-jp/` (raspador `pb_joao_pessoa.py` já existe) | **Permite** (`Disallow:` só em `/wp-admin/`, `/wp-includes/`, `/assets/`, `/wp-content/plugins/`). **Acesso direto do Brasil funciona sem Zyte (HTTP 200).** | **30/12/2026** (10 PDFs dez/2026 na pág. 1). Amostra `2026_Diario_1164_30-12.pdf`: 30,2 MB, 34 págs., **8.922 chars nas págs. 1–3** (texto selecionável). | **Sim (portal direto)**; não pela API QD hoje. | **2–4 h** adaptando `pb_joao_pessoa.py` (sem Zyte, com filtro de tema) |
| **Campina Grande** (`2504009`) | Não | `https://campinagrande.pb.gov.br/category/semanario-oficial/` | **Permite** (`Disallow: /wp-admin/`). HTTP 200. | **29/12/2026** (separatas) e **21–25/12/2026** (Semanário nº 3.019). **Atenção:** o Semanário regular (668 KB, 23 págs., **98.922 chars, média 4.301/pág.**) tem texto selecionável; a separata de 29/12 (32,4 MB, 228 págs.) teve só **315 chars nas págs. 1–3** (indício de anexo escaneado). | **Sim** (edições semanais digitais; pular separatas escaneadas). | **4–6 h** (WordPress categoria → post → PDF) |
| **Sousa** (`2516201`) | Não | `https://sousa.pb.gov.br/diarios-oficiais` | `robots.txt` HTTP 404 (sem restrição). HTTP 200. | **30/12/2026** (15 PDFs na pág. 1, filtro `?ano=2026`). Amostra `1913`: 903 KB, 13 págs., **3.496 chars nas págs. 1–3** (texto selecionável). | **Sim** | **2–4 h** (listagem HTML simples) |
| **Cajazeiras** (`2503704`) | Não | `https://www.cajazeiras.pb.gov.br/diariooficial.php` (edição `?id=1044` de 29/12/2026) | **BLOQUEADO pelo `robots.txt`:** `Disallow: /diario/`, `/concurso/`, `/portarias/`, **`/arquivos_download.php`**. O botão de download aponta para `arquivos_download.php?id=1044&pg=diariooficial`. | Não baixado para respeitar `robots.txt`. | **Não** (respeitando `robots.txt`). | Exigiria autorização formal da prefeitura ou adesão à FAMUP |
| **Guarabira** (`2506301`) | Não | `https://guarabira.online/diariooficial` (linkado pelo site da prefeitura) | **Permite** (`Disallow:` vazio). HTTP 200. | **29/12/2026** (16 PDFs recentes). Amostra 29/12 (2,35 MB, 7 págs.): **PDF híbrido** — págs. 1–4 quase sem texto (53–131 chars, imagem), págs. 5–7 com texto selecionável (5.252–6.642 chars/pág.). | **Parcial** (páginas digitais sim; capas/anexos escaneados exigiriam OCR). | **3–5 h** (listagem HTML simples; tratar páginas sem texto) |
| **Mamanguape** (`2508901`) | Não | `https://www.mamanguape.pb.gov.br/diario-oficial/diario-oficial-2026/` | **Permite** (`Disallow: /wp-admin/`). HTTP 200. | **Baixa frequência / atos avulsos** (8 PDFs soltos em 2026, não é diário regular; há portaria de 09/2026 prorrogando processo seletivo simplificado). Amostra: 242 KB, 1 pág., 1.311 chars (texto). | **Sim, baixo ganho** | **3–5 h** |
| **Catolé do Rocha** (`2504306`) | Não | `https://catoledorocha.pb.gov.br/jornal-oficial/` | **Permite** (`Disallow:` em `/admin/`, `/attachments/`, `/cache/`, `/includes/`, `/plugins/`). HTTP 200. | **Desatualizado na URL testada:** último PDF listado em **11/10/2025** (289 KB, 1 pág., 3.810 chars, texto selecionável). | **Incerto** (confirmar se há outro portal/diário em 2026). | **3–5 h** após confirmar URL ativa |
| **Patos** (`2510808`) | **Sim** (FAMUP) | Também tem página própria `patos.pb.gov.br/servicos/diario-oficial/p16_sectionid/336` | `robots.txt` permite listagem (`/admin/` bloqueado, e PDFs ficam em `/admin/tinyfinder/...`!). | Já coberto pela **FAMUP/SIGPub** (5 diários / 9 págs. em dez/2026). | **Sim pela FAMUP** (usar FAMUP, não o site próprio). | 0 h (já integrado) |

> **Observação sobre João Pessoa (`2507507`):** como a API do Querido Diário deu 4/4 timeouts de 60 s, **não** foi possível rodar `querido_diario_nacional --uf PB` nem `coletar` para `2507507`. A proposta recomendada é criar uma fonte dedicada reaproveitando a lógica de `pb_joao_pessoa.py` (MIT) direto de IP brasileiro contra `https://www.joaopessoa.pb.gov.br/doe-jp/`, com `robots.txt` ativo, 1 req/s, filtro por tema (`app/coleta/tema.py`) e `gravar_diario`. Atenção ao tamanho dos PDFs (~30 MB por edição).

---

## 3. Qualidade da busca, API local e conferência nos PDFs

### Busca com filtro `territorio_ids` e API local (sem filtro)

Testamos **10 municípios da PB já indexados em 256d** (`29–30/12/2026`), cobrindo Vale do Piancó, Seridó/Borborema, Alto Sertão, Sertão, Cariri Ocidental e Zona da Mata — **2 perguntas naturais por município** (1 com resposta esperada e 1 sem resposta esperada, total **20 perguntas**):

- **`app.busca.buscar(conn, pergunta, territorio_ids=[tid], limite=5)`** (`halfvec(256)`, modo `hibrida`):
  - **Perguntas com resposta (SIM):** **10/10 (100%)** trouxeram a página esperada no **top-5** (e **9/10** já na **1ª posição**; exceção: Nova Palmeira trouxe p.14 em 1º e p.10 em 2º, ambas de nomeação em concurso público).
  - **Similaridade ≥ `0.63` nas perguntas SIM:** **6/10** ficaram acima do limiar (Itaporanga `0.728`, Picuí `0.659`, Pedra Lavrada `0.743`, Cubati `0.734`, Bernardino Batista `0.678`, Sapé `0.715`). As 4 abaixo foram Nova Palmeira (`0.612`), Ouro Velho (`0.500`), Bonito de Santa Fé (`0.493`) e Uiraúna (`0.394`).
  - **Perguntas sem resposta (NÃO):** **7/10** ficaram corretamente abaixo de `0.63`. Passaram do limiar apenas **Cubati** (`0.637`), **Bernardino Batista** (`0.646`) e **Sapé** (`0.693`) — reforçando que o limiar `0.63` precisa ser recalibrado para `halfvec(256)` e que a recusa final depende também do LLM real.
- **API local `POST http://127.0.0.1:8000/perguntas` (`LLM_PROVEDOR=falso`, sem filtro por município):**
  - Das **7 chamadas HTTP 200** antes do limite por IP (`LIMITE_PERGUNTAS_POR_IP_HORA=10`), **6/7** devolveram `encontrou=True` com a **fonte exata** do município e da página esperada (inclusive Nova Palmeira p.10, cuja similaridade vetorial era `0.612`, mas a busca híbrida + reescrita do agente recuperou!).
  - **1/7** (Bonito de Santa Fé) devolveu `encontrou=False` (`sim=0.493 < 0.63`).
  - As **3 últimas chamadas** (Ouro Velho, Uiraúna, Sapé) retornaram **HTTP 429 (`limite_perguntas_excedido`)**, pois já havia 2 chamadas prévias de teste na mesma hora — confirmando o funcionamento do rate limit.
  - **Lacuna confirmada:** a API **não aceita filtro por município** (`territorio_ids` enviado no JSON é ignorado silenciosamente pelo Pydantic).

### Conferência direta nos PDFs oficiais via `pdftotext` (`#page=N`)

Foram conferidas **20 páginas** de **17 municípios** diretamente nos PDFs oficiais da Vox/FAMUP (`pdftotext -f N -l N`):
- **20/20** com `municipio` correto na página (`mun_ok=True`).
- **20/20** com a palavra-chave/ato esperado presente no PDF (`kw_ok=True`).
- **Sobreposição de palavras (DB ⊆ PDF):** **1,00 em 19/20 páginas** e **0,98 em 1/20** (Bernardino Batista p.23).
- **Separação de páginas de 2 colunas compartilhadas (5 casos testados):** Pombal × Santa Cecília (`ed.4271 p.31`), Picuí × Coremas (`ed.4275 p.281`), Mataraca × Massaranduba (`ed.4273 p.34`), Monteiro × Natuba (`ed.4276 p.57`) e Rio Tinto × Santa Cecília (`ed.4260 p.58`). **Zero vazamento** do município vizinho (confirmado manualmente em Rio Tinto p.58: `Santa Cecília` ausente no texto gravado para Rio Tinto).

---

## 4. Tabela final por município

| Município (IBGE) | Região PB | Fonte | Diários (dez/26) | Páginas do tema | Trechos (idx 256d) | Conferência PDF (`pdftotext`) | Busca `buscar(tid)` SIM / NÃO | API local (sem filtro) | Problemas observados |
|---|---|---|---:|---:|---:|---|---|---|---|
| **João Pessoa** (`2507507`) | Capital / Litoral | Própria (`doe-jp/`); API QD | 0 | 0 | 0 | — (amostra direta: 34 págs., texto ok) | — | — | Fora da FAMUP; API QD deu timeout 60 s. Propor fonte reusando `pb_joao_pessoa.py` sem Zyte. |
| **Mamanguape** (`2508901`) | Litoral Norte | Própria (WordPress) | 0 | 0 | 0 | — (amostra: 1 pág., texto ok) | — | — | Fora da FAMUP; atos avulsos de baixa frequência (8 PDFs em 2026). |
| **Rio Tinto** (`2512903`) | Litoral Norte | SIGPub/FAMUP | 1 | 1 | 4 (0) | 1/1 OK (`ed.4260 p.58`, overlap 1,00, sem vazamento) | Aguardando indexação | — | Falso positivo de filtro (notificação extrajudicial, não concurso). |
| **Campina Grande** (`2504009`) | Agreste / Borborema | Própria (Semanário) | 0 | 0 | 0 | — (Semanário 3.019: 23 págs., texto ok) | — | — | Fora da FAMUP; separata 29/12 (228 págs., 32 MB) parece escaneada (315 chars p.1–3). |
| **Patos** (`2510808`) | Sertão | SIGPub/FAMUP | 5 | 9 | 24 (0) | 1/1 OK (`ed.4277 p.7`, overlap 1,00) | Aguardando indexação | — | Só falsos positivos (licitação/dispensa/homologação) em dez/2026. |
| **Sousa** (`2516201`) | Sertão | Própria (`diarios-oficiais`) | 0 | 0 | 0 | — (amostra: 13 págs., texto ok) | — | — | Fora da FAMUP; fácil coleta (HTTP 200, 30/12/2026, `robots.txt` 404). |
| **Cajazeiras** (`2503704`) | Alto Sertão | Própria (`diariooficial.php`) | 0 | 0 | 0 | — (não baixado) | — | — | Fora da FAMUP; **`robots.txt` bloqueia `/arquivos_download.php` e `/diario/`**. |
| **Pombal** (`2512101`) | Sertão | SIGPub/FAMUP | 14 | 22 | 70 (2) | 2/2 OK (`ed.4260 p.53`, `ed.4271 p.31`, overlap 1,00) | Aguardando indexação | — | Maioria das páginas é licitação (só 4/22 com termo forte de concurso/PS). |
| **Monteiro** (`2509701`) | Cariri Ocidental | SIGPub/FAMUP | 10 | 10 | 23 (0) | 1/1 OK (`ed.4276 p.57`, overlap 1,00) | Aguardando indexação | — | Só falsos positivos (homologação de pregão/credenciamento) em dez/2026. |
| **Guarabira** (`2506301`) | Brejo | Própria (`guarabira.online`) | 0 | 0 | 0 | — (amostra: 7 págs., híbrido) | — | — | Fora da FAMUP; págs. 1–4 escaneadas e págs. 5–7 com texto selecionável. |
| **Itaporanga** (`2507002`) | Vale do Piancó | SIGPub/FAMUP | 11 | 40 | 145 (34) | 1/1 OK (`ed.4280 p.76`, overlap 1,00) | SIM: top-1 p.76 (`0.728`) / NÃO: `0.533` (OK) | OK (`encontrou=True`, p.76) | Ótimo caso real (Edital 01/2026, PSS professores). |
| **Catolé do Rocha** (`2504306`) | Sertão | Própria (`jornal-oficial/`) | 0 | 0 | 0 | — (amostra: 1 pág., texto ok) | — | — | Fora da FAMUP; último PDF visto na página é de 11/10/2025. |
| **Princesa Isabel** (`2512309`) | Serra do Teixeira | SIGPub/FAMUP | 3 | 7 | 17 (0) | 2/2 OK (`ed.4260 p.109 e p.111`, overlap 1,00) | Aguardando indexação | — | Ótimo caso real (Concurso 001/2024, convocações de posse). |
| **Picuí** (`2511400`) | Seridó / Borborema | SIGPub/FAMUP | 12 | 29 | 83 (10) | 2/2 OK (`ed.4279 p.105`, `ed.4275 p.281`, overlap 1,00) | SIM: top-1 p.105 (`0.659`) / NÃO: `0.495` (OK) | OK (`encontrou=True`, p.105) | Ótimo caso real (PSS Interno Edital 008/2026 + Conselho Tutelar). |
| **Pedra Lavrada** (`2511103`) | Seridó Oriental | SIGPub/FAMUP | 5 | 9 | 25 (4) | 1/1 OK (`ed.4279 p.99`, overlap 1,00) | SIM: top-1 p.99 (`0.743`) / NÃO: `0.497` (OK) | OK (`encontrou=True`, p.99) | Ótimo caso real (homologação do Processo Seletivo 002/2026). |
| **Cubati** (`2505006`) | Seridó Oriental | SIGPub/FAMUP | 9 | 15 | 33 (7) | 1/1 OK (`ed.4279 p.92`, overlap 1,00) | SIM: top-1 p.92 (`0.734`) / NÃO: `0.637` (passou `0.63`) | OK (`encontrou=True`, p.92) | Pergunta NÃO ficou ligeiramente acima do limiar `0.63`. |
| **Nova Palmeira** (`2510303`) | Seridó Oriental | SIGPub/FAMUP | 8 | 10 | 19 (4) | 1/1 OK (`ed.4280 p.10`, overlap 1,00) | SIM: top-2 p.10 (`0.612`) / NÃO: `0.541` (OK) | OK (`encontrou=True`, p.10) | Nomeações em concurso; top-1 foi p.14 (também nomeação). |
| **Bernardino Batista** (`2502052`) | Alto Sertão | SIGPub/FAMUP | 6 | 6 | 12 (3) | 1/1 OK (`ed.4279 p.23`, overlap 0,98) | SIM: top-1 p.23 (`0.678`) / NÃO: `0.646` (passou `0.63`) | OK (`encontrou=True`, p.23) | Pergunta NÃO ficou acima do limiar `0.63`. |
| **Bonito de Santa Fé** (`2502409`) | Sertão | SIGPub/FAMUP | 9 | 26 | 74 (8) | 1/1 OK (`ed.4274 p.24`, overlap 1,00) | SIM: top-1 p.26 (`0.493`) / NÃO: `0.498` (OK) | `encontrou=False` (`sim < 0.63`) | Pergunta SIM ficou abaixo do limiar `0.63`. |
| **Ouro Velho** (`2510600`) | Cariri Ocidental | SIGPub/FAMUP | 6 | 8 | 22 (8) | 1/1 OK (`ed.4280 p.36`, overlap 1,00) | SIM: top-1 p.36 (`0.500`) / NÃO: `0.544` (OK) | HTTP 429 (rate limit 10/h) | Pergunta SIM abaixo do limiar `0.63`. |
| **Uiraúna** (`2516904`) | Alto Sertão | SIGPub/FAMUP | 6 | 7 | 19 (1) | 1/1 OK (`ed.4280 p.74`, overlap 1,00) | SIM: top-1 p.74 (`0.394`) / NÃO: `0.394` (OK) | HTTP 429 (rate limit 10/h) | Só 1 trecho indexado; similaridade baixa (`0.394`). |
| **Sapé** (`2515302`) | Zona da Mata | SIGPub/FAMUP | 7 | 9 | 22 (6) | 1/1 OK (`ed.4280 p.50`, overlap 1,00) | SIM: top-1 p.50 (`0.715`) / NÃO: `0.693` (passou `0.63`) | HTTP 429 (rate limit 10/h) | Página p.50 é licitação (homologação de concorrência eletrônica). |
| **Barra de Santa Rosa** (`2501609`) | Curimataú | SIGPub/FAMUP | 6 | 23 | 77 (0) | 1/1 OK (`ed.4276 p.132`, overlap 1,00) | Aguardando indexação | — | Bom caso real (17/23 págs. com termo forte, seleção Educação). |
| **Mataraca** (`2509305`) | Litoral Norte | SIGPub/FAMUP | 7 | 17 | 50 (0) | 1/1 OK (`ed.4273 p.34`, overlap 1,00) | Aguardando indexação | — | Bom caso real (decreto prorrogando validade de concurso). |

*(Todos os municípios acima com `idx 256d = 0` serão cobertos automaticamente assim que o processo `app.busca.indexar` em andamento terminar a fila de SC e avançar para os trechos `14371..16461`.)*

---

## 5. Bugs, lacunas e melhorias recomendadas (sem alterar código)

1. **`app/api/main.py:201` (`PedidoPergunta`) e `app/agente/responder.py:93` (`_buscar_padrao`)** — **API não filtra por município nem UF.** `PedidoPergunta` aceita apenas `pergunta: str`, e `_buscar_padrao` não repassa `territorio_ids` nem `uf` para `app.busca.buscar.buscar`. Quando o usuário envia `territorio_ids` no JSON, o campo é ignorado silenciosamente.
   - *Recomendação:* adicionar `territorio_ids: list[str] | None = None` e `uf: str | None = None` em `PedidoPergunta`, repassando até `buscar(...)` (ou extrair o município mencionado na pergunta contra a tabela `municipios`).
2. **`app/coleta/tema.py:10` (`TERMOS_TEMA`)** — **Alto volume de falsos positivos de licitação (76,5% das páginas da PB sem termo forte; 46,4% claramente licitação).** Termos isolados como `"homologação"`, `"convocação"` e `"nomeação"` casam homologação de pregão/dispensa/credenciamento, convocação de licitante e nomeação de fiscal de contrato (ex.: Patos, Monteiro, Sapé, Juripiranga, Caaporã, Pombal).
   - *Recomendação:* exigir ao menos um termo forte (`concurso público`, `processo seletivo`, `seleção simplificada`, `edital de abertura`, `estágio`) **ou** exigir que `homologação`/`convocação`/`nomeação` não esteja em bloco exclusivo de licitação (`pregão eletrônico`, `dispensa`, `inexigibilidade`, `ata de registro de preços`). No Neon grátis de 1 GB, isso cortaria ~70% do armazenamento desperdiçado na PB.
3. **Calibração de `LIMIAR_SIMILARIDADE` para `halfvec(256)`** — o valor atual (`0.63`) deixou passar 3/10 perguntas NÃO (Cubati `0.637`, Bernardino Batista `0.646`, Sapé `0.693`) e barrou 4/10 perguntas SIM (Nova Palmeira `0.612`, Ouro Velho `0.500`, Bonito de Santa Fé `0.493`, Uiraúna `0.394`). Vale recalibrar com um conjunto de avaliação multi-município após o término da indexação de 256d.
4. **Proposta para João Pessoa (`2507507`)** — não depender da API do Querido Diário (4/4 timeouts de 60 s). Reaproveitar a lógica de `pb_joao_pessoa.py` (MIT) direto contra `https://www.joaopessoa.pb.gov.br/doe-jp/` de IP brasileiro (sem Zyte), respeitando `robots.txt` e 1 req/s, filtrando páginas do tema antes de gravar.
5. **Ordem de expansão na PB (fora da FAMUP):** João Pessoa (2–4 h) → Sousa (2–4 h) → Campina Grande (4–6 h, só edições semanais com texto) → Guarabira (3–5 h, tratando páginas híbridas). Evitar Cajazeiras enquanto `robots.txt` bloquear `/arquivos_download.php` e `/diario/`.
