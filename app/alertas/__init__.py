"""Módulo de temas e geração de alertas para o fluxo com n8n."""

from app.alertas.gerar import (
    AlertaPendente,
    ConferenciaAlertaLLM,
    RelatorioAlertas,
    gerar_alertas,
    listar_alertas_pendentes,
    marcar_alerta_enviado,
)
from app.alertas.temas import (
    Tema,
    cadastrar_tema,
    desativar_tema,
    garantir_embeddings_temas,
    listar_temas,
)

__all__ = [
    "AlertaPendente",
    "ConferenciaAlertaLLM",
    "RelatorioAlertas",
    "Tema",
    "cadastrar_tema",
    "desativar_tema",
    "garantir_embeddings_temas",
    "gerar_alertas",
    "listar_alertas_pendentes",
    "listar_temas",
    "marcar_alerta_enviado",
]
