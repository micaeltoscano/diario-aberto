# Diário Aberto: descrição para implementação

O Diário Aberto responde perguntas sobre diários oficiais de municípios brasileiros e sempre mostra a data, a página e o link de onde tirou a resposta. Quando não encontra, diz "não encontrei". Na segunda parte, ele também avisa por e-mail quando sai algo sobre um tema cadastrado.

É um projeto público de portfólio do Micael, estudante de Ciência de Dados e IA que busca estágio. Ele precisa saber explicar cada decisão em entrevista.

## Como trabalhar com o Micael

Estas regras valem mais do que a velocidade:

1. **Implemente uma etapa por vez**, na ordem da seção "Ordem de implementação", e pare no fim de cada uma.
2. **Antes de programar a etapa**, explique em português simples o que ela faz, o que entra, o que sai e o que pode falhar.
3. **Depois**, mostre como rodar, aponte os arquivos principais e peça que ele explique a etapa com as próprias palavras. Só siga quando ele disser que entendeu.
4. **Não acrescente tecnologia** fora desta descrição sem explicar o motivo e receber o ok dele.
5. Se algo aqui se mostrar errado na prática, avise e proponha a mudança em vez de contornar em silêncio.

## O que está decidido e o que não está

| Assunto | Situação |
|---|---|
| Projeto Diário Aberto, com agente, n8n e tecnologias pedidas em vagas | Decidido pelo Micael |
| Entender a arquitetura antes de implementar | Decidido pelo Micael |
| Hospedar em AWS Lambda + Neon grátis | Decidido pelo Micael em 30/12/2026; veja `hospedagem-lambda-neon.md` |
| Primeiro tema: concursos e processos seletivos | Recomendação, falta confirmar |
| Município inicial | Em aberto; João Pessoa é a preferência, se houver dados |
| Modelo de embeddings: EmbeddingGemma 300M | Recomendação |
| LLM: Amazon Nova Lite ou Claude Haiku 5.5 | Em aberto; decidir com as avaliações e os créditos |
| Demais escolhas técnicas deste documento | Ponto de partida, pode mudar com justificativa |

## Escopo

**Primeira versão (parte 1):** um município, um tema, coleta iniciada à mão, uma API que responde perguntas com fonte e um conjunto de avaliação.

**Fora da primeira versão:** n8n, alertas, tela, MCP, login, vários municípios, OCR de diários escaneados e publicação na AWS.

**Regras do produto**

- Toda afirmação da resposta aponta para pelo menos um trecho do diário.
- Sem trecho que sustente a resposta, o sistema diz que não encontrou.
- A resposta não substitui a leitura do diário oficial, e isso aparece para quem usa.

## Arquitetura

O banco fica no centro: a coleta escreve nele, e as perguntas e os alertas leem dele.

```text
A. Coleta     Querido Diário -> texto por página -> trechos -> embeddings -> banco
B. Alertas    trechos novos x temas -> LLM confere e resume -> n8n envia e-mail
C. Perguntas  pessoa -> FastAPI -> agente busca no banco -> LLM responde com fonte
                                      |-> nada útil: tenta outra busca uma vez
                                      |-> falhou de novo: "não encontrei"
```

| Peça | Papel |
|---|---|
| Python e FastAPI | Coleta, regras e API |
| LangGraph | Roteiro do agente: buscar, avaliar, tentar de novo ou desistir |
| PostgreSQL com pgvector | Diários, páginas, trechos, embeddings, temas e alertas |
| EmbeddingGemma 300M | Transforma texto em números que representam o significado |
| LLM | Interpreta a pergunta, escreve a resposta e confere alertas |
| n8n (parte 2) | Agenda a coleta e envia os e-mails; a lógica continua no Python |
| Docker Compose | Sobe tudo com um comando |
| Servidor MCP e tela em TypeScript (parte 4) | Outras formas de usar o mesmo serviço |

O desenho editável está no arquivo `diario-aberto.excalidraw`, que o Micael pode fornecer. Coloque-o em `docs/` no repositório.

## Fonte de dados: API do Querido Diário

- **Base:** `https://api.queridodiario.ok.org.br/`, com documentação em `/docs`.
- **Busca:** `GET /gazettes`.
- **Parâmetros úteis:** `territory_ids` (código IBGE de 7 dígitos), `published_since` e `published_until` (AAAA-MM-DD), `scraped_since`, `querystring`, `excerpt_size`, `number_of_excerpts`, `size`, `offset`, `sort_by` (`relevance`, `descending_date`, `ascending_date`).
- **Resposta:** `total_gazettes` e a lista `gazettes`, com `territory_id`, `territory_name`, `state_code`, `date`, `scraped_at`, `url`, `excerpts` e, quando existem, `edition`, `is_extra_edition` e `txt_url`.
- **Ritmo:** a documentação cita 60 requisições por minuto como referência. Fique bem abaixo disso, com espera e nova tentativa em caso de erro.

Os campos acima vieram da documentação e do código público da API. **Nenhuma chamada real foi testada ao escrever este documento.**

### Etapa 0: conferir antes de construir

1. Consultar João Pessoa (`territory_ids=2507507`) e ver quantos diários existem e a data do mais recente.
2. Se não houver dados atuais, listar municípios com boa cobertura e pedir que o Micael escolha.
3. Abrir cinco diários e conferir se o PDF tem texto selecionável.
4. Conferir se `txt_url` indica o número da página. Se não indicar, extrair o texto do PDF em `url`, página por página, porque a citação depende disso.
5. Contar quantos diários recentes tratam do tema escolhido. Se forem poucos demais para 30 perguntas, trocar o município ou ampliar o período.

Entregue um resumo curto do que encontrou antes de seguir.

## Coleta e preparo do texto

1. Buscar os diários por município e período, percorrendo todas as páginas de resultados.
2. Baixar o PDF e calcular o hash. Se já estiver no banco, pular.
3. Extrair o texto por página. Diário sem texto recebe a situação `sem_texto`, aparece no relatório da coleta e não é ignorado em silêncio.
4. Dividir cada página em trechos de cerca de 1.800 caracteres, com sobreposição de 200, preferindo quebras de parágrafo. Cada trecho guarda a página de origem.
5. Gerar o embedding e gravar.

Rodar a coleta duas vezes para o mesmo período não pode duplicar nada. Se um diário falhar, os outros continuam.

**Cuidados com o EmbeddingGemma**

- Gera 768 números por texto e aceita até 2.048 tokens de entrada.
- Pergunta e documento usam formatos diferentes. Na biblioteca `sentence-transformers`, use `encode_query` para perguntas e `encode_document` para trechos.
- Não funciona em `float16`; use `float32` ou `bfloat16`.
- Para baixar do Hugging Face é preciso entrar na conta e aceitar a licença Gemma. O Micael faz isso.
- Trocar esse modelo obriga a recalcular todos os embeddings. Grave o nome do modelo junto de cada um.

## Banco de dados

| Tabela | Campos principais | Regra |
|---|---|---|
| `diarios` | id, territorio_id, municipio, data, edicao, extra, url, hash, situacao, coletado_em | `hash` único por município e data |
| `paginas` | id, diario_id, numero, texto | (diario_id, numero) único |
| `trechos` | id, pagina_id, ordem, texto, embedding `vector(768)`, modelo_embedding | (pagina_id, ordem) único |
| `consultas` | id, pergunta, resposta, encontrou, modelo, tokens_entrada, tokens_saida, custo, tempo_ms, criado_em | Base do monitoramento |
| `temas` (parte 2) | id, email, descricao, embedding, ativo | Só com consentimento da pessoa |
| `alertas` (parte 2) | id, tema_id, trecho_id, resumo, situacao, enviado_em | (tema_id, trecho_id) único |

Use migrações versionadas. No começo, a busca vetorial exata basta; crie um índice HNSW só se a medição mostrar lentidão.

## Agente de perguntas

1. **Interpretar:** separar o assunto e o período. "Esta semana" vira datas reais no fuso America/Fortaleza.
2. **Buscar:** filtrar por município e data, depois trazer os 5 trechos mais próximos.
3. **Avaliar:** decidir se os trechos ajudam a responder. A nota mínima de semelhança deve ser calibrada com as avaliações, não escolhida no olho.
4. **Tentar de novo:** se não ajudarem, reescrever a busca uma única vez.
5. **Responder ou desistir:** o LLM devolve o texto e os ids dos trechos usados, em formato estruturado.
6. **Conferir:** o código verifica se cada id estava entre os trechos enviados e monta data, página e link a partir do banco. **O LLM nunca escreve o link.** Resposta sem id válido vira "não encontrei".

O texto do diário é dado, não instrução: o prompt deve deixar isso claro e o LLM não recebe ferramentas que alterem algo.

Se a busca por significado falhar com termos exatos, como o número de um edital, teste juntar a busca textual do PostgreSQL. Só adote se as avaliações melhorarem.

## API

| Rota | Parte | O que faz |
|---|---|---|
| `GET /saude` | 1 | Mostra se a API e o banco estão no ar |
| `POST /perguntas` | 1 | Recebe a pergunta e devolve resposta e fontes |
| `POST /interno/coletas` | 2 | Inicia a coleta de um período |
| `GET /interno/alertas/pendentes` | 2 | Lista o que o n8n deve enviar |
| `POST /interno/alertas/{id}/enviado` | 2 | Marca como enviado |

Na parte 1, a coleta roda por um comando no terminal. As rotas internas exigem um token.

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
  ]
}
```

Se o LLM estiver fora do ar, a API devolve um erro claro e, se possível, os trechos encontrados sem resumo.

## Modelos de IA

Coloque o LLM atrás de uma única interface, com o modelo escolhido por variável de ambiente. O resto do código não deve saber qual está em uso.

| Opção | Preço por 1 milhão de tokens (entrada / saída) | Observação |
|---|---|---|
| Amazon Nova Lite, pelo Bedrock | US$ 0,06 / US$ 0,24 | Bom candidato para usar os créditos da AWS, se eles aceitarem o Bedrock |
| Claude Haiku 5.5, pela API da Anthropic | US$ 0,10 / US$ 0,50 | Fora dos créditos da AWS; compra mínima de US$ 5 |

Os preços foram consultados em dezembro de 2026, e o do Nova veio de um site de terceiros. Confira os dois, e em que regiões o Nova Lite está disponível, antes de usar. O Claude pelo Bedrock é cobrado pelo Marketplace da AWS, que os créditos comuns podem não cobrir.

Rode as mesmas 30 perguntas nos dois e publique no README uma tabela com acerto, custo e tempo. Os testes automatizados usam um LLM falso, para não gastar.

## Avaliação

Crie `evals/perguntas.jsonl` com 30 perguntas: 20 com resposta conhecida e 10 sem resposta nos diários coletados. Cada uma guarda a resposta esperada, o diário e a página corretos. O agente pode sugerir perguntas, mas **o Micael confere cada uma no PDF**.

| Medida | O que responde | Meta inicial |
|---|---|---|
| Página certa entre os 5 trechos | A busca funciona? | 16 de 20 |
| Fonte certa na resposta | A citação confere? | 16 de 20 |
| "Não encontrei" quando deve | Ele evita inventar? | 9 de 10 |
| Afirmação sem apoio no trecho | Ele inventou algo? | 0, em revisão manual |
| Custo e tempo por pergunta | Dá para manter no ar? | Só registrar |

As metas são uma proposta. Rode a avaliação sempre que mudar o modelo, o prompt, o tamanho dos trechos ou a busca, e guarde os resultados.

## Alertas com n8n (parte 2)

1. O n8n acorda todo dia às 8h, no fuso America/Fortaleza, e chama a coleta. O período inclui os últimos dias, porque diários podem entrar atrasados.
2. O Python compara os trechos novos com os temas cadastrados.
3. O LLM confere se o trecho trata mesmo do tema e escreve o resumo. "Concurso de fotografia" não deve avisar quem estuda para concurso público.
4. O n8n busca os alertas pendentes, junta os da mesma pessoa em um e-mail e marca como enviados.

A regra única entre tema e trecho evita criar o mesmo alerta duas vezes. Trate também a falha entre enviar o e-mail e marcar como enviado, e explique ao Micael a escolha feita. Exporte o fluxo do n8n como JSON para o repositório, sem credenciais.

Teste só com e-mails do próprio Micael. Antes de abrir para outras pessoas, inclua confirmação de cadastro e link de cancelamento.

## Operação e AWS (parte 3)

- **Desenvolva no computador.** Só publique na AWS quando a parte 1 cumprir as metas.
- **Antes de criar qualquer recurso**, o Micael confere valor, validade e serviços aceitos na página de créditos e cria um alerta no AWS Budgets. Peça o ok dele para tudo que gere custo.
- **Hospedagem:** AWS Lambda para a API e Neon grátis para o PostgreSQL. Veja `hospedagem-lambda-neon.md`, que traz o que já existe na conta, o que adaptar e o que medir.
- **Acesso ao Bedrock:** use uma função do IAM com a permissão mínima, sem chave salva no servidor.
- **Exposição:** só a API fica pública, com HTTPS. Banco e n8n não ficam abertos para a internet.
- **Limites:** número de perguntas por IP e teto diário de gasto com o LLM.
- **Monitoramento:** passos do agente, tempo, tokens, custo e erros de cada pergunta.
- **Fim dos créditos:** deixe um vídeo curto e instruções para rodar localmente, para o portfólio sobreviver ao servidor desligado.

## MCP e tela (parte 4)

- **Servidor MCP** com duas ferramentas de leitura: `buscar_diarios` e `perguntar`. Elas usam o mesmo serviço da API, sem repetir lógica.
- **Tela em TypeScript** com campo de pergunta, resposta e fontes clicáveis. Sem login.

## Segurança e privacidade

- Nenhuma chave no repositório: use `.env`, com um `.env.example` sem valores reais.
- Diários trazem nomes e às vezes CPF. Oculte CPFs nas respostas e nos registros, e não crie busca voltada a pessoas.
- Avise na tela que as perguntas são registradas e apague os registros depois de 30 dias.
- Use só dados públicos ou fictícios. Não reaproveite código, dados ou links de projetos privados do Micael.

## Ordem de implementação

Cada linha é uma parada para o Micael entender e aprovar.

| Etapa | Entrega | Pronta quando |
|---|---|---|
| 0 | Verificação da fonte | Município, período e origem da página definidos |
| 1 | Repositório, Docker Compose e banco | Um comando sobe API e banco, e `/saude` responde |
| 2 | Coleta e texto por página | Rodar duas vezes não duplica; diários sem texto aparecem no relatório |
| 3 | Trechos, embeddings e busca | Uma busca no terminal traz trechos com data e página |
| 4 | 30 perguntas de avaliação | O Micael conferiu todas, e a busca foi medida |
| 5 | Resposta com fonte | `/perguntas` cita fontes válidas ou diz que não encontrou |
| 6 | Agente com LangGraph | A segunda tentativa funciona, e o resultado foi comparado com o da etapa 5 |
| 7 | Comparação de LLMs e README | Tabela publicada; fim da parte 1 |
| 8 | Alertas com n8n | Rodar o fluxo duas vezes no mesmo dia gera um só e-mail |
| 9 | Monitoramento, limites e AWS | Link público no ar com alerta de gastos ativo |
| 10 | MCP e tela | Os dois usam o mesmo serviço da API |

Teste desde a etapa 2, com pytest: divisão em trechos, coleta repetida, conferência das fontes, caso "não encontrei" e LLM fora do ar.

## Estrutura sugerida

```text
diario-aberto/
  app/
    api/         rotas do FastAPI
    coleta/      Querido Diário, PDF e trechos
    busca/       embeddings e consulta ao banco
    agente/      roteiro do LangGraph
    llm/         interface única e um arquivo por provedor
    alertas/     parte 2
  migracoes/
  evals/         perguntas e resultados
  tests/
  n8n/           fluxo exportado, parte 2
  docs/          desenho e decisões
  docker-compose.yml
  .env.example
  README.md
```

## Perguntas para o Micael responder

A pergunta 1 precisa de resposta antes da etapa 0. A 2 pode esperar a etapa 7, e a 3, a etapa 9.

1. O primeiro tema será concursos?
2. Os créditos da AWS aceitam o Bedrock?
3. Quanto há de crédito e quando vence?

Estas são para ele pensar durante a construção, sem que o agente entregue a resposta de imediato:

- Se a busca trouxer o trecho errado, quem percebe?
- O que fazer quando o diário do dia vier como imagem?
- Como provar que a resposta veio do diário?
- O que para de funcionar se o LLM cair?
- Que parte sairia da primeira versão?

## Primeira mensagem sugerida para o agente

> Leia este documento inteiro. Faça só a etapa 0 e me mostre o que encontrou. Não escreva o código das próximas etapas ainda. Explique em português simples e espere meu ok para continuar.

## Fontes

- [API pública do Querido Diário](https://docs.queridodiario.ok.org.br/en/latest/using/public-api.html)
- [EmbeddingGemma 300M](https://huggingface.co/google/embeddinggemma-300m)
- [Preços do Claude](https://platform.claude.com/docs/en/about-claude/pricing)
- [Preços do Amazon Nova, site de terceiros](https://www.cloudroutehq.com/aws-ai/amazon-nova)
- [Créditos da AWS e Claude no Bedrock, site de terceiros](https://agentbuildershq.com/blog/aws-free-credits-claude-bedrock)
- [Preço do t4g.medium, site de terceiros](https://calculator.holori.com/aws/ec2/t4g.medium/us-east-1)
