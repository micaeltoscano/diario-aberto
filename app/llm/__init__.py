"""Fábrica e exportações da camada de LLM."""

from app.config import Configuracoes
from app.llm.anthropic import MODELO_HAIKU_PADRAO, LLMAnthropic
from app.llm.base import LLM, ErroLLM, RespostaLLM
from app.llm.bedrock import MODELO_NOVA_LITE_PADRAO, LLMBedrock
from app.llm.falso import LLMFalso


MODELOS_NOVA_LITE_PRODUCAO = frozenset(
    {
        MODELO_NOVA_LITE_PADRAO,
        "us.amazon.nova-lite-v1:0",
    }
)


def _eh_modelo_nova_lite(modelo: str) -> bool:
    """Confere se o identificador configurado corresponde ao Amazon Nova Lite."""
    return modelo.strip().lower() in MODELOS_NOVA_LITE_PRODUCAO


def criar_llm(config: Configuracoes) -> LLM:
    """Cria o provedor de LLM configurado em LLM_PROVEDOR."""
    ambiente = config.AMBIENTE.strip().lower()
    provedor = config.LLM_PROVEDOR.strip().lower()

    if ambiente == "producao":
        if provedor != "bedrock":
            raise ValueError(
                f"Em AMBIENTE=producao, só LLM_PROVEDOR='bedrock' com Amazon Nova Lite é "
                f"permitido (recebido: {config.LLM_PROVEDOR!r}). "
                "Provedores como 'falso' e 'anthropic' só podem ser usados em desenvolvimento."
            )
        modelo = config.LLM_MODELO.strip() or MODELO_NOVA_LITE_PADRAO
        if not _eh_modelo_nova_lite(modelo):
            permitidos = ", ".join(sorted(MODELOS_NOVA_LITE_PRODUCAO))
            raise ValueError(
                f"Em AMBIENTE=producao, só o modelo Amazon Nova Lite ({permitidos}) é "
                f"permitido (recebido: {modelo!r})."
            )
        return LLMBedrock(
            modelo=modelo,
            regiao=config.AWS_REGION.strip() or None,
        )

    if provedor == "falso":
        return LLMFalso(modelo=config.LLM_MODELO.strip() or "falso")

    if provedor == "bedrock":
        return LLMBedrock(
            modelo=config.LLM_MODELO.strip() or MODELO_NOVA_LITE_PADRAO,
            regiao=config.AWS_REGION.strip() or None,
        )

    if provedor == "anthropic":
        chave = (
            config.anthropic_api_key.get_secret_value()
            if config.anthropic_api_key is not None
            else None
        )
        return LLMAnthropic(
            modelo=config.LLM_MODELO.strip() or MODELO_HAIKU_PADRAO,
            api_key=chave,
        )

    raise ValueError(
        f"Provedor de LLM não suportado: {config.LLM_PROVEDOR!r}. "
        "Use 'falso', 'bedrock' ou 'anthropic'."
    )


__all__ = [
    "LLM",
    "ErroLLM",
    "LLMAnthropic",
    "LLMBedrock",
    "LLMFalso",
    "MODELOS_NOVA_LITE_PRODUCAO",
    "MODELO_HAIKU_PADRAO",
    "MODELO_NOVA_LITE_PADRAO",
    "RespostaLLM",
    "criar_llm",
]
