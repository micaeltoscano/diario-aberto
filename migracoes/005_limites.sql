-- Migração 005 (parte 3): limite de perguntas por IP (salvo só como hash com sal).
-- Nota: a numeração 002 fica vaga e 004 pertence à migração do agente (modo, passos, erro).

CREATE TABLE uso_limite_ip (
    id BIGSERIAL PRIMARY KEY,
    ip_hash TEXT NOT NULL,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Acelera a contagem por IP na janela móvel de 1 hora.
CREATE INDEX idx_uso_limite_ip_hash_criado_em
    ON uso_limite_ip (ip_hash, criado_em);

-- Acelera a remoção periódica de registros antigos.
CREATE INDEX idx_uso_limite_ip_criado_em
    ON uso_limite_ip (criado_em);

-- Acelera a soma do gasto diário com LLM em consultas.
CREATE INDEX idx_consultas_criado_em
    ON consultas (criado_em);
