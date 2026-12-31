FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.18 /uv /usr/local/bin/uv

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    HF_HOME=/cache/huggingface \
    PATH="/app/.venv/bin:$PATH"

RUN apt-get update \
    && apt-get install -y --no-install-recommends poppler-utils \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /cache/huggingface

# Instala apenas as dependências fixadas no uv.lock para aproveitar o cache do Docker.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Copia somente o código e as migrações necessárias para rodar a API.
COPY app ./app
COPY migracoes ./migracoes

EXPOSE 8000

CMD ["sh", "-c", "python -m app.migrar && exec uvicorn app.api.main:app --host 0.0.0.0 --port 8000"]
