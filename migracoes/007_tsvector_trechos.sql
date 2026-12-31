-- Migração 007: coluna gerada armazenada para busca textual rápida (evita recomputar to_tsvector em ts_rank).
-- Substitui o índice GIN de expressão da migração 006 por um índice GIN direto na coluna texto_tsv.

ALTER TABLE trechos
    ADD COLUMN IF NOT EXISTS texto_tsv tsvector
        GENERATED ALWAYS AS (to_tsvector('portuguese', texto)) STORED;

CREATE INDEX IF NOT EXISTS idx_trechos_texto_tsv_col
    ON trechos
    USING gin (texto_tsv);

DROP INDEX IF EXISTS idx_trechos_texto_tsv;
