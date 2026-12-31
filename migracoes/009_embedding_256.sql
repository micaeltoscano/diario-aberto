-- Migração 009: coluna compacta halfvec(256) (Matryoshka do EmbeddingGemma).
-- Mantém a coluna embedding vector(768) por enquanto para comparação e rollback seguro.
-- Índice vetorial só entra se a medição mostrar lentidão.

ALTER TABLE trechos
    ADD COLUMN IF NOT EXISTS embedding_256 halfvec(256);
