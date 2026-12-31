-- Migração 008: suporte a vários municípios do Brasil.
-- Cria a tabela de referência de municípios (IBGE) e adiciona uf/fonte em diarios.

CREATE TABLE IF NOT EXISTS municipios (
    codigo_ibge TEXT PRIMARY KEY CHECK (codigo_ibge ~ '^[0-9]{7}$'),
    nome TEXT NOT NULL,
    uf TEXT NOT NULL CHECK (char_length(uf) = 2),
    fonte TEXT,
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_municipios_uf
    ON municipios (uf);

-- Colunas opcionais para não quebrar inserções antigas ou testes que ainda não informam uf/fonte.
ALTER TABLE diarios
    ADD COLUMN IF NOT EXISTS uf TEXT;

ALTER TABLE diarios
    ADD COLUMN IF NOT EXISTS fonte TEXT;

-- Preenche os metadados conhecidos nas linhas já existentes (Maceió / Querido Diário).
UPDATE diarios
SET uf = 'AL'
WHERE uf IS NULL
  AND territorio_id = '2704302';

UPDATE diarios
SET fonte = 'querido_diario'
WHERE fonte IS NULL;

-- Índices para filtrar rapidamente por município, UF e data.
CREATE INDEX IF NOT EXISTS idx_diarios_territorio_data
    ON diarios (territorio_id, data);

CREATE INDEX IF NOT EXISTS idx_diarios_uf_data
    ON diarios (uf, data);

CREATE INDEX IF NOT EXISTS idx_diarios_data
    ON diarios (data);
