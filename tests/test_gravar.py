"""Testes da gravação idempotente de diários e da limpeza por janela de dias."""

from datetime import date, timedelta

import pytest

from app.coleta.gravar import gravar_diario
from app.coleta.limpar_antigos import limpar_diarios_antigos
from app.coleta.pdf import PaginaExtraida
from app.db import obter_conexao
from app.migrar import aplicar_migracoes


def test_gravar_diario_filtra_tema_preserva_pagina_real_e_e_idempotente(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    paginas = [
        PaginaExtraida(numero=1, texto="Extrato de contrato de pavimentação."),
        PaginaExtraida(numero=2, texto="   "),
        PaginaExtraida(numero=5, texto="Edital de abertura de concurso público municipal."),
        PaginaExtraida(numero=9, texto="Aviso de licitação sem relação com vagas."),
        PaginaExtraida(numero=12, texto="Convocação de aprovados no processo seletivo."),
    ]

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        res1 = gravar_diario(
            conexao,
            fonte="querido_diario",
            territorio_id="2704302",
            municipio="Maceió",
            uf="al",
            data=date(2026, 12, 1),
            url="https://exemplo.org/maceio.pdf",
            hash="hash-1",
            paginas=paginas,
            edicao="100",
            extra=False,
            filtrar_tema=True,
        )
        res2 = gravar_diario(
            conexao,
            fonte="querido_diario",
            territorio_id="2704302",
            municipio="Maceió",
            uf="AL",
            data=date(2026, 12, 1),
            url="https://exemplo.org/maceio.pdf",
            hash="hash-1",
            paginas=paginas,
            edicao="100",
            extra=False,
            filtrar_tema=True,
        )

        assert res1.novo is True
        assert res1.paginas_gravadas == 2
        assert res1.trechos_gravados == 2
        assert res2.novo is False
        assert res2.diario_id == res1.diario_id
        assert res2.paginas_gravadas == 0
        assert res2.trechos_gravados == 0

        diario = conexao.execute(
            "SELECT uf, fonte, situacao FROM diarios WHERE id = %s",
            (res1.diario_id,),
        ).fetchone()
        assert diario == ("AL", "querido_diario", "processado")

        numeros = [
            linha[0]
            for linha in conexao.execute(
                "SELECT numero FROM paginas WHERE diario_id = %s ORDER BY numero",
                (res1.diario_id,),
            ).fetchall()
        ]
        assert numeros == [5, 12]

        sem_embedding = conexao.execute(
            "SELECT COUNT(*) FROM trechos WHERE embedding_256 IS NOT NULL"
        ).fetchone()[0]
        assert sem_embedding == 0


def test_gravar_diario_edicao_conjunta_sigpub_cria_uma_linha_por_municipio(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        res_a = gravar_diario(
            conexao,
            fonte="sigpub_famup",
            territorio_id="2507507",
            municipio="João Pessoa",
            uf="PB",
            data=date(2026, 12, 15),
            url="https://exemplo.org/famup-2026-12-15.pdf",
            hash="hash-compartilhado",
            paginas=[PaginaExtraida(numero=10, texto="Edital de processo seletivo municipal.")],
        )
        res_b = gravar_diario(
            conexao,
            fonte="sigpub_famup",
            territorio_id="2504009",
            municipio="Campina Grande",
            uf="PB",
            data=date(2026, 12, 15),
            url="https://exemplo.org/famup-2026-12-15.pdf",
            hash="hash-compartilhado",
            paginas=[PaginaExtraida(numero=42, texto="Nomeação de candidatos aprovados.")],
        )

        assert res_a.novo is True
        assert res_b.novo is True
        assert res_a.diario_id != res_b.diario_id

        linhas = conexao.execute(
            """
            SELECT d.territorio_id, d.uf, d.fonte, d.hash, p.numero
            FROM diarios d
            JOIN paginas p ON p.diario_id = d.id
            ORDER BY d.territorio_id
            """
        ).fetchall()
        assert linhas == [
            ("2504009", "PB", "sigpub_famup", "hash-compartilhado", 42),
            ("2507507", "PB", "sigpub_famup", "hash-compartilhado", 10),
        ]


def test_gravar_diario_marca_sem_tema_e_sem_texto(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        res_sem_tema = gravar_diario(
            conexao,
            fonte="querido_diario",
            territorio_id="2704302",
            municipio="Maceió",
            uf="AL",
            data=date(2026, 12, 10),
            url="https://exemplo.org/sem-tema.pdf",
            hash="hash-sem-tema",
            paginas=[PaginaExtraida(numero=1, texto="Extrato de contrato de limpeza urbana.")],
            filtrar_tema=True,
        )
        res_sem_texto = gravar_diario(
            conexao,
            fonte="querido_diario",
            territorio_id="2704302",
            municipio="Maceió",
            uf="AL",
            data=date(2026, 12, 11),
            url="https://exemplo.org/escaneado.pdf",
            hash="hash-sem-texto",
            paginas=[PaginaExtraida(numero=1, texto="   ")],
            filtrar_tema=True,
        )

        situacoes = dict(
            conexao.execute("SELECT hash, situacao FROM diarios").fetchall()
        )
        assert res_sem_tema.novo is True
        assert res_sem_tema.paginas_gravadas == 0
        assert res_sem_texto.novo is True
        assert res_sem_texto.paginas_gravadas == 0
        assert situacoes == {
            "hash-sem-tema": "sem_tema",
            "hash-sem-texto": "sem_texto",
        }


def test_limpar_diarios_antigos_simula_e_apaga_em_cascata(url_banco_teste: str) -> None:
    aplicar_migracoes(url_banco_teste)
    referencia = date(2026, 12, 30)
    antigo = referencia - timedelta(days=91)
    no_limite = referencia - timedelta(days=90)
    recente = referencia - timedelta(days=5)

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        for idx, dia in enumerate((antigo, no_limite, recente)):
            gravar_diario(
                conexao,
                fonte="querido_diario",
                territorio_id="2704302",
                municipio="Maceió",
                uf="AL",
                data=dia,
                url=f"https://exemplo.org/d-{idx}.pdf",
                hash=f"hash-{idx}",
                paginas=[PaginaExtraida(numero=1, texto="Concurso público municipal.")],
                filtrar_tema=True,
            )

        simulacao = limpar_diarios_antigos(
            conexao, dias=90, referencia=referencia, simular=True
        )
        assert simulacao.simulacao is True
        assert simulacao.diarios == 1
        assert simulacao.paginas == 1
        assert simulacao.trechos == 1
        assert conexao.execute("SELECT COUNT(*) FROM diarios").fetchone()[0] == 3

        real = limpar_diarios_antigos(
            conexao, dias=90, referencia=referencia, simular=False
        )
        assert real.simulacao is False
        assert real.diarios == 1
        assert real.paginas == 1
        assert real.trechos == 1

        datas_restantes = [
            linha[0]
            for linha in conexao.execute("SELECT data FROM diarios ORDER BY data").fetchall()
        ]
        assert datas_restantes == [no_limite, recente]
        assert conexao.execute("SELECT COUNT(*) FROM paginas").fetchone()[0] == 2
        assert conexao.execute("SELECT COUNT(*) FROM trechos").fetchone()[0] == 2

        with pytest.raises(ValueError):
            limpar_diarios_antigos(conexao, dias=0, referencia=referencia)
