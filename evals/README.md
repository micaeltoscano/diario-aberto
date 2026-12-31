# Avaliações do Diário Aberto

Este diretório guarda as 30 perguntas de avaliação (20 com resposta e 10 sem resposta nos diários de Maceió de `2026-10-01` a `2026-12-30`), os scripts para validar, medir e calibrar, e os arquivos JSON salvos em `evals/resultados/`.

Todas as perguntas começam com `"conferida_pelo_micael": false`. Só marque `true` depois de conferir a informação diretamente no PDF oficial.

## Como rodar

1. **Validar formato, contagem (20/10), evidências literais e links no banco** (somente leitura):

   ```bash
   uv run --no-sync python -m evals.validar
   ```

2. **Avaliar a etapa de busca (sem LLM)**:

   ```bash
   uv run --no-sync python -m evals.avaliar --etapa busca
   ```

   Salva o resultado em `evals/resultados/<data-hora>_busca_sem_llm_<modelo_embedding>.json`.

3. **Calibrar o limiar de similaridade a partir da busca**:

   ```bash
   uv run --no-sync python -m evals.calibrar
   ```

   Você também pode passar `--resultado evals/resultados/<arquivo>.json`.
   **Atenção:** a calibração usa a mesma amostra de 30 perguntas usada para medir a qualidade (risco de superajuste). Confirme o limiar com perguntas novas antes de fixá-lo.

4. **Avaliar a etapa completa (com LLM)**:

   ```bash
   # Com LLM_PROVEDOR=falso (testa o fluxo; resultado sai marcado como "não mede qualidade")
   uv run --no-sync python -m evals.avaliar --etapa completa --modo simples
   uv run --no-sync python -m evals.avaliar --etapa completa --modo grafo

   # Com provedor pago (exige trava explícita)
   uv run --no-sync python -m evals.avaliar --etapa completa --modo grafo --confirmar-custo
   ```

   A etapa completa usa data de referência fixa `2026-12-30` e bloqueia qualquer commit na tabela `consultas` (faz `rollback` ao final).

## O que cada número significa

| Medida | Significado | Meta inicial |
|---|---|---|
| **Página certa entre os 5 trechos** | Em quantas das 20 perguntas com resposta a página correta apareceu no top 5 da busca (aceita `paginas_aceitas`). | 16/20 |
| **Posição** | Em que colocação (1º a 5º) a página correta apareceu primeiro. | Só registrar |
| **Similaridades** | Menor, mediana, média e maior valor da melhor similaridade das 20 com resposta e das 10 sem resposta. | Base para calibrar o limiar |
| **Fonte certa** | Em quantas das 20 perguntas com resposta o agente respondeu `encontrou=true` citando uma fonte válida da página certa. | 16/20 |
| **"Não encontrei" certo** | Em quantas das 10 perguntas sem resposta o agente devolveu `encontrou=false`. | 9/10 |
| **Revisão manual (afirmação sem apoio)** | Lista de todas as respostas com `encontrou=true` para conferência humana contra os trechos citados. | 0 afirmações sem apoio |
| **Custo e tempo** | Custo total (quando informado pelo provedor) e tempo por pergunta. | Só registrar |

## Roteiro para o Micael conferir cada pergunta no PDF

Para cada linha de `evals/perguntas.jsonl`:

1. Abra o `link` do diário oficial no navegador e vá para o número de `pagina` indicado (em perguntas com `tem_resposta: true`).
2. Confirme que a `evidencia` aparece literalmente na página (desconsiderando quebras de linha e espaços extras).
3. Confira se a `resposta_esperada` resume o fato corretamente, sem inventar nada e sem nomes de pessoas ou CPFs.
4. Se a mesma informação também estiver em outra página, verifique se ela consta em `paginas_aceitas`.
5. Para as 10 perguntas com `tem_resposta: false`, revise o campo `verificacao_ausencia` e, se quiser confirmar no PDF/banco, busque os termos indicados.
6. Depois de conferir a pergunta, troque `"conferida_pelo_micael"` de `false` para `true` e rode `uv run --no-sync python -m evals.validar` novamente.
