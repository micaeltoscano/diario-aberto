"""Testes da divisão de páginas em trechos."""

import pytest

from app.coleta.trechos import dividir_pagina_em_trechos, dividir_paginas_em_trechos


def test_pagina_vazia_ou_so_espacos_retorna_vazio() -> None:
    assert dividir_pagina_em_trechos("") == []
    assert dividir_pagina_em_trechos("   \n\n\t  ") == []


def test_pagina_curta_fica_em_um_unico_trecho() -> None:
    texto = "Edital de abertura de concurso público.\n\nInscrições abertas."
    assert dividir_pagina_em_trechos(texto) == [texto]


def test_prefere_quebra_de_paragrafo_e_mantem_sobreposicao() -> None:
    p1 = "Primeiro parágrafo. " * 40  # ~800 chars
    p2 = "Segundo parágrafo importante. " * 25  # ~750 chars
    p3 = "Terceiro parágrafo final com detalhes. " * 25  # ~975 chars
    texto = f"{p1.strip()}\n\n{p2.strip()}\n\n{p3.strip()}"

    trechos = dividir_pagina_em_trechos(texto, tamanho_alvo=1800, sobreposicao=200)

    assert len(trechos) == 2
    assert trechos[0].endswith(p2.strip())
    assert len(trechos[0]) <= 1800
    # Há sobreposição real entre o fim do primeiro trecho e o início do segundo.
    sufixo_comum = trechos[0][-120:]
    assert sufixo_comum in trechos[1]


def test_texto_sem_paragrafos_quebra_em_espacos_ou_limite() -> None:
    sem_espacos = "A" * 4500
    trechos = dividir_pagina_em_trechos(sem_espacos, tamanho_alvo=1800, sobreposicao=200)
    assert len(trechos) == 3
    assert len(trechos[0]) == 1800
    assert trechos[0][-200:] == trechos[1][:200]
    assert "".join([trechos[0], trechos[1][200:], trechos[2][200:]]) == sem_espacos


def test_texto_longo_com_espacos_nao_corta_no_meio_de_palavra() -> None:
    texto = " ".join(f"palavra{i}" for i in range(400))
    trechos = dividir_pagina_em_trechos(texto, tamanho_alvo=1800, sobreposicao=200)

    assert len(trechos) >= 2
    for trecho in trechos:
        assert len(trecho) <= 1800
        # Todas as palavras do trecho são palavras completas do texto original.
        palavras_originais = set(texto.split())
        assert set(trecho.split()).issubset(palavras_originais)


def test_nunca_mistura_paginas_diferentes() -> None:
    paginas = [
        (1, "CONTEUDO_PAGINA_UM " * 10),
        (2, "   "),
        (3, "CONTEUDO_PAGINA_TRES " * 150),
    ]
    trechos = dividir_paginas_em_trechos(paginas, tamanho_alvo=1800, sobreposicao=200)

    trechos_p1 = [t for t in trechos if t.pagina == 1]
    trechos_p2 = [t for t in trechos if t.pagina == 2]
    trechos_p3 = [t for t in trechos if t.pagina == 3]

    assert len(trechos_p1) == 1
    assert trechos_p1[0].ordem == 0
    assert "CONTEUDO_PAGINA_TRES" not in trechos_p1[0].texto

    assert trechos_p2 == []

    assert len(trechos_p3) >= 2
    assert [t.ordem for t in trechos_p3] == list(range(len(trechos_p3)))
    for t in trechos_p3:
        assert "CONTEUDO_PAGINA_UM" not in t.texto


def test_normaliza_crlf() -> None:
    texto = "Parágrafo 1.\r\n\r\nParágrafo 2."
    assert dividir_pagina_em_trechos(texto) == ["Parágrafo 1.\n\nParágrafo 2."]


def test_parametros_invalidos_geram_erro() -> None:
    with pytest.raises(ValueError):
        dividir_pagina_em_trechos("abc", tamanho_alvo=0, sobreposicao=0)
    with pytest.raises(ValueError):
        dividir_pagina_em_trechos("abc", tamanho_alvo=100, sobreposicao=-1)
    with pytest.raises(ValueError):
        dividir_pagina_em_trechos("abc", tamanho_alvo=100, sobreposicao=100)
