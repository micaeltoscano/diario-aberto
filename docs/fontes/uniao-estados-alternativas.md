# Pesquisa R3 — União, Estados e Fontes Alternativas

Data da coleta: **30/12/2026**. Só leitura na internet, sem login, cadastro, aceitação de termos ou pagamento.  
Legenda: **[MEDIDO]** = testado por requisição HTTP/API em 30/12/2026 (comando indicado no texto); **[CITAÇÃO]** = obtido de documentação pública, repositório ou busca web (com link e data).  
Contexto: referência atual do projeto é `https://api.queridodiario.org.br/gazettes` (**[MEDIDO]** `curl "https://api.queridodiario.org.br/cities?levels=3"` retornou 510 municípios). Exigência do Diário Aberto: texto por **página**, data e link do PDF oficial, custo zero.

---

## (a) Diário Oficial da União (DOU)

| Fonte | Cobertura | Formato | Página do PDF? | Frequência / atraso | Limites e termos | Esforço | Riscos |
|---|---|---|---|---|---|---|---|
| **INLABS** (`inlabs.in.gov.br`, repo [Imprensa-Nacional/inlabs](https://github.com/Imprensa-Nacional/inlabs)) | 1 esfera (União — **concursos federais**) | XML (`.zip`, seções `DO1..DO3`, `DO1E..DO3E`) e PDF assinado (`do1..do3`) **[CITAÇÃO]** | PDF: **sim** (extração página a página). XML: **CITAÇÃO** aponta `numberPage`/`pdfPage`; no Ro-DOU `pdfpage` é mapeado para `href` (link) | Diária (dias úteis + extras); guarda **últimos 4 meses** **[CITAÇÃO]** | Gratuito desde 01/01/2020, mas exige **cadastro** (não realizado). Sem arquivo `LICENSE` no repo (`None`) | 6–12 h | `inlabs.in.gov.br/robots.txt` retornou página WAF `"Request Rejected"` **[MEDIDO]**; sem cadastro não testamos download real; PDF/XML exige conferir paginação real |
| **Dados Abertos IN / `dados.gov.br`** | 1 esfera (União, histórico) | Coleções XML/PDF para datas > 4 meses **[CITAÇÃO]** | Sim, se PDF; XML a verificar | Mensal/histórico **[CITAÇÃO]** | API `dados.gov.br/dados/api/publico/conjuntos-dados` retornou **HTTP 401** sem token **[MEDIDO]** | 6–10 h | Autenticação/instabilidade da API; foco em arquivo histórico, não tempo real |
| **Ro-DOU** ([gestaogovbr/Ro-dou](https://github.com/gestaogovbr/Ro-dou), GPL-3.0) | DOU + Querido Diário + **DOE-SP** (`doesp_hook.py`) **[MEDIDO]** | Cliente Python/Airflow (não é API). Lê `in.gov.br/consulta`, INLABS (Postgres/OpenSearch), QD e DOE-SP | No modo INLABS mapeia `pdfpage→href`; no modo `in.gov.br` retorna link da matéria HTML (sem página fixa) **[MEDIDO]** | Ativo (`pushed_at: 2026-12-29`) **[MEDIDO]** | Licença GPL-3.0 **[MEDIDO]**. Usado como referência técnica (não embutir Airflow no Lambda) | 2–4 h (só reuso de lógica) | `www.in.gov.br/robots.txt` retornou desafio **"Security Verification — Check Point"** **[MEDIDO]** (bloqueio anti-bot; não contornar) |

**Como baixar no INLABS por data** (**[MEDIDO]** via `curl` em `public/python/inlabs-auto-download-*.py` do repo oficial):
1. `POST https://inlabs.in.gov.br/logar.php` (`email`, `password`) → cookie `inlabs_session_cookie`.
2. XML: `GET https://inlabs.in.gov.br/index.php?p=AAAA-MM-DD&dl=AAAA-MM-DD-{SECAO}.zip` (header `origem: 736372697074`).
3. PDF: `GET https://inlabs.in.gov.br/index.php?p=AAAA-MM-DD&dl=AAAA_MM_DD_ASSINADO_{secao}.pdf`.
*(Nota: só o **Micael** deve decidir se cria a conta gratuita e lê os termos exibidos no cadastro.)*

---

## (b) Diários Oficiais dos 27 Estados (26 + DF)

Resumo: apenas **3 estados** tiveram API/dados abertos estruturados **comprovados** nos testes (**SP**, **RJ** e **SC** — só SP atende busca recente ao vivo sem chave). Os demais 24 operam via portal web/PDF (alguns com busca própria). Comandos: `curl -sS -m 8 -L -o /dev/null -w "%{http_code}" <url>` e consultas CKAN `/api/3/action/package_search?q=diario+oficial`.

### Destaques com API ou Dados Abertos

| UF | Fonte | Formato | Página/PDF? | Atualização | Licença / robots | Esforço | Observação / Risco |
|---|---|---|---|---|---|---|---|
| **SP** | `https://do-api-web-search.doe.sp.gov.br/v2` (descoberta no `doesp_hook.py` do Ro-DOU) | **API JSON sem chave** (`GET /journals`, `/advanced-search/publications`, `/publications/{id}` com HTML completo) **[MEDIDO HTTP 200]** | `editionPages: []` no item testado (**não confirmou página do PDF**; retorna `slug`, `authCode` e `content` HTML) **[MEDIDO]** | **Tempo real** (itens de `2026-12-01` retornados) **[MEDIDO]** | `robots.txt` da API: 404; do portal `doe.sp.gov.br`: devolve HTML SPA **[MEDIDO]**. Há também API oficial Prodesp com login gov.br **[CITAÇÃO]** | 8–12 h | **Inclui caderno `Municípios`** (ex.: Arco-Íris em 01/12/2026) **[MEDIDO]**. Risco: API interna não documentada pode mudar; falta validar termos e se há PDF/página |
| **RJ** | CKAN `dadosabertos.rj.gov.br` (`secc_doerj_*`, **293 datasets**) | **JSON** via API CKAN (`package_show`) **[MEDIDO HTTP 200]** | **Não** (JSON lido via `Range: 0-1200` traz só `[data, texto]`, sem página nem URL do PDF) **[MEDIDO]** | **Atualizado em 30/12/2026** (`2026 Parte 1`) **[MEDIDO]** | `"Licença não especificada"` **[MEDIDO]** | 6–10 h | Agrupado por tipo (`i_edital`, `i_portaria` etc.) e ano. Não substitui o PDF se a citação exigir página oficial |
| **SC** | CKAN `dados.sc.gov.br` (`diario-oficial-sc-edicoes` e `-publicacoes`) | **CSV/XLSX** (`edicoes_2011_2025.csv`, `publicacoes_2012..2025.csv`) **[MEDIDO HTTP 200]** | `edicoes` traz **`url_completads_arquivo` (PDF direto)**; `publicacoes` traz resumo/título + edição, **sem página** **[MEDIDO via Range]** | Metadado parado em **21/07/2025** **[MEDIDO]** | **CC Atribuição** **[MEDIDO]** | 4–8 h | Bom para histórico/PDFs em lote, mas com atraso de >1 ano no catálogo; edições recentes estão no portal `portal.doe.sea.sc.gov.br` |
| **DF** | `dodf.df.gov.br` (`dodf_watcher` cita `/index/jornal-json`) | Hoje `/index/jornal-json` devolve **HTML**, e `/` retornou **HTTP 202** **[MEDIDO]** | PDF no portal; `robots.txt` libera `/` (exceto PDFs de 2010/2014/2017 listados) **[MEDIDO]** | Diária **[CITAÇÃO]** | `dados.df.gov.br/api/3/action/package_search` retornou **404** **[MEDIDO]** | 12–20 h | API JSON citada no repo da UnB parece desativada/mudada; exige reengenharia cuidadosa |

### Mapa completo dos 27 estados (status medido em 30/12/2026)

Portais CKAN testados sem retorno útil de DO: `dados.rs.gov.br` (0), `dados.pb.gov.br` (0), `dados.pe.gov.br` (0), `dados.ba.gov.br` (0), `dadosabertos.sp.gov.br` (2, não DO), `dados.es.gov.br` (2, não DO), `dadosabertos.go.gov.br` ("Acesso Negado"), `dados.al.gov.br` (HTML), `dados.mt.gov.br` (404), `dados.pr.gov.br` (301), `dadosabertos.rs/ce/am/pa/ms.gov.br` (erro DNS/HTTP 000) **[MEDIDO]**.

| UF | Portal oficial | HTTP **[MEDIDO]** | Via identificada (formato) |
|---|---|---|---|
| **AC** | `https://diario.ac.gov.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **AL** | `https://www.imprensaoficial.al.gov.br/` | 200 | Web / PDF; `robots.txt` HTTP 200 **[MEDIDO]** |
| **AM** | `https://diario.imprensaoficial.am.gov.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **AP** | `https://diofe.portal.ap.gov.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **BA** | `https://dool.egba.ba.gov.br/` | 200 | Web / PDF (EGBA) **[CITAÇÃO]** |
| **CE** | `https://www.ce.gov.br` (Casa Civil) **[CITAÇÃO]** | 000 (subdomínios DOE) | Web / PDF; URLs antigas `imprensaoficial.ce.gov.br` e `pesquisa.doe.seplag.ce.gov.br` falharam **[MEDIDO]** |
| **DF** | `https://www.dodf.df.gov.br/` | 202 | Web / PDF (`jornal-json` virou HTML) **[MEDIDO]** |
| **ES** | `https://ioes.dio.es.gov.br/` | 200 | Web / PDF; `robots.txt` 404 **[MEDIDO]**; API de envio autenticada **[CITAÇÃO]** |
| **GO** | `https://diariooficial.abc.go.gov.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **MA** | `https://www.diariooficial.ma.gov.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **MG** | `https://www.jornalminasgerais.mg.gov.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **MS** | `https://www.diariooficial.ms.gov.br/` | 200 | Web / PDF (`spdo.ms.gov.br` deu 000) **[MEDIDO]** |
| **MT** | `https://www.iomat.mt.gov.br/` | 200 | Web / PDF; `robots.txt` e `/iomat/swagger.json` deram 404 **[MEDIDO]** |
| **PA** | `https://www.ioepa.com.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **PB** | `https://auniao.pb.gov.br/servicos/doe` | 200 | Web / PDF; `robots.txt` HTTP 200 **[MEDIDO]** |
| **PE** | `https://www.cepe.com.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **PI** | `https://www.diario.pi.gov.br/` | 403 | Bloqueou requisição direta (`diariooficial.pi.gov.br` deu 000) **[MEDIDO]** |
| **PR** | `https://www.imprensaoficial.pr.gov.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **RJ** | `https://www.ioerj.com.br/` + CKAN RJ | 200 | **JSON histórico/atual** (sem página) + PDF no IOERJ **[MEDIDO]** |
| **RN** | `https://diariooficial.rn.gov.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **RO** | `https://diof.ro.gov.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **RR** | `https://www.imprensaoficial.rr.gov.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **RS** | `https://www.diariooficial.rs.gov.br/` | 200 | Web / PDF **[CITAÇÃO]** |
| **SC** | `https://portal.doe.sea.sc.gov.br/` + CKAN SC | 200 | **CSV/XLSX (até 2025)** + PDF direto **[MEDIDO]** |
| **SE** | `https://iose.se.gov.br/diario-oficial` **[CITAÇÃO]** | 000 (URLs antigas) | Web / PDF (`segrase.se.gov.br` e `diariooficial.se.gov.br` deram 000) **[MEDIDO]** |
| **SP** | `https://doe.sp.gov.br/` + API `do-api-web-search` | 200 | **API JSON ao vivo** (5 cadernos, incl. Municípios) **[MEDIDO]** |
| **TO** | `https://diariooficial.to.gov.br/` | 200 | Web / PDF **[CITAÇÃO]** |

*Esforço e risco dos 24 estados sem API:* **12–25 h por estado** (300–600 h no total), manutenção contínua se layout mudar, e risco de PDFs antigos escaneados (exigiria OCR — fora da v1) e WAF/CAPTCHA.

---

## (c) Agregadores de Terceiros e APIs Comerciais

Todos abaixo **não servem para o Diário Aberto** (objetivo gratuito e reuso aberto):

| Serviço | O que oferece | Camada gratuita / custo | Termos / robots.txt | Veredito |
|---|---|---|---|---|
| **Escavador** (`api.escavador.com/v2/docs/`) | API REST de processos e Diários Oficiais (DOU/DOE/DOM), busca por termo/OAB/nome **[CITAÇÃO]** | Sem *free tier* permanente; créditos de teste; franquias B2B citadas em licitações ~R$ 500–1.000/mês ou por consulta **[CITAÇÃO]** ([PNCP](https://www.pncp.gov.br)) | `escavador.com/termos-de-uso` retornou **HTTP 403** (anti-bot); `robots.txt` bloqueia `/busca`, `/api/v2/*`, `/diarios/*/DOE*/executivo` e `/DOM*/executivo`; `api.escavador.com/robots.txt` bloqueia `/*` exceto docs **[MEDIDO]**. Termos vedam scraping e revenda **[CITAÇÃO]** | **Não serve** (custo + termos + risco LGPD) |
| **Jusbrasil** (`jusbrasil.com.br`) | Consulta web e soluções corporativas sob consulta (sem API pública gratuita) **[CITAÇÃO]** | Não há API gratuita pública **[CITAÇÃO]** | `robots.txt` (revisado 03/12/2026): **`User-agent: * / Disallow: /`** **[MEDIDO]**. Termos vedam bots, scrapers e APIs não autorizadas **[CITAÇÃO]** | **Não serve** (custo + termos + bloqueio) |
| **DadosAPI** (`dadosapi.com`) | API JSON de DOU (Seções 1–3) + webhook/alertas (`HTTP 200` na home **[MEDIDO]**) | Sem plano grátis; Starter **R$ 379/mês** (250 req), Growth R$ 599, Scale R$ 979 **[CITAÇÃO]** | Uso comercial por franquia; não redistribuição livre | **Não serve** (custo) |
| **Brasil Dados** (`brasildados.org`) | Monitor DOU/licitações em JSON/CSV/XLSX **[CITAÇÃO]** | Pré-pago por consumo (sem grátis contínuo) **[CITAÇÃO]** | Comercial | **Não serve** (custo) |
| **Apify** (atores de terceiros) | Scrapers sob demanda do DOU/QD **[CITAÇÃO]** | Pay-per-use (crédito mensal mínimo na Apify) **[CITAÇÃO]** | Intermediário; sem garantia de página/PDF oficial | **Não serve** (custo + dependência de scraper terceiro) |
| **DOU Alerta** (`doualerta.com.br`) | Clipping de termos no DOU por assinatura **[CITAÇÃO]** | Pago (~R$ 29,90–189,90/ano), sem API aberta **[CITAÇÃO]** | Uso em painel/alerta próprio | **Não serve** (custo + não é fonte de texto por página) |

---

## (d) Fontes Específicas de Concursos (como "pista")

| Site | Termos de uso e `robots.txt` | Pode usar como "pista" automatizada? |
|---|---|---|
| **PCI Concursos** (`pciconcursos.com.br` + `mcp.pciconcursos.com.br/mcp`) | **[MEDIDO]** `robots.txt` libera `/` (barra `/pdf/`, `/*.pdf`, `/*.php`). Porém os **Termos de Uso** (atualizados em **22/12/2026**) determinam: (1) **Seção 5**: MCP liberado *apenas* em assistentes de uso geral (Claude, ChatGPT, Gemini) ativados pelo próprio usuário — *"não se estende a aplicativos, sites ou serviços criados por outras pessoas ou empresas"*; (2) **Seção 6**: **proíbe** criar apps/bots/agentes com o MCP ou dados do site e **proíbe scraping em qualquer volume**, mesmo gratuito, educacional ou citando a fonte; (3) **Seção 7**: **não concede parcerias, API ou exceções individuais**. | **Não.** Proibição explícita e recente impede até uso automatizado como pista. Uso manual pelo Micael continua permitido. |
| **Folha Dirigida / Qconcursos** (`folha.qconcursos.com`) | **[MEDIDO]** `robots.txt` libera `/` (barra `/*.json`, `/*.js`). **[CITAÇÃO]** Termos de EdTechs/assinatura vedam robôs e extração automatizada de conteúdo/artigos. | **Não sem leitura/autorização.** Risco contratual e de bloqueio anti-bot (Cloudflare). |
| **JC Concursos** (`jcconcursos.com.br`) | **[MEDIDO]** `robots.txt` libera `/` (`sitemap.xml`). **[CITAÇÃO]** Proteção por direitos autorais (Lei 9.610/98); veda reprodução/extração em massa sem autorização. | **Não para automação.** Mesmo como pista, risco de violação de termos/direitos autorais. |
| **Estratégia Concursos / Gran Cursos** | **[MEDIDO]** `robots.txt` libera páginas públicas gerais (barra buscas/PDFs/parâmetros). **[CITAÇÃO]** Termos vedam scraping, bots e cópia de conteúdo. | **Não.** Não são fontes primárias nem abertas para automação. |

**Conclusão sobre "pista":** tecnicamente, citar só o diário oficial protege a veracidade jurídica, mas **extrair pistas automaticamente de sites privados que proíbem bots/apps viola os termos de uso**. Para o Diário Aberto (projeto público de portfólio), manter apenas fontes oficiais/abertas é mais limpo juridicamente. *(Exceção possível fora deste escopo: RSS/sitemaps públicos **somente** se os termos permitirem expressamente — nenhum dos 4 acima permitiu.)*

---

## Recomendação ordenada

1. **Municípios (base atual):** manter **Querido Diário** (`https://api.queridodiario.org.br/gazettes` — 510 municípios medidos) e priorizar a cobertura municipal antes de construir scrapers estaduais. *(Esforço: já em curso.)*
2. **União (concursos federais) — INLABS:** criar conta gratuita (ação do Micael, lendo termos no cadastro), testar 1 dia real de **PDF assinado** (`do1..do3`) e **XML** (`DO1..DO3`) para confirmar paginação exata (`pdfPage`/`numberPage`), e só então integrar como 2ª fonte oficial. *(6–12 h; cobre todos os concursos federais sem custo.)*
3. **Estado de SP — API `do-api-web-search.doe.sp.gov.br/v2`:** ótima 3ª fonte gratuita em tempo real (inclui caderno **Municípios** de SP!). Antes de integrar, conferir manualmente os termos de uso do DOE-SP e verificar como obter a página/PDF oficial (já que `editionPages` veio vazio na amostra). *(8–12 h.)*
4. **SC (CKAN `dados.sc.gov.br`) e RJ (CKAN `dadosabertos.rj.gov.br`):** usar apenas se houver demanda específica — SC serve como histórico em lote com link do PDF (catálogo parado em 07/2025); RJ serve só para busca textual auxiliar (sem página/PDF e sem licença explícita). *(4–10 h cada.)*
5. **Demais 23 estados:** **não** implementar agora. Custo alto de engenharia e manutenção (12–25 h/estado), WAF (ex.: PI deu 403) e risco de OCR. Avaliar caso a caso ou via contribuição ao Querido Diário.
6. **APIs comerciais e sites de concursos (PCI etc.):** **descartar** para automação no Diário Aberto (custo ou proibição explícita nos termos).

---

*Principais fontes consultadas em 30/12/2026: [Imprensa-Nacional/inlabs](https://github.com/Imprensa-Nacional/inlabs) · [gestaogovbr/Ro-dou](https://github.com/gestaogovbr/Ro-dou) · [UnB-KnEDLe/dodf_watcher](https://github.com/UnB-KnEDLe/dodf_watcher) · [DOE-SP API](https://do-api-web-search.doe.sp.gov.br/v2/journals) · [Dados Abertos RJ](https://www.dadosabertos.rj.gov.br/api/3/action/package_search?q=doerj) · [Dados SC](https://dados.sc.gov.br/api/3/action/package_show?id=diario-oficial-sc-edicoes) · [PCI Termos de Uso](https://www.pciconcursos.com.br/termos-de-uso) · [PCI MCP](https://www.pciconcursos.com.br/mcp) · [Escavador API Docs](https://api.escavador.com/v2/docs/) · [PNCP](https://www.pncp.gov.br) · [DadosAPI](https://dadosapi.com/) · [Brasil Dados](https://brasildados.org/) · [DOU Alerta](https://doualerta.com.br/).*
