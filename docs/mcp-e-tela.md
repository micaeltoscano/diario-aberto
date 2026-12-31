# Servidor MCP e tela web

Este guia mostra como rodar a interface web em TypeScript e como conectar o servidor MCP (somente leitura) a um cliente compatível.

## Tela web (`web/`)

Interface "A página voa" em TypeScript + Vite (sem framework e sem biblioteca de animação), sem login, usando a fonte `Schibsted Grotesk Variable` servida pelo próprio site (`@fontsource-variable/schibsted-grotesk`). Voltada a municípios de todo o Brasil, inclui campo de pergunta com exemplos de municípios com dados no banco local, validação local, proteção contra envio duplo, estados de busca/resposta/vazio/erro (422, 429 com contagem de `Retry-After`, 503 e falha de rede), pilha de fontes com até 3 folhas visíveis e links `http(s)` seguros, aviso de retenção de 30 dias e de que a resposta não substitui a leitura do diário oficial (usando só dados públicos de diários oficiais). No estado vazio (`encontrou=false`), se a API devolver `resposta` não vazia (como o aviso de município sem diários incluído na fila de pedidos), a tela exibe esse texto via `textContent` mantendo o título "Não encontrei isso nos diários"; se vier vazia, mantém "Tente com outras palavras ou outro período.".

### Publicação no GitHub Pages

A tela estática é preparada para o endereço fixo `https://micaeltoscano.github.io/diario-aberto`, separada da API (FastAPI, planejada para Lambda). No build de produção o Vite usa `base: '/diario-aberto/'` (em desenvolvimento continua em `/`, e no Docker local o `Dockerfile` passa `VITE_BASE=/` para servir na raiz de `http://127.0.0.1:8080`).

As variáveis públicas ficam em `web/.env.production` (lidas em um único módulo, `web/src/config.ts`). **Nunca coloque segredos nelas**, porque tudo com prefixo `VITE_` entra no bundle público:

| Variável | Uso | Valor padrão |
|---|---|---|
| `VITE_API_URL` | Endereço base da API (sem barra no final). Vazio em dev = mesmo domínio (proxy do Vite/nginx). | `https://SUBSTITUIR-PELA-URL-DA-API` |
| `VITE_VIDEO_URL` | URL pública (`http`/`https`) de vídeo ou embed para o modo de reserva. Vazio = exibe "Vídeo em breve". | *(vazio)* |
| `VITE_CODIGO_URL` | Link público "Ver o código" exibido no modo de reserva. | `https://github.com/micaeltoscano/diario-aberto` |

#### Como trocar o endereço da API

1. Opção 1 (no repositório): edite `VITE_API_URL` em `web/.env.production` e faça push na `main`.
2. Opção 2 (no GitHub): cadastre `VITE_API_URL` (e, se quiser, `VITE_VIDEO_URL`) em *Settings → Secrets and variables → Actions → Variables*. O workflow `.github/workflows/pages.yml` usa esses valores no build quando preenchidos e mantém `web/.env.production` como padrão.

O build gera automaticamente `<meta http-equiv="Content-Security-Policy">` no `dist/index.html` com `default-src 'self'`, `connect-src 'self' <origem de VITE_API_URL>`, `img-src 'self' data:` e `frame-src`/`media-src` apenas quando `VITE_VIDEO_URL` está preenchida. O `web/nginx.conf` continua valendo para execução local.

#### Aviso de servidor acordando e modo de reserva

- Ao abrir a página, ela faz `GET {VITE_API_URL}/saude` em segundo plano. Se passar de **2 s**, mostra `Acordando o servidor…` no espaço de status sem bloquear a digitação nem o envio.
- Se `/saude` falhar ou passar de **20 s**, ou se uma pergunta retornar **503** ou erro de rede, a tela entra no **modo de reserva**: mantém o campo de pergunta com o texto digitado, mostra o aviso `"A demonstração ao vivo está indisponível agora"`, exibe 4 exemplos reais gravados de `web/public/exemplos.json` (abrem a mesma pilha de folhas e grifo sem chamar a API, marcados como exemplo gravado/provisório), espaço de vídeo (`Vídeo em breve` ou vídeo/iframe responsivo) e o link `"Ver o código"`.

O workflow `.github/workflows/pages.yml` faz o build em `web/` e publica `web/dist` usando as actions oficiais do GitHub Pages (`configure-pages`, `upload-pages-artifact` e `deploy-pages`), em push na `main` alterando `web/**` ou o próprio workflow, e também por disparo manual (`workflow_dispatch`).

### Como rodar em desenvolvimento

Com o banco e a API no ar em `http://127.0.0.1:8000`:

```bash
cd web
npm install
npm run dev
```

O Vite abre a tela em `http://127.0.0.1:5173` e repassa automaticamente `/perguntas` e `/saude` para a API local.

### Como rodar com Docker Compose

Na raiz do repositório:

```bash
docker compose -f docker-compose.yml -f docker-compose.web.yml up -d --build
```

A tela fica acessível apenas em `http://127.0.0.1:8080`. O nginx interno:

- serve os arquivos estáticos compilados (incluindo os `.woff2` da fonte sob `default-src 'self'`);
- repassa somente `POST /perguntas` (`proxy_read_timeout 75s`, preservando `Retry-After`) e `GET /saude` para o serviço `api`, enviando o IP do cliente em `X-Forwarded-For`;
- responde `404` para `/interno` e qualquer rota desconhecida.

Para subir apenas o serviço `web` sem tocar em `api` e `banco`:

```bash
docker compose -f docker-compose.yml -f docker-compose.web.yml up -d --build --no-deps web
```

### Comandos úteis

```bash
cd web
npm run typecheck   # checagem TypeScript
npm run build       # checagem + build de produção em dist/
npm test            # testes com Vitest
```

## Servidor MCP (`app/mcp/`)

Servidor MCP com transporte `stdio` (SDK oficial `mcp` em Python) e duas ferramentas somente leitura:

- `buscar_diarios(pergunta, data_inicio?, data_fim?, limite?)`: reutiliza `app.busca.buscar`, aceita datas no formato `AAAA-MM-DD`, oculta CPFs nos trechos e retorna aviso.
- `perguntar(pergunta)`: reutiliza o mesmo serviço de `POST /perguntas` (`app.agente.responder`, usando o modo definido em `AGENTE_MODO` — padrão `"grafo"`, aceita `"simples"`), devolvendo resposta, fontes verificadas e aviso.

### Como ligar a um cliente MCP

Configure o cliente para iniciar o servidor por `stdio` a partir da raiz do projeto, apontando para o Python do `.venv` (sem gravar segredos no repositório):

```json
{
  "mcpServers": {
    "diario-aberto": {
      "command": "/caminho/para/diario-aberto/.venv/bin/python",
      "args": ["-m", "app.mcp"],
      "cwd": "/caminho/para/diario-aberto",
      "env": {
        "DATABASE_URL": "postgresql://diario:diario@127.0.0.1:5432/diario_aberto",
        "LLM_PROVEDOR": "falso"
      }
    }
  }
}
```

Use sempre `python -m app.mcp` (ou `python -m app.mcp.servidor`) a partir da raiz do projeto para evitar que `app/mcp/` sombreie o pacote `mcp` instalado. Em uso com Bedrock, defina `LLM_PROVEDOR`, `LLM_MODELO` e credenciais apenas no ambiente local do cliente (ou no `.env`).

### Como testar o MCP

```bash
TEST_DATABASE_URL="postgresql://diario:diario@127.0.0.1:5432/diario_aberto_teste_d" \
  uv run pytest -v tests/test_mcp.py
```
