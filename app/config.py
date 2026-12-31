"""Configurações da aplicação carregadas de variáveis de ambiente ou do arquivo .env."""

from decimal import Decimal
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Configuracoes(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    DATABASE_URL: str = "postgresql://diario:diario@127.0.0.1:5432/diario_aberto"
    # O host api.queridodiario.ok.org.br falha na validação TLS; use .org.br.
    QUERIDO_DIARIO_URL: str = "https://api.queridodiario.org.br"
    TERRITORIO_ID: str = "2704302"
    MUNICIPIO: str = "Maceió"
    TEMA: str = "concursos"
    # Ambiente de execução: "desenvolvimento" (padrão) ou "producao".
    # Em produção, a aplicação só aceita LLM_PROVEDOR=bedrock com Amazon Nova Lite.
    AMBIENTE: Literal["desenvolvimento", "producao"] = "desenvolvimento"
    LLM_PROVEDOR: str = "falso"
    LLM_MODELO: str = ""
    # Região opcional da AWS; vazio deixa o boto3 usar a cadeia padrão de configuração.
    AWS_REGION: str = ""
    # Chave opcional da API da Anthropic (só usada quando LLM_PROVEDOR=anthropic).
    anthropic_api_key: SecretStr | None = None
    # Token opcional de leitura do Hugging Face para baixar modelos com licença restrita.
    hf_token: SecretStr | None = None
    # Credenciais opcionais do INLABS (Diário Oficial da União); nunca registrar em log.
    inlabs_email: SecretStr | None = None
    inlabs_senha: SecretStr | None = None
    # Token obrigatório para as rotas /interno/*; vazio mantém essas rotas fechadas (503).
    token_interno: SecretStr | None = None
    # Limiar calibrado em 256d nas mesmas 30 perguntas (sugerido: 0.6329);
    # risco de superajuste: revisar quando houver perguntas de outras cidades.
    LIMIAR_SIMILARIDADE: float = 0.63
    ALERTAS_LIMIAR_SIMILARIDADE: float = 0.5
    TAMANHO_MAX_PERGUNTA: int = 1000
    DIAS_RETENCAO_CONSULTAS: int = 30
    JANELA_DIAS: int = Field(default=90, ge=1)
    # Roteiro do agente em POST /perguntas: "grafo" (padrão) ou "simples".
    AGENTE_MODO: Literal["grafo", "simples"] = "grafo"
    # Quantos trechos a busca devolve para o agente (antes de filtrar pela nota mínima).
    TRECHOS_PARA_LLM: int = Field(default=8, ge=1)
    # Modo de busca no banco: "hibrida" (padrão, vetorial + textual com RRF) ou "vetorial".
    BUSCA_MODO: Literal["vetorial", "hibrida"] = "hibrida"
    # Dimensão dos embeddings: apenas 256 em halfvec(256) (Matryoshka; a coluna legada
    # de 768 dimensões foi removida na migração 011 para caber no plano grátis do Neon).
    EMBEDDING_DIMENSOES: Literal[256] = 256
    # Limites de proteção contra abuso e gasto excessivo em produção.
    LIMITE_PERGUNTAS_POR_IP_HORA: int = Field(default=10, ge=0)
    TETO_DIARIO_LLM_USD: Decimal = Field(default=Decimal("0.50"), ge=Decimal("0"))
    # Sal secreto para calcular hash HMAC do IP (nunca salvamos o IP puro no banco).
    sal_ip: SecretStr | None = None
    # Só confie em X-Forwarded-For quando a API estiver atrás de um proxy reverso nosso.
    CONFIAR_PROXY: bool = False
    # Origens permitidas no CORS (lista separada por vírgula; sem barra no final).
    # Libera somente GET /saude e POST /perguntas; rotas /interno/* ficam sem CORS.
    CORS_ORIGENS: str = (
        "https://micaeltoscano.github.io,http://localhost:5173,http://127.0.0.1:5173"
    )

    @field_validator("AMBIENTE", "AGENTE_MODO", "BUSCA_MODO", mode="before")
    @classmethod
    def _normalizar_opcao_texto(cls, valor: object) -> object:
        if isinstance(valor, str):
            return valor.strip().lower()
        return valor

    @field_validator("EMBEDDING_DIMENSOES", mode="before")
    @classmethod
    def _normalizar_embedding_dimensoes(cls, valor: object) -> object:
        if isinstance(valor, str):
            limpo = valor.strip()
            if limpo.lstrip("-").isdigit():
                valor = int(limpo)
        if valor == 768:
            raise ValueError(
                "EMBEDDING_DIMENSOES=768 não é mais suportado: a coluna embedding (768d) "
                "foi removida na migração 011 para economizar espaço; use 256."
            )
        return valor

    @field_validator(
        "hf_token",
        "token_interno",
        "sal_ip",
        "anthropic_api_key",
        "inlabs_email",
        "inlabs_senha",
        mode="before",
    )
    @classmethod
    def _normalizar_token_opcional(cls, valor: object) -> object:
        if isinstance(valor, str):
            limpo = valor.strip()
            return limpo or None
        if isinstance(valor, SecretStr):
            return valor if valor.get_secret_value().strip() else None
        return valor


def carregar_configuracoes() -> Configuracoes:
    """Lê as configurações atuais do ambiente (e do .env, se existir)."""
    return Configuracoes()
