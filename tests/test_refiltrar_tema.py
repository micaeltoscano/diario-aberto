"""Testes do CLI de refiltragem de tema (`app.coleta.refiltrar_tema`)."""

from datetime import date

from app.coleta.gravar import gravar_diario
from app.coleta.pdf import PaginaExtraida
from app.coleta.refiltrar_tema import refiltrar_tema
from app.db import obter_conexao
from app.migrar import aplicar_migracoes


def test_refiltrar_tema_nunca_toca_maceio_querido_diario_e_marca_sem_tema(
    url_banco_teste: str,
) -> None:
    aplicar_migracoes(url_banco_teste)

    with obter_conexao(url_banco_teste, registrar_vetor=False) as conexao:
        # Maceió / querido_diario (filtrar_tema=False): deve ser protegido mesmo sem tema.
        res_maceio = gravar_diario(
            conexao,
            fonte="querido_diario",
            territorio_id="2704302",
            municipio="Maceió",
            uf="AL",
            data=date(2026, 12, 1),
            url="https://exemplo.org/maceio.pdf",
            hash="h-maceio",
            paginas=[
                PaginaExtraida(numero=1, texto="Homologação de pregão eletrônico nº 10/2026."),
                PaginaExtraida(numero=2, texto="Extrato de contrato de merenda escolar."),
            ],
            filtrar_tema=False,
        )
        # Diário sigpub com 1 página válida e 1 de licitação: mantém só a válida.
        res_misto = gravar_diario(
            conexao,
            fonte="sigpub",
            territorio_id="2507507",
            municipio="João Pessoa",
            uf="PB",
            data=date(2026, 12, 2),
            url="https://exemplo.org/pb-misto.pdf",
            hash="h-pb-misto",
            paginas=[
                PaginaExtraida(numero=5, texto="Edital de concurso público nº 01/2026."),
                PaginaExtraida(
                    numero=6,
                    texto="Homologação de pregão eletrônico nº 02/2026 nos termos da Lei 14.133.",
                ),
            ],
            filtrar_tema=False,
        )
        # Diário sigpub só com licitação: deve ficar sem páginas e com situação sem_tema.
        res_so_lic = gravar_diario(
            conexao,
            fonte="sigpub",
            territorio_id="2510808",
            municipio="Patos",
            uf="PB",
            data=date(2026, 12, 3),
            url="https://exemplo.org/pb-lic.pdf",
            hash="h-pb-lic",
            paginas=[
                PaginaExtraida(
                    numero=7,
                    texto="Termo de homologação de dispensa de licitação nº 03/2026.",
                ),
            ],
            filtrar_tema=False,
        )
        # Outra cidade do querido_diario (não Maceió): pode ser refiltrada.
        res_qd_outra = gravar_diario(
            conexao,
            fonte="querido_diario",
            territorio_id="3550308",
            municipio="São Paulo",
            uf="SP",
            data=date(2026, 12, 4),
            url="https://exemplo.org/sp.pdf",
            hash="h-sp",
            paginas=[
                PaginaExtraida(numero=3, texto="Homologação de inexigibilidade de licitação."),
            ],
            filtrar_tema=False,
        )

        # 1) Simulação não altera nada.
        sim = refiltrar_tema(conexao, simular=True)
        assert sim.simulacao is True
        assert sim.paginas_analisadas == 4
        assert sim.paginas_mantidas == 1
        assert sim.paginas_removidas == 3
        assert sim.trechos_removidos == 3
        assert sim.diarios_afetados == 3
        assert sim.diarios_sem_tema == 2
        assert conexao.execute("SELECT COUNT(*) FROM paginas").fetchone()[0] == 6
        assert conexao.execute("SELECT COUNT(*) FROM trechos").fetchone()[0] == 6

        # 2) Execução real filtrando --fonte querido_diario ainda protege Maceió.
        real_qd = refiltrar_tema(conexao, fonte="querido_diario", simular=False)
        assert real_qd.paginas_analisadas == 1
        assert real_qd.paginas_removidas == 1
        assert real_qd.diarios_sem_tema == 1
        assert (
            conexao.execute(
                "SELECT COUNT(*) FROM paginas WHERE diario_id = %s",
                (res_maceio.diario_id,),
            ).fetchone()[0]
            == 2
        )
        assert (
            conexao.execute(
                "SELECT situacao FROM diarios WHERE id = %s",
                (res_qd_outra.diario_id,),
            ).fetchone()[0]
            == "sem_tema"
        )

        # 3) Execução real em --fonte sigpub.
        real_sigpub = refiltrar_tema(conexao, fonte="sigpub", simular=False)
        assert real_sigpub.paginas_analisadas == 3
        assert real_sigpub.paginas_mantidas == 1
        assert real_sigpub.paginas_removidas == 2
        assert real_sigpub.trechos_removidos == 2
        assert real_sigpub.diarios_sem_tema == 1

        # Conferência final no banco.
        situacoes = dict(
            conexao.execute("SELECT id, situacao FROM diarios").fetchall()
        )
        assert situacoes == {
            res_maceio.diario_id: "processado",
            res_misto.diario_id: "processado",
            res_so_lic.diario_id: "sem_tema",
            res_qd_outra.diario_id: "sem_tema",
        }
        paginas_restantes = conexao.execute(
            "SELECT diario_id, numero FROM paginas ORDER BY diario_id, numero"
        ).fetchall()
        assert paginas_restantes == [
            (res_maceio.diario_id, 1),
            (res_maceio.diario_id, 2),
            (res_misto.diario_id, 5),
        ]
        # Trechos foram removidos em cascata junto com as páginas.
        assert conexao.execute("SELECT COUNT(*) FROM trechos").fetchone()[0] == 3
