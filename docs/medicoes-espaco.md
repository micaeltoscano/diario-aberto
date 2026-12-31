# Medições de espaço e busca do banco `diario_aberto`

Objetivo: caber no plano gratuito do Neon (1 GB) sem piorar a busca.

**Situação em 30/12/2026:** a migração `migracoes/011_espaco.sql` foi testada num banco cópia
(`diario_aberto_copia_esp`, criado a partir de `diario_aberto`). **Ela NÃO foi aplicada no
`diario_aberto`**: a medição mostrou latência da busca acima do limite de 30% combinado,
então a aplicação foi interrompida antes do passo 5 (ver "Decisão").

Unidades: MB = 10^6 bytes. KB = 1.024 bytes. PostgreSQL 17.12, pgvector 1.0.0, banco local
`127.0.0.1:5432`. Os valores de "depois" vêm do banco cópia (mesmos dados, `VACUUM FULL` feito).

## Condições da medição

- `ps` antes e depois: um `app.busca.indexar` ativo em outro banco
  (`diario_aberto_maceio_pdftotext`), sem uso de CPU no momento de cada rodada. Não há
  processo de escrita no `diario_aberto` nem no cópia.
- "Antes": código do commit `8c3ff5b`, numa worktree temporária, banco `diario_aberto` intocado.
- "Depois": código da árvore de trabalho, banco cópia já migrado.
- Modelo de embedding local (`google/embeddinggemma-300m`), sem chamada paga. `LLM_PROVEDOR=falso`.
- Latência: `buscar()` nas 30 perguntas de `evals/perguntas.jsonl`, 3 rodadas (90 amostras),
  limite 5, modo híbrido. EXPLAIN ANALYZE de 3 perguntas para separar a parte vetorial e a textual.

## Tabela antes/depois

| Métrica | Antes | Depois | Variação |
|---|---:|---:|---:|
| Tamanho do banco | **162,7 MB** | **72,4 MB** | −55% |
| Tabela `trechos` (total com índices e TOAST) | 136,1 MB | 61,5 MB | −55% |
| `trechos`: tabela + TOAST | 113,4 MB | 31,3 MB | −72% |
| `trechos`: índices | 22,8 MB | 30,1 MB | +7,3 MB (inclui HNSW novo 12,1 MB) |
| Índice textual (GIN) | 20,8 MB (coluna `texto_tsv`) | 17,1 MB (expressão) | −3,8 MB |
| Tabela `paginas` (total) | 15,9 MB | 0,5 MB | −97% |
| Bytes médios por trecho: `texto` | 1.149 B (1,12 KB) | 1.149 B (1,12 KB) | — |
| Bytes médios por trecho: `texto_tsv` | 1.721 B | removida | −1,68 KB |
| Bytes médios por trecho: `embedding` (768d) | 3.076 B | removida | −3,00 KB |
| Bytes médios por trecho: `embedding_256` | 520 B | 520 B | — |
| Bytes médios por página: `paginas.texto` | 2.727 B | removida | −2,66 KB |
| KB por trecho (tabela `trechos` total / trechos) | 8,18 KB | 3,69 KB | −55% |
| Busca (eval, 20 com resposta + 10 sem) | 19/20; posições {1: 12, 2: 6, 5: 1} | 19/20; posições {1: 12, 2: 6, 5: 1} | igual |
| Página certa: perguntas com posição diferente | — | 0 de 20 | — |
| Latência `buscar()` mediana | **187 ms** | **480 ms** | **+156%** |
| Latência `buscar()` p95 | 244 ms | 1.109 ms | +355% |
| Latência `buscar()` média | 188 ms | 674 ms | +258% |
| EXPLAIN parte vetorial (3 perguntas, ms) | 83,6 / 21,4 / 18,0 (seq scan) | 12,1 / 3,0 / 3,1 (HNSW) | ~6× mais rápida |
| EXPLAIN parte textual (3 perguntas, ms) | 330,1 / 130,2 / 84,7 (seq scan) | 361,7 / 356,1 / 370,8 (GIN de expressão) | ~3× mais lenta |

Notas:
- Antes, a parte textual já era seq scan (o planner não usava o GIN da coluna). Agora usa o GIN
  de expressão, mas precisa recalcular `to_tsvector` em cada candidato do `OR` (muitas linhas),
  e isso é o que custa tempo.
- A tabela `trechos` ainda tem 1.983 trechos sem `embedding_256` (pendentes do DOU). Eles não
  entram nos números de latência de embedding, mas entram no índice HNSW quando forem indexados.

## Medições intermediárias (para entender a decisão)

| Variante | Busca (19/20 e posições) | Mediana / p95 (ms) | Observação |
|---|---|---|---|
| Código novo sobre o banco antigo (sem migração) | igual ao antes | 2.465 / 2.890 | sem GIN de expressão: `to_tsvector` em toda a tabela |
| Migrado, HNSW com `ef_search=100` | 19/20; {1:12, 2:5, 4:1, 5:1} | não medido | p17 mudou de 2 para 4 |
| Migrado, HNSW com `ef_search=400` | 19/20; {1:12, 2:5, 3:1, 5:1} | não medido | p17 mudou de 2 para 3 |
| Migrado, `ef_search=800` | 19/20; {1:12, 2:6, 5:1} (igual) | — | top-10 idêntico ao exato nas 30 perguntas |
| Migrado, `ef_search=800`, `ts_rank` calculado uma vez | 19/20; {1:12, 2:6, 5:1} (igual) | 480 / 1.109 | versão final do código |

Por que `ef_search` alto: com 100 ou 400, o HNSW devolve, para algumas perguntas, candidatos
da cauda (posições 6 a 50) diferentes da busca exata, e o RRF muda a ordem do top 5. Com 800,
o top-10 bateu com a busca exata nas 30 perguntas. O máximo aceito pelo pgvector 1.0 é 1000.

## Projeção para 60 dias (fontes de hoje)

Ritmo de referência: 16.650 trechos em 91 dias (de 01/10 a 30/12/2026), ~183 trechos/dia,
incluindo o histórico de Maceió. Em 60 dias: +10.980 trechos. Estimativa (não medida):

| Cenário | Tamanho hoje | Em 60 dias |
|---|---:|---:|
| Antes (sem mudanças) | 162,7 MB | ~253 MB (8,18 KB/trecho) |
| Depois (migração 011 completa) | 72,4 MB | ~113 MB (3,69 KB/trecho) |

Os dois cabem no 1 GB do Neon com folga. Dobrando o ritmo, o cenário "depois" fica em
torno de 150 MB. A economia de espaço existe, mas não é o gargalo do plano gratuito neste volume.

## Decisão

**Parada antes do passo 5 (aplicar no `diario_aberto`).** A regra combinada era parar se a
latência mediana subisse mais de 30%: subiu **156%** (187 → 480 ms). A busca (19/20 e posições)
não piorou.

A causa é a mudança 1 (trocar a coluna `texto_tsv` armazenada por índice de expressão): o `ts_rank`
precisa recalcular o `to_tsvector` de cada trecho candidato, e o `OR` das consultas traz muitos
candidatos. Otimizei a consulta (cálculo do `ts_rank` uma vez por linha): 515 → 480 ms, o
suficiente para não mudar a conclusão.

Opções para decidir (não implementadas):
1. **Manter `texto_tsv` armazenado** (reverter só a mudança 1). Custo estimado: +28,6 MB da coluna
   (1,72 KB × 16.650), trocando o índice de expressão (17 MB) pelo GIN da coluna (20,8 MB).
   Banco estimado: ~105 MB hoje, ~165 MB em 60 dias. Ainda sobra folga no 1 GB. Não medido.
2. **Aceitar a latência** (+156%), se a busca de ~0,5 s for aceitável para o uso atual.
3. **Reduzir os candidatos textuais** (ex.: limitar o `OR` a termos mais raros). Muda o resultado;
   precisaria de nova avaliação.

Recomendação: opção 1. Mantém as outras mudanças (remoção de `paginas.texto`, do `embedding` 768d,
índice HNSW), que já mostraram busca igual e espaço menor.

## Estado do código e riscos

- Código da árvore de trabalho espera a migração 011. **Sem ela, a coleta falha no `diario_aberto`**:
  `paginas.texto` é `NOT NULL` e `gravar.py` já não grava essa coluna. Não rodar coleta contra o
  `diario_aberto` com este código antes de decidir.
- Sem a migração, a busca funciona, mas fica lenta (2,5 s de mediana, medição intermediária).
- `temas.embedding` (alertas): migrado para `halfvec(256)` pela truncagem Matryoshka normalizada, que
  é o mesmo que o modelo faz com `truncate_dim`. Não há temas cadastrados (0 nos dois bancos), então
  não houve recalibração. `ALERTAS_LIMIAR_SIMILARIDADE` continua em 0,5.
- A reconstrução de `paginas.texto` a partir dos trechos foi conferida nas 4.337 páginas do cópia:
  todas iguais palavra por palavra ao original (0 palavras a menos, 0 a mais).
- `evals.validar`: OK nas 30 perguntas (no banco cópia, com o código novo).
- Testes: `TEST_DATABASE_URL=postgresql://diario:diario@127.0.0.1:5432/diario_aberto_teste_esp
  uv run --no-sync pytest -q` → 322 passed.

## Arquivos de medição (fora do repositório)

Os JSON brutos ficaram no `scratchpad` da sessão (`medicoes/antes`, `medicoes/depois-copia-v2`,
`medicoes/novo-codigo-banco-antigo`, etc.). Scripts: `medir.py` e `checar_reconstrucao.py` no mesmo
diretório.
