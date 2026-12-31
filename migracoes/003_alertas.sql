-- Migração 003 (parte 2): tabelas de temas, alertas e controle de execuções de coleta.

CREATE TABLE temas (
    id BIGSERIAL PRIMARY KEY,
    email TEXT NOT NULL CHECK (btrim(email) <> ''),
    descricao TEXT NOT NULL CHECK (btrim(descricao) <> ''),
    embedding vector(768),
    modelo_embedding TEXT,
    ativo BOOLEAN NOT NULL DEFAULT TRUE,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    desativado_em TIMESTAMPTZ
);

-- Evita cadastrar o mesmo tema ativo duas vezes para o mesmo e-mail,
-- mas permite recadastrar depois de desativado.
CREATE UNIQUE INDEX uq_temas_email_descricao_ativo
    ON temas (lower(btrim(email)), lower(btrim(descricao)))
    WHERE ativo;

CREATE TABLE alertas (
    id BIGSERIAL PRIMARY KEY,
    tema_id BIGINT NOT NULL REFERENCES temas (id) ON DELETE CASCADE,
    trecho_id BIGINT NOT NULL REFERENCES trechos (id) ON DELETE CASCADE,
    resumo TEXT NOT NULL DEFAULT '',
    similaridade DOUBLE PRECISION,
    situacao TEXT NOT NULL DEFAULT 'pendente'
        CHECK (situacao IN ('pendente', 'enviado', 'descartado')),
    modelo_llm TEXT,
    criado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    enviado_em TIMESTAMPTZ,
    CONSTRAINT uq_alertas_tema_trecho UNIQUE (tema_id, trecho_id)
);

-- Facilita a listagem rápida dos alertas que ainda precisam ser enviados pelo n8n.
CREATE INDEX idx_alertas_pendentes
    ON alertas (id)
    WHERE situacao = 'pendente';

-- Acompanha execuções assíncronas de POST /interno/coletas.
CREATE TABLE execucoes_coleta (
    id BIGSERIAL PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'em_andamento'
        CHECK (status IN ('em_andamento', 'concluida', 'erro')),
    data_inicio DATE NOT NULL,
    data_fim DATE NOT NULL,
    busca TEXT,
    relatorio JSONB,
    erro TEXT,
    iniciado_em TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finalizado_em TIMESTAMPTZ
);
