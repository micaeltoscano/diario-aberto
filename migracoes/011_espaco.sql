-- Migração 011: redução de espaço para caber no plano gratuito do Neon (1 GB).
-- 1. Troca a coluna gerada armazenada trechos.texto_tsv por índice GIN de expressão.
-- 2. Remove paginas.texto (o texto fica apenas nos trechos e é reconstruído por ordem).
-- 3. Remove a coluna legada trechos.embedding vector(768) (fica apenas embedding_256 halfvec(256)).
-- 4. Cria índice HNSW em trechos.embedding_256 (halfvec_cosine_ops) para acelerar a busca vetorial.
-- Idempotente: pode ser executada mais de uma vez sem erro.

-- 1) Substitui coluna gerada texto_tsv por índice GIN de expressão.
DROP INDEX IF EXISTS idx_trechos_texto_tsv_col;

ALTER TABLE trechos
    DROP COLUMN IF EXISTS texto_tsv;

CREATE INDEX IF NOT EXISTS idx_trechos_texto_tsv
    ON trechos
    USING gin (to_tsvector('portuguese', texto));

-- 2) Remove texto duplicado de paginas (fica somente em trechos.texto).
ALTER TABLE paginas
    DROP COLUMN IF EXISTS texto;

-- 3) Remove coluna legada de 768 dimensões.
ALTER TABLE trechos
    DROP COLUMN IF EXISTS embedding;

-- 4) Índice HNSW sobre embedding_256 (combina com operador <=> de distância de cosseno).
CREATE INDEX IF NOT EXISTS idx_trechos_embedding_256_hnsw
    ON trechos
    USING hnsw (embedding_256 halfvec_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- 5) Migra temas.embedding de vector(768) para halfvec(256) (Matryoshka + L2), de forma idempotente.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'temas'
          AND column_name = 'embedding'
          AND udt_name = 'vector'
    ) THEN
        ALTER TABLE temas
            ALTER COLUMN embedding TYPE halfvec(256)
            USING CASE
                WHEN embedding IS NULL THEN NULL
                ELSE l2_normalize(subvector(embedding, 1, 256))::halfvec(256)
            END;
    END IF;
END
$$;
