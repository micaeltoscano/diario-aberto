-- Migração 010: fila de pedidos de municípios ainda sem diários no banco.
-- Não grava IP nem o texto da pergunta; guarda apenas o código IBGE e contadores agregados.

CREATE TABLE IF NOT EXISTS pedidos_municipio (
    territorio_id TEXT PRIMARY KEY REFERENCES municipios (codigo_ibge),
    pedidos INTEGER NOT NULL DEFAULT 1 CHECK (pedidos >= 1),
    primeiro_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ultimo_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    atendido_em TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_pedidos_municipio_pendentes
    ON pedidos_municipio (pedidos DESC, primeiro_em ASC)
    WHERE atendido_em IS NULL;
