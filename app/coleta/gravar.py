"""Gravação idempotente de um diário oficial, suas páginas e seus trechos."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

import psycopg

from app.coleta.pdf import PaginaExtraida
from app.coleta.tema import pagina_do_tema
from app.coleta.trechos import (
    SOBREPOSICAO_PADRAO,
    TAMANHO_ALVO_PADRAO,
    dividir_pagina_em_trechos,
)


@dataclass(frozen=True)
class ResultadoGravacao:
    """Resumo da gravação de um diário no banco de dados."""

    diario_id: int
    novo: bool
    paginas_gravadas: int
    trechos_gravados: int


def reconstruir_texto_pagina(
    trechos: Sequence[str],
    *,
    sobreposicao_max: int = SOBREPOSICAO_PADRAO,
) -> str:
    """Reconstrói o texto da página a partir dos seus trechos ordenados por `ordem`.

    Remove a sobreposição exata entre o fim do texto acumulado e o início do
    próximo trecho (limitada a `sobreposicao_max`, para não colapsar cabeçalhos
    ou rodapés repetidos no meio da página). Se não houver sobreposição, junta
    os trechos com quebra de linha.
    """
    if not trechos:
        return ""

    resultado = trechos[0]
    for proximo in trechos[1:]:
        limite = min(len(resultado), len(proximo), sobreposicao_max)
        sobreposicao = 0
        for tamanho in range(limite, 0, -1):
            if resultado.endswith(proximo[:tamanho]):
                sobreposicao = tamanho
                break
        if sobreposicao > 0:
            resultado = resultado + proximo[sobreposicao:]
        else:
            resultado = resultado + "\n" + proximo
    return resultado


def gravar_diario(
    conexao: psycopg.Connection,
    *,
    fonte: str,
    territorio_id: str,
    municipio: str,
    uf: str,
    data: date,
    url: str,
    hash: str,
    paginas: list[PaginaExtraida],
    edicao: str | None = None,
    extra: bool = False,
    filtrar_tema: bool = True,
    tamanho_trecho: int = TAMANHO_ALVO_PADRAO,
    sobreposicao_trecho: int = SOBREPOSICAO_PADRAO,
) -> ResultadoGravacao:
    """Grava um diário, as páginas selecionadas (com número real) e seus trechos.

    Idempotente pela regra única `(territorio_id, data, hash)`. Em edições que juntam
    vários municípios (como o SIGPub), cada município é gravado como uma linha própria
    em `diarios` com o mesmo `url` e `hash`, mas contendo apenas as suas páginas.
    Não gera embeddings (essa responsabilidade é de `app.busca.indexar`).
    """
    fonte_limpa = fonte.strip()
    territorio_limpo = territorio_id.strip()
    municipio_limpo = municipio.strip()
    uf_limpa = uf.strip().upper() or None

    paginas_com_texto = [pagina for pagina in paginas if pagina.texto.strip()]
    if not paginas_com_texto:
        paginas_para_gravar: list[PaginaExtraida] = []
        situacao = "sem_texto"
    elif filtrar_tema:
        paginas_para_gravar = [
            pagina for pagina in paginas_com_texto if pagina_do_tema(pagina.texto)
        ]
        situacao = "processado" if paginas_para_gravar else "sem_tema"
    else:
        paginas_para_gravar = paginas_com_texto
        situacao = "processado"

    with conexao.transaction():
        linha_diario = conexao.execute(
            """
            INSERT INTO diarios (
                territorio_id, municipio, uf, fonte, data, edicao, extra, url, hash, situacao
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (territorio_id, data, hash) DO NOTHING
            RETURNING id
            """,
            (
                territorio_limpo,
                municipio_limpo,
                uf_limpa,
                fonte_limpa,
                data,
                edicao,
                extra,
                url,
                hash,
                situacao,
            ),
        ).fetchone()

        if linha_diario is None:
            linha_existente = conexao.execute(
                """
                SELECT id
                FROM diarios
                WHERE territorio_id = %s AND data = %s AND hash = %s
                """,
                (territorio_limpo, data, hash),
            ).fetchone()
            assert linha_existente is not None
            return ResultadoGravacao(
                diario_id=int(linha_existente[0]),
                novo=False,
                paginas_gravadas=0,
                trechos_gravados=0,
            )

        diario_id = int(linha_diario[0])
        paginas_gravadas = 0
        trechos_gravados = 0

        for pagina in paginas_para_gravar:
            linha_pagina = conexao.execute(
                """
                INSERT INTO paginas (diario_id, numero)
                VALUES (%s, %s)
                ON CONFLICT (diario_id, numero) DO NOTHING
                RETURNING id
                """,
                (diario_id, pagina.numero),
            ).fetchone()
            if linha_pagina is None:
                continue

            pagina_id = int(linha_pagina[0])
            paginas_gravadas += 1

            trechos = dividir_pagina_em_trechos(
                pagina.texto,
                tamanho_alvo=tamanho_trecho,
                sobreposicao=sobreposicao_trecho,
            )
            for ordem, texto_trecho in enumerate(trechos):
                cursor = conexao.execute(
                    """
                    INSERT INTO trechos (pagina_id, ordem, texto)
                    VALUES (%s, %s, %s)
                    ON CONFLICT (pagina_id, ordem) DO NOTHING
                    """,
                    (pagina_id, ordem, texto_trecho),
                )
                trechos_gravados += max(cursor.rowcount, 0)

    return ResultadoGravacao(
        diario_id=diario_id,
        novo=True,
        paginas_gravadas=paginas_gravadas,
        trechos_gravados=trechos_gravados,
    )
