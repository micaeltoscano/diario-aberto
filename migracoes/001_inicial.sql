-- Migração inicial (parte 1): extensão pgvector e tabelas essenciais.
-- Tabelas da parte 2 (temas e alertas) ficam para uma migração futura.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE diarios (
    id BIGSERIAL PRIMARY KEY,
    territorio_id TEXT NOT NULL,
    municipio TEXT NOT NULL,
    data DATE NOT NULL,
    edicao TEXT,
    extra BOOLEAN NOT NULL DEFAULT FALSE,
    url TEXT NOT NULL,
    hash TEXT NOT NULL,
    situacao TEXT NOT NULL DEFAULT 'pendente',
    coletado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- Usa territorio_id (código IBGE) para identificar o município sem ambiguidade de acentuação.
    CONSTRAINT uq_diarios_municipio_data_hash UNIQUE (territorio_id, data, hash)
);

CREATE TABLE paginas (
    id BIGSERIAL PRIMARY KEY,
    diario_id BIGINT NOT NULL REFERENCES diarios (id) ON DELETE CASCADE,
    numero INTEGER NOT NULL CHECK (numero > 0),
    texto TEXT NOT NULL,
    CONSTRAINT uq_paginas_diario_numero UNIQUE (diario_id, numero)
);

CREATE TABLE trechos (
    id BIGSERIAL PRIMARY KEY,
    pagina_id BIGINT NOT NULL REFERENCES paginas (id) ON DELETE CASCADE,
    ordem INTEGER NOT NULL CHECK (ordem >= 0),
    texto TEXT NOT NULL,
    -- EmbeddingGemma 300M gera 768 dimensões. Índice HNSW só entra se a medição exigir.
    embedding vector(768),
    modelo_embedding TEXT,
    CONSTRAINT uq_trechos_pagina_ordem UNIQUE (pagina_id, ordem)
);

CREATE TABLE consultas (
    id BIGSERIAL PRIMARY KEY,
    pergunta TEXT NOT NULL,
    resposta TEXT,
    encontrou BOOLEAN NOT NULL,
    modelo TEXT,
    tokens_entrada INTEGER,
    tokens_saida INTEGER,
    custo NUMERIC(12, 6),
    tempo_ms INTEGER,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
