"""Cliente isolado da API pública do Querido Diário.

Outras fontes de diários oficiais poderão ser adicionadas em módulos separados
no futuro, sem misturar regras HTTP aqui.
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
import time
from typing import Any

import httpx

URL_BASE_PADRAO = "https://api.queridodiario.org.br"
USER_AGENT_PADRAO = "DiarioAberto/0.1 (projeto educacional de consulta a diarios oficiais)"
MAX_REQUISICOES_POR_MINUTO_PADRAO = 30
TIMEOUT_SEGUNDOS_PADRAO = 60.0
MAX_TENTATIVAS_PADRAO = 3
ESPERA_BASE_SEGUNDOS_PADRAO = 2.0
STATUS_RETENTAVEIS = frozenset({429, 500, 502, 503, 504, 520, 521, 522, 523, 524})


class ErroFonte(RuntimeError):
    """Erro ao consultar a fonte de diários oficiais."""


@dataclass(frozen=True)
class DiarioEncontrado:
    """Metadados mínimos de um diário retornados pela fonte."""

    territorio_id: str
    municipio: str
    data: date
    edicao: str | None
    extra: bool
    url: str
    uf: str = ""


class ClienteQueridoDiario:
    """Consulta a rota GET /gazettes com paginação, limite de ritmo e retentativas."""

    def __init__(
        self,
        url_base: str = URL_BASE_PADRAO,
        *,
        max_requisicoes_por_minuto: int = MAX_REQUISICOES_POR_MINUTO_PADRAO,
        timeout_segundos: float = TIMEOUT_SEGUNDOS_PADRAO,
        max_tentativas: int = MAX_TENTATIVAS_PADRAO,
        espera_base_segundos: float = ESPERA_BASE_SEGUNDOS_PADRAO,
        cliente_http: httpx.Client | None = None,
        dormir: Callable[[float], None] = time.sleep,
        relogio: Callable[[], float] = time.monotonic,
    ) -> None:
        if max_requisicoes_por_minuto <= 0:
            raise ValueError("max_requisicoes_por_minuto deve ser maior que zero.")
        if timeout_segundos <= 0:
            raise ValueError("timeout_segundos deve ser maior que zero.")
        if max_tentativas <= 0:
            raise ValueError("max_tentativas deve ser maior que zero.")
        if espera_base_segundos < 0:
            raise ValueError("espera_base_segundos não pode ser negativo.")

        self.url_base = url_base.rstrip("/")
        self.intervalo_minimo = 60.0 / max_requisicoes_por_minuto
        self.timeout_segundos = timeout_segundos
        self.max_tentativas = max_tentativas
        self.espera_base_segundos = espera_base_segundos
        self._dormir = dormir
        self._relogio = relogio
        self._ultima_requisicao: float | None = None

        self._cliente_proprio = cliente_http is None
        self._cliente = cliente_http or httpx.Client(
            timeout=timeout_segundos,
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT_PADRAO},
        )

    def __enter__(self) -> "ClienteQueridoDiario":
        return self

    def __exit__(self, *_args: object) -> None:
        self.fechar()

    def fechar(self) -> None:
        """Fecha o cliente HTTP apenas se ele foi criado por esta instância."""
        if self._cliente_proprio:
            self._cliente.close()

    def _respeitar_limite_ritmo(self) -> None:
        """Garante espaçamento mínimo entre requisições (máximo 30 req/min por padrão)."""
        agora = self._relogio()
        if self._ultima_requisicao is not None:
            decorrido = agora - self._ultima_requisicao
            falta = self.intervalo_minimo - decorrido
            if falta > 0:
                self._dormir(falta)
        self._ultima_requisicao = self._relogio()

    def _tempo_espera_retentativa(
        self,
        tentativa: int,
        resposta: httpx.Response | None = None,
    ) -> float:
        espera = self.espera_base_segundos * (2**tentativa)
        if resposta is not None and resposta.status_code == 429:
            retry_after = resposta.headers.get("Retry-After")
            if retry_after:
                try:
                    return max(espera, float(retry_after))
                except ValueError:
                    pass
        return espera

    def _buscar_pagina(self, parametros: dict[str, str | int]) -> dict[str, Any]:
        url = f"{self.url_base}/gazettes"
        ultimo_erro: str = "erro desconhecido"

        for tentativa in range(self.max_tentativas):
            self._respeitar_limite_ritmo()
            resposta: httpx.Response | None = None
            try:
                resposta = self._cliente.get(
                    url,
                    params=parametros,
                    timeout=self.timeout_segundos,
                )
            except (httpx.TimeoutException, httpx.TransportError) as erro:
                ultimo_erro = f"{type(erro).__name__}: {erro}"
                if tentativa + 1 < self.max_tentativas:
                    self._dormir(self._tempo_espera_retentativa(tentativa))
                    continue
                raise ErroFonte(
                    f"Falha ao consultar {url} após {self.max_tentativas} tentativa(s): "
                    f"{ultimo_erro}"
                ) from erro

            if resposta.status_code in STATUS_RETENTAVEIS:
                ultimo_erro = f"HTTP {resposta.status_code}"
                if tentativa + 1 < self.max_tentativas:
                    self._dormir(self._tempo_espera_retentativa(tentativa, resposta))
                    continue
                raise ErroFonte(
                    f"Falha ao consultar {url} após {self.max_tentativas} tentativa(s): "
                    f"{ultimo_erro}"
                )

            if resposta.status_code >= 400:
                raise ErroFonte(
                    f"Erro não recuperável ao consultar {url}: HTTP {resposta.status_code}"
                )

            try:
                dados = resposta.json()
            except ValueError as erro:
                raise ErroFonte(f"Resposta JSON inválida de {url}.") from erro

            if not isinstance(dados, dict):
                raise ErroFonte(f"Formato inesperado na resposta de {url}.")
            return dados

        raise ErroFonte(f"Falha ao consultar {url}: {ultimo_erro}")

    @staticmethod
    def _converter_item(item: dict[str, Any]) -> DiarioEncontrado:
        edicao_bruta = item.get("edition")
        edicao = str(edicao_bruta) if edicao_bruta is not None else None
        url = str(item.get("url") or "").strip()
        if not url:
            raise ErroFonte(f"Diário sem URL na resposta da API: {item!r}")

        uf = str(item.get("state_code") or "").strip().upper()
        return DiarioEncontrado(
            territorio_id=str(item["territory_id"]),
            municipio=str(item["territory_name"]),
            data=date.fromisoformat(str(item["date"])),
            edicao=edicao,
            extra=bool(item.get("is_extra_edition") or False),
            url=url,
            uf=uf,
        )

    def _iterar_diarios(
        self,
        data_inicio: date,
        data_fim: date,
        *,
        territorio_id: str | None = None,
        busca: str | None = None,
        tamanho_pagina: int = 100,
        ordem: str = "ascending_date",
        excerpt_size: int | None = None,
    ) -> Iterator[DiarioEncontrado]:
        """Percorre /gazettes página a página (com ou sem territory_ids)."""
        if data_inicio > data_fim:
            raise ValueError("data_inicio não pode ser maior que data_fim.")
        if tamanho_pagina <= 0:
            raise ValueError("tamanho_pagina deve ser maior que zero.")

        offset = 0

        while True:
            parametros: dict[str, str | int] = {
                "published_since": data_inicio.isoformat(),
                "published_until": data_fim.isoformat(),
                "size": tamanho_pagina,
                "offset": offset,
                "sort_by": ordem,
            }
            if territorio_id is not None:
                parametros["territory_ids"] = territorio_id
            if busca:
                parametros["querystring"] = busca
            if excerpt_size is not None:
                parametros["excerpt_size"] = excerpt_size
                parametros["number_of_excerpts"] = 1

            dados = self._buscar_pagina(parametros)
            itens = dados.get("gazettes")
            if not isinstance(itens, list):
                raise ErroFonte("Resposta do Querido Diário sem lista 'gazettes'.")

            if not itens:
                break

            for item in itens:
                if not isinstance(item, dict):
                    raise ErroFonte("Item inválido na lista 'gazettes'.")
                yield self._converter_item(item)

            offset += len(itens)
            total = dados.get("total_gazettes")
            if isinstance(total, int) and offset >= total:
                break
            if total is None and len(itens) < tamanho_pagina:
                break

    def buscar_diarios(
        self,
        territorio_id: str,
        data_inicio: date,
        data_fim: date,
        *,
        busca: str | None = None,
        tamanho_pagina: int = 100,
    ) -> list[DiarioEncontrado]:
        """Percorre todas as páginas de resultados do período informado."""
        return list(
            self._iterar_diarios(
                data_inicio,
                data_fim,
                territorio_id=territorio_id,
                busca=busca,
                tamanho_pagina=tamanho_pagina,
                ordem="ascending_date",
            )
        )

    def iterar_diarios_nacionais(
        self,
        data_inicio: date,
        data_fim: date,
        *,
        busca: str | None = None,
        tamanho_pagina: int = 100,
        ordem: str = "descending_date",
        excerpt_size: int = 50,
    ) -> Iterator[DiarioEncontrado]:
        """Percorre /gazettes em todo o Brasil (sem territory_ids), página a página."""
        return self._iterar_diarios(
            data_inicio,
            data_fim,
            territorio_id=None,
            busca=busca,
            tamanho_pagina=tamanho_pagina,
            ordem=ordem,
            excerpt_size=excerpt_size,
        )

    def buscar_diarios_nacionais(
        self,
        data_inicio: date,
        data_fim: date,
        *,
        busca: str | None = None,
        tamanho_pagina: int = 100,
        ordem: str = "descending_date",
        excerpt_size: int = 50,
    ) -> list[DiarioEncontrado]:
        """Retorna todos os diários nacionais que casam com a busca no período."""
        return list(
            self.iterar_diarios_nacionais(
                data_inicio,
                data_fim,
                busca=busca,
                tamanho_pagina=tamanho_pagina,
                ordem=ordem,
                excerpt_size=excerpt_size,
            )
        )
