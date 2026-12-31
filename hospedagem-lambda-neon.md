# Diário Aberto: hospedagem em Lambda + Neon

Decisão do Micael em 30/12/2026. Este arquivo substitui, em `docs/aws.md` e na descrição do projeto, tudo o que fala de EC2, Elastic IP, security group, Caddy e `docker-compose.producao.yml`.

## Por que mudou

O objetivo é portfólio: ficar no ar bastante tempo gastando pouco. Um servidor ligado o dia todo gastaria os US$ 100 de crédito em poucos meses. O Lambda só cobra enquanto responde.

| Antes | Agora |
|---|---|
| EC2 `t4g.medium` | AWS Lambda com imagem de contêiner |
| PostgreSQL no servidor | Neon, plano gratuito, com pgvector |
| Caddy, domínio e IP fixo | URL do próprio Lambda, já com HTTPS |
| Firewall | Não se aplica |
| n8n no servidor | n8n no computador do Micael, para demonstração |

O desenvolvimento local continua igual, com Docker Compose.

## O que já existe na conta AWS

- **Região:** `us-east-1`.
- **Crédito:** US$ 100, sem uso, vence em 12/09/2027. A lista de serviços aceitos inclui o Bedrock, e a AWS diz que o crédito cobre o Lambda acima da cota grátis.
- **Alerta:** orçamento `diario-aberto-mensal`, US$ 5 por mês, e-mail em 50%, 80% e 100%. Conta o gasto antes dos créditos.
- **Modelo:** `amazon.nova-lite-v1:0` liberado.
- **Função IAM:** `diario-aberto-lambda`. O Lambda pode assumir essa função, que só permite chamar o Nova Lite em `us-east-1` e gravar registros no CloudWatch. Não crie chave de acesso.
- **Limite da conta:** 10 execuções do Lambda ao mesmo tempo.

Não existe função Lambda, repositório de imagens nem banco ainda.

## Regra de prazo

O plano gratuito da AWS acaba em **12/03/2027**. Sem mudar para o plano pago, a conta fecha e o site cai. No plano pago, o crédito restante continua valendo até vencer, mas o que passar dele é cobrado. Só o Micael decide e faz essa mudança.

## O que adaptar no código

1. **Banco por variável de ambiente.** A mesma `DATABASE_URL` serve para o Postgres local e para o Neon. No Neon, use SSL e a conexão com pool.
2. **Imagem do Lambda.** Um Dockerfile próprio para produção, só com a API. O [Lambda Web Adapter](https://aws.github.io/aws-lambda-web-adapter/examples/fastapi.html) roda o FastAPI sem reescrever as rotas.
3. **Modelo de busca dentro da imagem.** O EmbeddingGemma vai junto na imagem, para não baixar nada ao iniciar. Use PyTorch só para CPU. O token do Hugging Face serve só na montagem e não pode ficar gravado na imagem.
4. **Coleta fora do Lambda.** A coleta e a indexação rodam no computador do Micael e gravam no Neon. O Lambda só responde perguntas.
5. **Limites no banco.** O teto diário de gasto e o limite por IP precisam ficar no Postgres. A memória do Lambda some entre execuções e não é dividida entre elas.
6. **Pico de acessos.** O limite de 10 execuções da conta já segura o gasto. Se a AWS aumentar esse limite, defina um menor só para esta função.

## O que medir antes de publicar

O maior risco é a **primeira pergunta depois de um tempo parado**, quando o Lambda precisa abrir o modelo.

- A inicialização tem [10 segundos](https://docs.aws.amazon.com/lambda/latest/dg/lambda-runtime-environment.html); se passar, o Lambda recomeça dentro da primeira chamada. Defina um tempo limite folgado.
- Contas novas têm [limite de memória reduzido](https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html). Meça no computador quanto o modelo usa antes de montar a imagem.
- Registre tempo da primeira pergunta, tempo das seguintes e memória máxima.

**Se ficar lento ou não couber**, mostre os números ao Micael antes de mudar. Saídas possíveis: uma versão mais leve do mesmo modelo, ou um modelo de embeddings do Bedrock. Trocar de modelo obriga a refazer todos os embeddings e a avaliação, e o do Bedrock exige ampliar a função IAM.

## Custos esperados

- **Lambda:** [1 milhão de chamadas e 400 mil GB-segundo por mês](https://aws.amazon.com/free/compute/) grátis. Com 3 GB de memória e 10 segundos por pergunta, isso dá cerca de 13 mil perguntas por mês.
- **Neon grátis:** [1 GB por projeto](https://neon.com/pricing), sem cartão. O banco dorme após 5 minutos e acorda sozinho.
- **Imagem no ECR:** cerca de [US$ 0,10 por GB ao mês](https://aws.amazon.com/ecr/pricing/), sai do crédito.
- **Nova Lite:** pago por uso, com o teto diário do projeto.

## Ordem

1. Terminar a parte 1 no computador e cumprir as metas de avaliação.
2. O Micael cria a conta no Neon e guarda a `DATABASE_URL` no `.env`, fora do repositório.
3. Rodar as migrações e a coleta apontando para o Neon.
4. Montar a imagem e medir memória e tempo.
5. Com o ok do Micael, criar o repositório de imagens, a função e a URL pública.
6. Conferir limites, alerta e registros, e só então divulgar o link.

Explique cada passo ao Micael antes de fazer, como manda a descrição do projeto.
