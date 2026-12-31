# Como sair de Maceió para o Brasil todo

Resumo das três pesquisas de 30/12/2026 e do andamento da implementação. Detalhes, comandos e links em `docs/fontes/`:
`querido-diario.md` (R1), `agregadores-municipais.md` (R2), `uniao-estados-alternativas.md` (R3) e `teste-paraiba.md`.

## Status da implementação (30/12/2026)

- [x] **Tabela de municípios (IBGE)** — `migracoes/008_brasil.sql` e `app/coleta/municipios.py` (`uf` e `fonte` em `diarios`).
- [x] **Filtro por tema** — `app/coleta/tema.py` (termos fortes e termos fracos com janela de contexto e exclusão de licitação/cargo em comissão) e `app/coleta/refiltrar_tema.py`.
- [x] **Gravação idempotente multi-município** — `app/coleta/gravar.py` (mantendo o número real da página `#page=N`).
- [x] **Janela curta de retenção** — `app/coleta/limpar_antigos.py` (`JANELA_DIAS=90`).
- [x] **Embeddings menores (256 dimensões em `halfvec(256)`)** — `migracoes/009_embedding_256.sql` e `app/busca/indexar.py`.
- [x] **Busca nacional no Querido Diário** — `app/coleta/fontes/querido_diario_nacional.py`.
- [x] **SIGPub** — `app/coleta/fontes/sigpub.py` (portal `famup`/PB testado em 30/12/2026; demais 20 portais estaduais cadastrados em `PORTAIS_SIGPUB`).
- [x] **DOM/SC (CIGA Dados)** — `app/coleta/fontes/dom_sc.py` (via ZIPs HTML em `dados.ciga.sc.gov.br`, sem `/api/`, `Crawl-Delay: 10`).
- [x] **João Pessoa (DOE-JP)** — `app/coleta/fontes/joao_pessoa.py` (adaptado de `pb_joao_pessoa.py` sem Zyte, respeitando `robots.txt` e 1 req/s).
- [x] **Fila de pedidos de municípios** — `migracoes/010_pedidos_municipio.sql` e `app/coleta/pedidos.py`.
- [x] **Coleta diária unificada** — `app/coleta/diaria.py` (com `advisory lock`, `execucoes_coleta`, prioridade por pedidos e integração em `POST /interno/coletas`).
- [ ] **Demais portais SIGPub** — ativar e validar `ama`, `amm-mg`, `famurs`, `amp`, `amupe` e demais portais em `PORTAIS_SIGPUB` (vigiar espaço no Neon).
- [ ] **DOU pelo INLABS** — concursos federais; depende de o Micael fazer o cadastro gratuito.
- [ ] **DOE-SP e demais sistemas** — validar termos/PDF da API `do-api-web-search.doe.sp.gov.br/v2` e portais fora do SIGPub (ex.: Campina Grande, Sousa, Guarabira, FAMEM-MA).
- [ ] **Avaliação multi-município e limpeza do vetor 768d** — ampliar `evals/perguntas.jsonl` com outras cidades, recalibrar `LIMIAR_SIMILARIDADE` para `halfvec(256)` e remover a coluna legada `embedding vector(768)` após validação.

## O que existe

| Fonte | Cobertura (medida) | Página do PDF? | Termos | Observação |
|---|---|---|---|---|
| Querido Diário, API | 510 municípios em dia (nível 3), mais 445 parciais, de 5.570 | Não no `txt_url`; sim extraindo do PDF | Aberto | Busca nacional funciona: 88 diários de 60 municípios com "concurso público" em 23 a 30/12. Instável: cerca de 27% de respostas acima de 20 s |
| Raspadores do Querido Diário (MIT) | 449 raspadores e 22 classes-base (`sigpub`, `doem`, `dosp`, `instar`…) | Sim, com o PDF | MIT | Dá para rodar no computador para cidades que a API não traz |
| SIGPub (diariomunicipal.com.br) | 2.273 municípios em 22 portais de 20 UFs (~41% do país) | Sim, PDF com texto | robots.txt permite | Uma edição junta vários municípios (320 a 2.824 páginas por dia); é preciso separar por município |
| DOM/SC (CIGA) | 291 municípios de SC | Sim, link `#page=N` | Crawl-delay de 10 s | 3 arquivos ZIP por dia com JSON |
| DOU, pelo INLABS | União (concursos federais) | Sim (XML e PDF) | Grátis, exige cadastro do Micael | O Ro-DOU já liga o ato à página |
| DOE-SP, API | Estado de SP e caderno dos municípios | A conferir (veio vazio na amostra) | A conferir | JSON aberto, sem chave |
| Descartados | Escavador, Jusbrasil, DadosAPI, PCI Concursos, doem.org.br, diariomunicipal.sc.gov.br | | Custo, termos ou bloqueio de robôs | |

## O limite que manda: espaço no banco

Maceió, 3 meses: 98 diários, 10.735 trechos, **86 MB** só na tabela de trechos. Só 1.493 trechos (14%) falam do tema (concurso, processo seletivo, convocação, nomeação, edital). O Neon grátis tem **1 GB**. Guardar o Brasil inteiro é impossível nesse plano. Os caminhos são:

1. **Guardar só o que é do tema:** filtrar por palavras antes de gerar embeddings, e baixar só as páginas que casam.
2. **Janela curta:** por exemplo, os últimos 90 dias, apagando o resto.
3. **Embeddings menores:** o EmbeddingGemma aceita 256 dimensões e o pgvector aceita `halfvec`. Isso divide o espaço do vetor por cerca de 6. **Trocar isso obriga a refazer os embeddings e a avaliação**, como manda a descrição.

## Recomendação, em ordem

1. **Busca nacional no Querido Diário como descoberta** (6 a 10 h): `querystring` com os termos do tema, sem `territory_ids`, baixar só os PDFs encontrados, extrair só as páginas que casam e guardar só elas. Leva a 510 municípios sem raspar nada.
2. **SIGPub** (8 a 20 h): reaproveitar a classe-base `sigpub` dos raspadores do Querido Diário (MIT), começando por um portal (ex.: FAMUP, para incluir a Paraíba), separando cada município e a sua página. É o maior ganho: +2.273 municípios.
3. **DOM/SC** (4 a 6 h): JSON pronto, +291 municípios.
4. **DOU pelo INLABS:** concursos federais. Depende de o Micael fazer o cadastro.
5. **Depois:** DOE-SP, demais sistemas (`doem`, `dosp`, `instar`), e os estados sem agregador (SP, BA, TO, AC e AP são os mais fragmentados).

Junto com o passo 1: tabela de municípios (código IBGE, UF, fonte), campo "município" na pergunta ou detectado nela, filtro por município e UF na busca, e as 30 perguntas de avaliação ampliadas com outras cidades.

## Riscos

- **Bloqueio e lentidão:** coleta lenta e educada, sempre do computador do Micael (IP brasileiro), nunca do Lambda.
- **Separar município numa edição conjunta (SIGPub):** é o ponto mais difícil e precisa de testes com edições reais.
- **PDFs escaneados:** ficam de fora, porque OCR está fora do escopo.
- **Neon:** o filtro por tema e a janela de dias são obrigatórios; vigiar o tamanho do banco.

## Decisões do Micael (aprovadas em 30/12/2026)

- [x] Ordem acima e filtro por tema com janela de dias (`JANELA_DIAS=90`).
- [x] Embeddings em 256 dimensões (`halfvec(256)`).
- [ ] Fazer ou não o cadastro no INLABS (DOU).
