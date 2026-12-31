"""Servidor MCP (somente leitura) do Diário Aberto."""

from app.mcp.servidor import criar_servidor_mcp, executar_stdio

__all__ = ["criar_servidor_mcp", "executar_stdio"]
