"""Testes da rota GET /saude."""

import socket

import pytest
from fastapi.testclient import TestClient

from app.api.main import app
from app.migrar import aplicar_migracoes


def _porta_fechada() -> int:
    """Reserva e libera uma porta local para simular banco fora do ar sem demora."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_saude_retorna_200_quando_banco_disponivel(
    url_banco_teste: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aplicar_migracoes(url_banco_teste)
    monkeypatch.setenv("DATABASE_URL", url_banco_teste)
    cliente = TestClient(app)

    resposta = cliente.get("/saude")

    assert resposta.status_code == 200
    assert resposta.json() == {"status": "ok", "banco": "ok"}


def test_saude_retorna_503_quando_banco_indisponivel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    porta = _porta_fechada()
    monkeypatch.setenv(
        "DATABASE_URL",
        f"postgresql://usuario_teste:segredo_teste@127.0.0.1:{porta}/banco_inexistente",
    )
    cliente = TestClient(app)

    resposta = cliente.get("/saude")

    assert resposta.status_code == 503
    assert resposta.json() == {"status": "erro", "banco": "indisponivel"}
    # Garante que credenciais nunca vazem na resposta de erro.
    assert "segredo_teste" not in resposta.text
