-- Migração 004 (etapa 6): colunas de observabilidade do agente na tabela consultas.

ALTER TABLE consultas
    ADD COLUMN IF NOT EXISTS modo TEXT,
    ADD COLUMN IF NOT EXISTS passos JSONB,
    ADD COLUMN IF NOT EXISTS erro TEXT;
