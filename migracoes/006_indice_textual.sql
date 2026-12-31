-- Migração 006: índice GIN de expressão para acelerar a busca textual (modo híbrido).
-- Usa exatamente a mesma expressão de app/busca/buscar.py: to_tsvector('portuguese', texto).

CREATE INDEX IF NOT EXISTS idx_trechos_texto_tsv
    ON trechos
    USING gin (to_tsvector('portuguese', texto));
