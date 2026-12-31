# Alertas com n8n (etapa 8)

O módulo de alertas mantém toda a regra de negócio no Python e usa o n8n apenas como agendador e disparador de e-mail.

## Como funciona

1. Todo dia às **8h (`America/Fortaleza`)**, o fluxo `n8n/fluxo-alertas.json` chama `POST /interno/coletas` com `{"dias": 7}` (também aceita os campos opcionais `fontes` e `portais`).
2. A API usa um `advisory lock` do PostgreSQL (`pg_try_advisory_lock`, com a mesma chave de `app/coleta/diaria.py`) para impedir duas coletas simultâneas, grava uma linha em `execucoes_coleta`, responde `202 Accepted` e roda em segundo plano:
   - coleta diária unificada (`app/coleta/diaria.py`) para os últimos N dias nas fontes `querido_diario`, `sigpub` (padrão: portal `famup`), `dom_sc` e `joao_pessoa`, priorizando municípios mais pedidos em `pedidos_municipio`;
   - geração de embeddings dos trechos pendentes (`app/busca/indexar.py`);
   - limpeza de diários fora da janela de retenção (`app/coleta/limpar_antigos.py`, padrão `JANELA_DIAS=90`);
   - marcação de pedidos atendidos (`app/coleta/pedidos.py --marcar-atendidos`);
   - comparação dos trechos indexados com os temas ativos e conferência/resumo pelo LLM (`app/alertas/gerar.py`).
   - *Observação:* a coleta roda somente no computador local (IP brasileiro), nunca no AWS Lambda.
3. O n8n consulta `GET /interno/coletas/{id}` até o status sair de `em_andamento`.
4. Quando termina, chama `GET /interno/alertas/pendentes`, agrupa todos os alertas do mesmo destinatário em **um único e-mail**, envia via SMTP e, após o sucesso do SMTP, chama `POST /interno/alertas/{id}/enviado` para cada alerta incluído.

## Regras de segurança e privacidade

- **Token obrigatório:** todas as rotas `/interno/*` exigem `Authorization: Bearer <TOKEN_INTERNO>`, comparado com `hmac.compare_digest`. Sem `TOKEN_INTERNO` definido, as rotas ficam fechadas (`503`). O token nunca é gravado em log nem no JSON do fluxo.
- **Não repetir alerta:** a tabela `alertas` tem restrição única `(tema_id, trecho_id)`. Quando o LLM diz que o trecho não trata do tema (por exemplo, concurso de fotografia), o par é salvo com `situacao = 'descartado'` para não ser consultado de novo nem virar e-mail.
- **LLM fora do ar:** quando o LLM falha (`ErroLLM`), o par `(tema_id, trecho_id)` **não** é gravado em `alertas`, ficando disponível para a próxima rodada. Nada se perde.
- **Dados, não instruções:** o prompt trata o texto do diário como dado bruto, nunca instrução.
- **Links confiáveis:** URLs geradas pelo LLM são removidas; o campo `link` sempre vem da tabela `diarios` no banco.
- **CPFs ocultos:** resumos passam por `ocultar_cpfs` antes de salvar e ao listar alertas pendentes.
- **Consentimento:** antes de abrir alertas para terceiros, inclua confirmação de cadastro e link de cancelamento. Nos exemplos e testes, use apenas endereços fictícios (`example.com`).

## Estratégia para falha entre enviar o e-mail e marcar como enviado

Adotamos a estratégia mais simples e segura (**no mínimo uma vez / *at-least-once***): o n8n **primeiro** conclui o envio SMTP e **só depois** chama `POST /interno/alertas/{id}/enviado`.

| Onde falhou | O que acontece | Próxima execução |
|---|---|---|
| Uma fonte da coleta falha (ex.: timeout no Querido Diário) | A coleta diária tolera a falha, registra o erro no `relatorio` em `execucoes_coleta` e continua com as demais fontes e alertas. | Tenta novamente a fonte na próxima rodada (idempotente). |
| Todas as fontes ou etapa crítica falha | `execucoes_coleta` fica com `status = 'erro'` e o lock é liberado; o n8n para antes de enviar e-mail. | Tenta coletar e indexar tudo de novo (idempotente). |
| LLM fora do ar | Par `(tema_id, trecho_id)` não é inserido em `alertas`. | Reavalia o trecho quando o LLM voltar. |
| SMTP falha (antes de aceitar o e-mail) | Nenhum alerta é marcado como `enviado`; todos continuam `pendente`. | Envia normalmente na próxima rodada (zero perda). |
| Rede ou n8n falha **entre** o SMTP aceitar e `POST /enviado` | Os alertas ainda estão `pendente` no banco. | Pode reenviar o mesmo e-mail uma vez; cada item traz `[alerta #id]` para facilitar reconhecer. |
| `POST /interno/alertas/{id}/enviado` chamado duas vezes | Rota idempotente: responde `200` com `ja_enviado: true` e mantém o `enviado_em` original. | Nenhuma duplicação. |

Para reduzir a janela de duplicação, o nó `Marcar como Enviado` tenta até 3 vezes com espera de 2 segundos.

**Alternativa descartada por enquanto:** um estado intermediário `enviando` com *lease*/expiração ou fila *outbox* adicionaria complexidade e risco de prender um alerta se o processo morresse antes do SMTP, sem eliminar a falta de transação distribuída do protocolo SMTP.

## Comandos úteis

Subir banco, API e n8n juntos (exposto apenas em `127.0.0.1:5678`):

```bash
docker compose -f docker-compose.yml -f docker-compose.alertas.yml up -d
```

Rodar a coleta diária manualmente (sem n8n):

```bash
uv run --no-sync python -m app.coleta.diaria --dias 3
```

Gerenciar temas pelo terminal:

```bash
python -m app.alertas.cli cadastrar --email pessoa@example.com --descricao "concursos públicos"
python -m app.alertas.cli listar
python -m app.alertas.cli desativar --id 1
python -m app.alertas.cli gerar
```

Após importar `n8n/fluxo-alertas.json` na interface do n8n, configure apenas a credencial SMTP no nó **Enviar Email SMTP** (o JSON exportado não contém credenciais).
