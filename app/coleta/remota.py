"""Coleta diária feita fora do computador pessoal (GitHub Actions), gravando no Neon.

O banco de produção fica acordado pouco tempo:

1. Leitura curta na produção: municípios, pedidos pendentes, diários já gravados no
   período (para não baixar de novo) e a última coleta boa de cada fonte.
2. Coleta completa num banco temporário (o Postgres do próprio runner): download,
   filtro de tema e embeddings. A produção fica fechada nesse tempo.
3. Gravação curta na produção: só os diários novos, a limpeza da janela, os pedidos
   atendidos e o registro da execução.

A falha de uma fonte não para as outras, mas o processo termina com código 1.
Nenhuma conexão, login ou cookie é impresso (os logs do GitHub são públicos).
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

import psycopg

from app.busca import embeddings
from app.busca.indexar import indexar_pendentes
from app.coleta.diaria import executar_coleta_diaria, hoje_fortaleza
from app.coleta.fontes import dou_inlabs
from app.coleta.limpar_antigos import limpar_diarios_antigos
from app.coleta.pedidos import marcar_pedidos_atendidos
from app.db import obter_conexao

logger = logging.getLogger(__name__)

ORIGEM = "github-actions"
FONTES = ("querido_diario", "maceio_historico", "rotacao", "sigpub", "famup_retroativo",
          "dom_sc", "joao_pessoa", "dou")
MACEIO = "2704302"
MINIMO_DIAS = 3
DIAS_POR_FATIA = 10
# Completam o banco aos poucos: se falharem hoje, aparecem na tabela e amanhã tentam de novo.
FONTES_DE_REFORCO = frozenset({"maceio_historico", "rotacao", "famup_retroativo", "historico"})
# "historico" traz os dias passados das redes estaduais, do mais novo para o mais antigo, um
# bloco por execução, até completar a janela. Roda sozinho, nas execuções extras do dia.
DIAS_POR_BLOCO_HISTORICO = 5
# Sobra espaço para a coleta diária: acima disto o histórico para de crescer.
LIMITE_BYTES_HISTORICO = 650 * 1024 * 1024
JANELA_DIAS = 90
# Lotes grandes deixam o modelo juntar textos de tamanho parecido, o que é bem mais rápido.
LOTE_EMBEDDINGS = 256
# Minutos para gerar vetores. O que não couber fica para a próxima execução, e o que já ficou
# pronto é gravado. Antes, estourar o tempo do job perdia a coleta inteira.
MINUTOS_EMBEDDINGS = 200
# Acima disto não grava: o plano grátis do Neon bloqueia escritas ao passar de 1 GB.
LIMITE_BYTES_PADRAO = 900 * 1024 * 1024

# Capitais coletadas todo dia no Querido Diário, para o banco já ter conteúdo delas.
CAPITAIS: dict[str, str] = {
    "1200401": "Rio Branco/AC", "2704302": "Maceió/AL", "1600303": "Macapá/AP",
    "1302603": "Manaus/AM", "2927408": "Salvador/BA", "2304400": "Fortaleza/CE",
    "5300108": "Brasília/DF", "3205309": "Vitória/ES", "5208707": "Goiânia/GO",
    "2111300": "São Luís/MA", "5103403": "Cuiabá/MT", "5002704": "Campo Grande/MS",
    "3106200": "Belo Horizonte/MG", "1501402": "Belém/PA", "2507507": "João Pessoa/PB",
    "4106902": "Curitiba/PR", "2611606": "Recife/PE", "2211001": "Teresina/PI",
    "3304557": "Rio de Janeiro/RJ", "2408102": "Natal/RN", "4314902": "Porto Alegre/RS",
    "1100205": "Porto Velho/RO", "1400100": "Boa Vista/RR", "4205407": "Florianópolis/SC",
    "3550308": "São Paulo/SP", "2800308": "Aracaju/SE", "1721000": "Palmas/TO",
}

# Revezamento: todo dia, mesmo sem ninguém perguntar, algumas cidades grandes desta lista
# têm os últimos 30 dias buscados no Querido Diário, para o banco ir crescendo aos poucos.
# Neste começo a Paraíba tem prioridade: 4 cidades da Paraíba + 4 do resto do país por dia.
CIDADES_PB_POR_DIA = 4
CIDADES_REVEZAMENTO_POR_DIA = 4
DIAS_REVEZAMENTO = 30
# O revezamento começa em 31/12/2026 pelo início das listas.
INICIO_REVEZAMENTO = date(2026, 12, 31)
REVEZAMENTO_PB: tuple[str, ...] = (
    "Mamanguape/PB", "São Vicente do Seridó/PB", "Campina Grande/PB", "Santa Rita/PB",
    "Patos/PB", "Bayeux/PB", "Sousa/PB", "Cabedelo/PB", "Cajazeiras/PB", "Guarabira/PB",
    "Sapé/PB", "Queimadas/PB", "Monteiro/PB", "Pombal/PB", "Esperança/PB", "Itabaiana/PB",
    "Catolé do Rocha/PB", "Rio Tinto/PB", "Solânea/PB", "Pedras de Fogo/PB",
    "Alagoa Grande/PB", "Princesa Isabel/PB", "Conde/PB", "Lucena/PB", "Areia/PB",
    "Picuí/PB", "Cuité/PB", "Bananeiras/PB", "São Bento/PB", "Piancó/PB", "Conceição/PB",
    "Alhandra/PB", "Caaporã/PB", "Juazeirinho/PB", "Soledade/PB", "Itaporanga/PB",
    "Sumé/PB", "Mari/PB", "Pocinhos/PB", "Lagoa Seca/PB", "Serra Branca/PB", "Taperoá/PB",
    "Boqueirão/PB", "Ingá/PB", "Cruz do Espírito Santo/PB",
)
# FAMUP (SIGPub da Paraíba), onde publicam as cidades pequenas da Paraíba: além dos
# últimos dias, cada execução volta mais 7 dias no passado, até cobrir a janela.
DIAS_RETROATIVO_FAMUP = 7
REVEZAMENTO: tuple[str, ...] = (
    "Guarulhos/SP", "Feira de Santana/BA", "Uberlândia/MG",
    "Londrina/PR", "Caxias do Sul/RS", "Joinville/SC", "São Gonçalo/RJ",
    "Jaboatão dos Guararapes/PE", "Caucaia/CE", "Ananindeua/PA", "Aparecida de Goiânia/GO",
    "Campinas/SP", "Vila Velha/ES", "Imperatriz/MA", "Mossoró/RN",
    "Arapiraca/AL", "Várzea Grande/MT", "Dourados/MS", "Parnaíba/PI",
    "São Bernardo do Campo/SP", "Duque de Caxias/RJ", "Contagem/MG", "Maringá/PR",
    "Canoas/RS", "Blumenau/SC", "Olinda/PE", "Juazeiro do Norte/CE",
    "Santarém/PA", "Anápolis/GO", "Serra/ES", "Vitória da Conquista/BA",
    "Santo André/SP", "Nova Iguaçu/RJ", "Juiz de Fora/MG", "Ponta Grossa/PR",
    "Pelotas/RS", "São José/SC", "Caruaru/PE", "Maracanaú/CE",
    "Marabá/PA", "Rio Verde/GO", "Cariacica/ES", "Camaçari/BA",
    "Osasco/SP", "Niterói/RJ", "Betim/MG", "Cascavel/PR",
    "Santa Maria/RS", "Chapecó/SC", "Petrolina/PE", "Sobral/CE",
    "Parnamirim/RN", "Rondonópolis/MT", "Três Lagoas/MS",
    "Ribeirão Preto/SP", "Belford Roxo/RJ", "Montes Claros/MG", "São José dos Pinhais/PR",
    "Gravataí/RS", "Itajaí/SC", "Paulista/PE", "Itabuna/BA",
    "Sorocaba/SP", "Campos dos Goytacazes/RJ", "Uberaba/MG", "Foz do Iguaçu/PR",
    "Novo Hamburgo/RS", "Criciúma/SC", "Juazeiro/BA",
    "São José dos Campos/SP", "Petrópolis/RJ", "Governador Valadares/MG", "Cachoeiro de Itapemirim/ES",
    "Sinop/MT", "São José de Ribamar/MA", "Nossa Senhora do Socorro/SE", "Lauro de Freitas/BA",
    "Santos/SP", "Volta Redonda/RJ", "Ipatinga/MG", "Ji-Paraná/RO",
    "Araguaína/TO", "Santana/AP", "Cruzeiro do Sul/AC", "Parintins/AM",
    "Mauá/SP", "Jundiaí/SP", "Piracicaba/SP", "Bauru/SP",
    "São José do Rio Preto/SP", "Franca/SP",
)

# Portais estaduais da rede SIGPub (diários das associações de municípios).
PORTAIS_SIGPUB = (
    "famup", "ama", "apm", "amm-mg", "amp", "famurs",
    "aemerj", "aprece", "amupe", "femurn", "sergipe", "appm",
)

COLUNAS_DIARIO_MARCADOR = (
    "territorio_id", "municipio", "uf", "fonte", "data", "edicao", "extra", "url",
    "hash", "situacao",
)


@dataclass
class ResultadoRemoto:
    fonte: str
    inicio: date
    fim: date
    ok: bool = True
    novos_coletados: int = 0
    falhas: int = 0
    erro: str | None = None
    gravados_producao: int = 0
    repetidos_producao: int = 0


@dataclass
class Snapshot:
    ultima_boa: dict[str, date] = field(default_factory=dict)
    max_id_marcador: int = 0
    tamanho_bytes: int = 0
    historico_desde: date | None = None
    diaria_feita: bool = False


# ---------------------------------------------------------------------------
# Datas


def calcular_inicio(ultima_boa: date | None, hoje: date) -> date:
    """Desde a última coleta boa, com no mínimo 3 dias e no máximo a janela."""
    inicio = hoje - timedelta(days=MINIMO_DIAS - 1)
    if ultima_boa is not None and ultima_boa < inicio:
        inicio = ultima_boa
    return max(inicio, hoje - timedelta(days=JANELA_DIAS - 1))


# ---------------------------------------------------------------------------
# Cópia genérica de linhas entre bancos (tipos preservados via texto + cast).


def _colunas_inseriveis(conn: psycopg.Connection, tabela: str) -> dict[str, str]:
    linhas = conn.execute(
        """
        SELECT a.attname, format_type(a.atttypid, a.atttypmod)
        FROM pg_attribute a
        WHERE a.attrelid = %s::regclass AND a.attnum > 0 AND NOT a.attisdropped
          AND a.attgenerated = '' AND a.attidentity = ''
        ORDER BY a.attnum
        """,
        (tabela,),
    ).fetchall()
    return {nome: tipo for nome, tipo in linhas}


def _colunas_comuns(origem: psycopg.Connection, destino: psycopg.Connection, tabela: str,
                    excluir: tuple[str, ...] = ("id",)) -> list[tuple[str, str]]:
    col_origem = _colunas_inseriveis(origem, tabela)
    col_destino = _colunas_inseriveis(destino, tabela)
    return [(c, t) for c, t in col_destino.items() if c in col_origem and c not in excluir]


def _select_texto(colunas: list[tuple[str, str]]) -> str:
    return ", ".join(f"{c}::text" for c, _ in colunas)


def _insert_sql(tabela: str, colunas: list[tuple[str, str]], conflito: str = "",
                retornar_id: bool = False) -> str:
    nomes = ", ".join(c for c, _ in colunas)
    valores = ", ".join(f"%s::{t}" for _, t in colunas)
    sql = f"INSERT INTO {tabela} ({nomes}) VALUES ({valores})"
    if conflito:
        sql += f" {conflito}"
    if retornar_id:
        sql += " RETURNING id"
    return sql


# ---------------------------------------------------------------------------
# 1. Leitura curta na produção


def ler_producao(url_producao: str, url_local: str, inicio_minimo: date) -> Snapshot:
    """Copia para o banco local o necessário para coletar sem duplicar."""
    snap = Snapshot()
    with psycopg.connect(url_producao, connect_timeout=30) as prod, \
            psycopg.connect(url_local) as local:
        # Municípios (referência para diários e pedidos).
        cols = _colunas_comuns(prod, local, "municipios", excluir=())
        linhas = prod.execute(f"SELECT {_select_texto(cols)} FROM municipios").fetchall()
        with local.cursor() as cur:
            cur.executemany(_insert_sql("municipios", cols, "ON CONFLICT DO NOTHING"), linhas)
            cur.executemany(
                "INSERT INTO municipios (codigo_ibge, nome, uf) VALUES (%s, %s, %s) "
                "ON CONFLICT (codigo_ibge) DO NOTHING",
                [(t, *nome_uf.rsplit("/", 1)) for t, nome_uf in CAPITAIS.items()],
            )

        # Pedidos pendentes de usuários + capitais (coletadas primeiro no Querido Diário).
        pedidos = prod.execute(
            "SELECT territorio_id, pedidos FROM pedidos_municipio WHERE atendido_em IS NULL"
        ).fetchall()
        with local.cursor() as cur:
            cur.executemany(
                "INSERT INTO pedidos_municipio (territorio_id, pedidos) VALUES (%s, %s) "
                "ON CONFLICT (territorio_id) DO NOTHING",
                [(t, p + 1000) for t, p in pedidos] + [(t, 1) for t in CAPITAIS],
            )

        # Diários já gravados no período: entram como marcadores (sem páginas) para os
        # coletores pularem o que já existe.
        nomes = ", ".join(COLUNAS_DIARIO_MARCADOR)
        marcadores = prod.execute(
            f"SELECT {nomes} FROM diarios WHERE data >= %s", (inicio_minimo,)
        ).fetchall()
        with local.cursor() as cur:
            cur.executemany(
                f"INSERT INTO diarios ({nomes}) VALUES ({', '.join(['%s'] * len(COLUNAS_DIARIO_MARCADOR))}) "
                "ON CONFLICT DO NOTHING",
                marcadores,
            )
        snap.max_id_marcador = int(
            local.execute("SELECT COALESCE(MAX(id), 0) FROM diarios").fetchone()[0]
        )

        # Última coleta boa de cada fonte (registrada por execuções anteriores deste fluxo).
        for fonte, ate in prod.execute(
            """
            SELECT f.key, MAX((f.value->>'ate')::date)
            FROM execucoes_coleta e, jsonb_each(e.relatorio->'fontes') f
            WHERE e.relatorio->>'origem' = %s AND e.erro IS NULL AND (f.value->>'ok')::boolean
            GROUP BY f.key
            """,
            (ORIGEM,),
        ).fetchall():
            snap.ultima_boa[fonte] = ate
        snap.diaria_feita = snap.ultima_boa.get("sigpub") == hoje_fortaleza()
        snap.historico_desde = prod.execute(
            """
            SELECT MIN((relatorio->'fontes'->'historico'->>'desde')::date)
            FROM execucoes_coleta
            WHERE relatorio->>'origem' = %s AND erro IS NULL
              AND (relatorio->'fontes'->'historico'->>'ok')::boolean
            """,
            (ORIGEM,),
        ).fetchone()[0]
        snap.tamanho_bytes = int(
            prod.execute("SELECT pg_database_size(current_database())").fetchone()[0]
        )
        local.commit()
    logger.info(
        "Produção lida: %d marcador(es) de diários, %d pedido(s) pendente(s).",
        len(marcadores), len(pedidos),
    )
    return snap


def _fatia(lista: tuple[str, ...], dia: int, n: int) -> list[str]:
    inicio = (dia * n) % len(lista)
    return [lista[(inicio + i) % len(lista)] for i in range(n)]


def periodo_retroativo_famup(hoje: date) -> tuple[date, date]:
    """Bloco de 7 dias mais antigo a cada execução, recomeçando ao chegar no fim da janela."""
    blocos = (JANELA_DIAS - MINIMO_DIAS) // DIAS_RETROATIVO_FAMUP
    k = max((hoje - INICIO_REVEZAMENTO).days, 0) % blocos
    fim = hoje - timedelta(days=MINIMO_DIAS + k * DIAS_RETROATIVO_FAMUP)
    return fim - timedelta(days=DIAS_RETROATIVO_FAMUP - 1), fim


def bloco_historico(desde: date | None, hoje: date) -> tuple[date, date] | None:
    """Próximo bloco de dias antes do mais antigo já coletado; None quando a janela está completa."""
    limite = hoje - timedelta(days=JANELA_DIAS - 1)
    fim = (desde or hoje - timedelta(days=MINIMO_DIAS - 1)) - timedelta(days=1)
    if fim < limite:
        return None
    return max(fim - timedelta(days=DIAS_POR_BLOCO_HISTORICO - 1), limite), fim


def fontes_da_vez(snap: Snapshot, hoje: date) -> list[str]:
    """Execução agendada: a diária, se hoje ainda não rodou; senão, um bloco do histórico."""
    if not snap.diaria_feita:
        return list(FONTES)
    if bloco_historico(snap.historico_desde, hoje) and snap.tamanho_bytes < LIMITE_BYTES_HISTORICO:
        return ["historico"]
    return []


def cidades_do_dia(url_local: str, hoje: date) -> list[str]:
    """Códigos IBGE das cidades do revezamento de hoje (muda a cada dia)."""
    dia = max((hoje - INICIO_REVEZAMENTO).days, 0)
    nomes = _fatia(REVEZAMENTO_PB, dia, CIDADES_PB_POR_DIA) + _fatia(
        REVEZAMENTO, dia, CIDADES_REVEZAMENTO_POR_DIA
    )
    codigos: list[str] = []
    with psycopg.connect(url_local) as local:
        for item in nomes:
            nome, uf = item.rsplit("/", 1)
            linha = local.execute(
                "SELECT codigo_ibge FROM municipios WHERE lower(nome) = lower(%s) AND uf = %s",
                (nome, uf),
            ).fetchone()
            if linha:
                codigos.append(linha[0])
            else:
                logger.warning("Revezamento: município %s não encontrado.", item)
    logger.info("Revezamento de hoje: %s.", ", ".join(nomes))
    return codigos


# ---------------------------------------------------------------------------
# 2. Coleta no banco local


def coletar_fonte(fonte: str, inicio: date, fim: date, url_local: str) -> ResultadoRemoto:
    res = ResultadoRemoto(fonte=fonte, inicio=inicio, fim=fim)
    try:
        if fonte == "rotacao":
            from app.coleta.diaria import ResultadoFonte, _coletar_qd_por_territorios

            r = ResultadoFonte(fonte=fonte)
            _coletar_qd_por_territorios(
                cidades_do_dia(url_local, fim), inicio, fim,
                database_url=url_local, simular=False, resultado=r,
            )
            res.novos_coletados, res.falhas = r.novos, r.falhas
            if r.falhas and not r.novos:
                res.ok, res.erro = False, f"{r.falhas} falha(s) e nenhum diário novo"
            return res

        if fonte == "maceio_historico":
            # Completa a janela de Maceió, a cidade das perguntas de avaliação.
            from app.coleta.diaria import ResultadoFonte, _coletar_qd_por_territorios

            r = ResultadoFonte(fonte=fonte)
            # Em fatias: com 90 dias de uma vez o Querido Diário costuma responder 503 ou 520.
            comeco = inicio
            while comeco <= fim:
                final = min(comeco + timedelta(days=DIAS_POR_FATIA - 1), fim)
                _coletar_qd_por_territorios(
                    [MACEIO], comeco, final, database_url=url_local, simular=False, resultado=r
                )
                comeco = final + timedelta(days=1)
            res.novos_coletados, res.falhas = r.novos, r.falhas
            if r.falhas and not r.novos:
                res.ok, res.erro = False, f"{r.falhas} falha(s) e nenhum diário novo"
            return res

        if fonte == "famup_retroativo":
            from app.coleta.fontes import sigpub

            rel_sp = sigpub.coletar_portal_sigpub("famup", inicio, fim, database_url=url_local)
            res.novos_coletados, res.falhas = rel_sp.diarios_novos, rel_sp.edicoes_falhas
            if rel_sp.edicoes_falhas and not rel_sp.diarios_novos:
                res.ok, res.erro = False, f"{rel_sp.edicoes_falhas} edição(ões) com falha"
            return res

        if fonte == "dou":
            config_email = os.environ.get("INLABS_EMAIL", "")
            config_senha = os.environ.get("INLABS_SENHA", "")
            if not config_email or not config_senha:
                raise RuntimeError("login do INLABS ausente")
            with dou_inlabs.ClienteInlabs(config_email, config_senha) as cliente, \
                    psycopg.connect(url_local) as conexao:
                rel = dou_inlabs.coletar_dou_inlabs(
                    inicio, fim, cliente=cliente, conexao=conexao
                )
                conexao.commit()
            res.novos_coletados = rel.diarios_novos
            res.falhas = rel.secoes_falhas
            if rel.bloqueio_waf:
                res.ok, res.erro = False, "bloqueio do INLABS (fonte desativada até revisão)"
            elif rel.secoes_falhas:
                res.ok, res.erro = False, f"{rel.secoes_falhas} seção(ões) com falha"
            return res

        rel = executar_coleta_diaria(
            data_inicio=inicio,
            data_fim=fim,
            fontes=["sigpub", "dom_sc"] if fonte == "historico" else [fonte],
            portais=PORTAIS_SIGPUB,
            janela_dias=JANELA_DIAS,
            database_url=url_local,
            adquirir_lock=False,
            registrar_execucao=False,
            executar_indexacao=False,
        )
        if fonte == "historico":
            res.novos_coletados = sum(r.novos for r in rel.resultados_fontes)
            res.falhas = sum(r.falhas for r in rel.resultados_fontes)
            erros = [r.erro_fatal for r in rel.resultados_fontes if r.erro_fatal]
            if erros or (res.falhas and not res.novos_coletados):
                res.ok, res.erro = False, erros[0] if erros else f"{res.falhas} falha(s) e nenhum diário novo"
            return res
        r = rel.resultados_fontes[0]
        res.novos_coletados, res.falhas = r.novos, r.falhas
        if r.erro_fatal:
            res.ok, res.erro = False, r.erro_fatal
        elif r.falhas and not r.novos:
            res.ok, res.erro = False, f"{r.falhas} falha(s) e nenhum diário novo"
    except Exception as erro:  # noqa: BLE001 - uma fonte não derruba as outras
        res.ok, res.erro = False, f"{type(erro).__name__}: {erro}"
    if res.erro:
        logger.warning("Fonte %s: %s", fonte, res.erro)
    return res


# ---------------------------------------------------------------------------
# 3. Gravação curta na produção


def _fonte_do_id(id_local: int, faixas: list[tuple[str, int]]) -> str | None:
    for fonte, ate_id in faixas:
        if id_local <= ate_id:
            return fonte
    return None


def diarios_sem_vetor(local: psycopg.Connection) -> frozenset[int]:
    """Diários locais com algum trecho ainda sem vetor (a busca não os acharia por completo)."""
    linhas = local.execute(
        "SELECT DISTINCT p.diario_id FROM trechos t JOIN paginas p ON p.id = t.pagina_id "
        "WHERE t.embedding_256 IS NULL"
    ).fetchall()
    return frozenset(int(x[0]) for x in linhas)


def completar_vetores_producao(url_producao: str, parar_em: float) -> int:
    """Gera os vetores que faltam em trechos já gravados, com o banco aberto só para ler e gravar."""
    nome_modelo = embeddings.MODELO
    with psycopg.connect(url_producao, connect_timeout=30) as prod:
        pendentes = prod.execute(
            "SELECT id, texto FROM trechos WHERE embedding_256 IS NULL ORDER BY id LIMIT 5000"
        ).fetchall()
    prontos: list[tuple[str, str, int]] = []
    for i in range(0, len(pendentes), LOTE_EMBEDDINGS):
        if time.monotonic() > parar_em:
            break
        lote = pendentes[i : i + LOTE_EMBEDDINGS]
        vetores = embeddings.gerar_documentos([t for _id, t in lote], dimensoes=256)
        prontos += [
            ("[" + ",".join(map(str, v)) + "]", nome_modelo, id_trecho)
            for v, (id_trecho, _t) in zip(vetores, lote, strict=True)
        ]
    if prontos:
        with psycopg.connect(url_producao, connect_timeout=30) as prod, prod.cursor() as cur:
            cur.executemany(
                "UPDATE trechos SET embedding_256 = %s::halfvec(256), modelo_embedding = %s "
                "WHERE id = %s",
                prontos,
            )
    return len(prontos)


def copiar_novos(url_local: str, url_producao: str, max_id_marcador: int,
                 resultados: dict[str, ResultadoRemoto], limite_bytes: int,
                 faixas: list[tuple[str, int]] | None = None,
                 incompletos: frozenset[int] = frozenset()) -> dict[str, Any]:
    resumo: dict[str, Any] = {}
    with psycopg.connect(url_local) as local, \
            psycopg.connect(url_producao, connect_timeout=30) as prod:
        tamanho = int(prod.execute("SELECT pg_database_size(current_database())").fetchone()[0])
        resumo["tamanho_antes_bytes"] = tamanho
        if tamanho > limite_bytes:
            raise RuntimeError(
                f"banco de produção com {tamanho // 2**20} MB, acima do limite de "
                f"{limite_bytes // 2**20} MB; nada foi gravado"
            )
        prod.commit()

        col_d = _colunas_comuns(local, prod, "diarios")
        col_p = _colunas_comuns(local, prod, "paginas", excluir=("id", "diario_id"))
        col_t = _colunas_comuns(local, prod, "trechos", excluir=("id", "pagina_id"))
        ins_d = _insert_sql("diarios", col_d,
                            "ON CONFLICT (territorio_id, data, hash) DO NOTHING", True)
        ins_p = _insert_sql("paginas", [("diario_id", "bigint")] + col_p, retornar_id=True)
        ins_t = _insert_sql("trechos", [("pagina_id", "bigint")] + col_t)

        novos = local.execute(
            f"SELECT id, fonte, {_select_texto(col_d)} FROM diarios WHERE id > %s "
            "AND NOT (id = ANY(%s)) ORDER BY id",
            (max_id_marcador, sorted(incompletos)),
        ).fetchall()
        for id_local, fonte, *valores in novos:
            res = resultados.get(_fonte_do_id(id_local, faixas or []) or fonte)
            with prod.transaction():
                linha = prod.execute(ins_d, valores).fetchone()
                if linha is None:
                    if res:
                        res.repetidos_producao += 1
                    continue
                id_prod = linha[0]
                paginas = local.execute(
                    f"SELECT id, {_select_texto(col_p)} FROM paginas WHERE diario_id = %s",
                    (id_local,),
                ).fetchall()
                for id_pag_local, *vals_p in paginas:
                    id_pag_prod = prod.execute(ins_p, [id_prod, *vals_p]).fetchone()[0]
                    trechos = local.execute(
                        f"SELECT {_select_texto(col_t)} FROM trechos WHERE pagina_id = %s",
                        (id_pag_local,),
                    ).fetchall()
                    if trechos:
                        with prod.cursor() as cur:
                            cur.executemany(ins_t, [[id_pag_prod, *t] for t in trechos])
            if res:
                res.gravados_producao += 1

        limpeza = limpar_diarios_antigos(prod, dias=JANELA_DIAS)
        prod.commit()
        resumo["limpeza"] = {"diarios": limpeza.diarios, "trechos": limpeza.trechos,
                             "corte": limpeza.data_corte.isoformat()}
        resumo["pedidos_atendidos"] = list(marcar_pedidos_atendidos(prod))
        prod.commit()
        resumo["tamanho_depois_bytes"] = int(
            prod.execute("SELECT pg_database_size(current_database())").fetchone()[0]
        )
    return resumo


def registrar_execucao(url_producao: str, resultados: dict[str, ResultadoRemoto],
                       resumo: dict[str, Any], erro_geral: str | None) -> None:
    relatorio = {
        "origem": ORIGEM,
        "fontes": {
            f: {"ok": r.ok, "desde": r.inicio.isoformat(), "ate": r.fim.isoformat(),
                "gravados": r.gravados_producao, "erro": r.erro}
            for f, r in resultados.items()
        },
        **{k: v for k, v in resumo.items() if k != "pedidos_atendidos"},
    }
    inicio = min(r.inicio for r in resultados.values())
    fim = max(r.fim for r in resultados.values())
    todas_ok = all(r.ok for r in resultados.values()) and erro_geral is None
    with psycopg.connect(url_producao, connect_timeout=30) as prod:
        prod.execute(
            """
            INSERT INTO execucoes_coleta
                (status, data_inicio, data_fim, busca, relatorio, erro, finalizado_em)
            VALUES (%s, %s, %s, %s, %s::jsonb, %s, NOW())
            """,
            ("concluida" if todas_ok else "erro", inicio, fim, ORIGEM,
             json.dumps(relatorio, ensure_ascii=False), erro_geral),
        )


# ---------------------------------------------------------------------------


def _tabela(resultados: dict[str, ResultadoRemoto], resumo: dict[str, Any]) -> str:
    linhas = [
        "| Fonte | Período | Coletados | Gravados no Neon | Já existiam | Situação |",
        "|---|---|---|---|---|---|",
    ]
    for r in resultados.values():
        situacao = "ok" if r.ok else f"erro: {r.erro}"
        linhas.append(
            f"| {r.fonte} | {r.inicio:%d/%m} a {r.fim:%d/%m} | {r.novos_coletados} | "
            f"{r.gravados_producao} | {r.repetidos_producao} | {situacao} |"
        )
    if "tamanho_depois_bytes" in resumo:
        lim = resumo.get("limpeza", {})
        linhas.append("")
        linhas.append(
            f"Banco: {resumo['tamanho_depois_bytes'] / 2**20:.0f} MB. "
            f"Limpeza (antes de {lim.get('corte')}): {lim.get('diarios', 0)} diário(s), "
            f"{lim.get('trechos', 0)} trecho(s)."
        )
    return "\n".join(linhas)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Coleta diária para o Neon (GitHub Actions).")
    parser.add_argument("--fontes", default=",".join(FONTES))
    parser.add_argument("--desativadas", default=os.environ.get("FONTES_DESATIVADAS", ""),
                        help="Fontes a pular (ex.: uma que bloqueou o GitHub).")
    parser.add_argument("--agendada", action="store_true",
                        help="Escolhe sozinha: a coleta do dia, se faltar; senão, um bloco do histórico.")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    for ruidoso in ("httpx", "httpcore", "urllib3", "sentence_transformers", "huggingface_hub"):
        logging.getLogger(ruidoso).setLevel(logging.WARNING)

    url_producao = os.environ.get("PRODUCAO_DATABASE_URL", "").strip()
    url_local = os.environ.get("DATABASE_URL", "").strip()
    if not url_producao or not url_local:
        print("Erro: defina PRODUCAO_DATABASE_URL e DATABASE_URL (banco temporário).")
        return 1
    limite = int(os.environ.get("LIMITE_BANCO_BYTES", LIMITE_BYTES_PADRAO))

    desativadas = {f.strip() for f in args.desativadas.split(",") if f.strip()}
    fontes = [f.strip() for f in args.fontes.split(",") if f.strip() and f.strip() not in desativadas]
    hoje = hoje_fortaleza()
    inicio_minimo = hoje - timedelta(days=JANELA_DIAS - 1)

    t0 = time.monotonic()
    try:
        snap = ler_producao(url_producao, url_local, inicio_minimo)
    except Exception as erro:  # noqa: BLE001 - não imprime a mensagem (pode ter o endereço)
        print(f"Erro ao ler o banco de produção ({type(erro).__name__}). Nada foi coletado.")
        return 1
    logger.info("Leitura da produção levou %.1f s.", time.monotonic() - t0)

    if args.agendada:
        fontes = [f for f in fontes_da_vez(snap, hoje) if f not in desativadas]
        if not fontes:
            print("A coleta de hoje já foi feita e o histórico está completo. Nada a fazer.")
            return 0
    if "historico" in fontes and (
        not bloco_historico(snap.historico_desde, hoje) or snap.tamanho_bytes >= LIMITE_BYTES_HISTORICO
    ):
        print("Histórico completo ou sem espaço reservado para ele.")
        fontes.remove("historico")
        if not fontes:
            return 0

    resultados: dict[str, ResultadoRemoto] = {}
    faixas: list[tuple[str, int]] = []  # diários novos de cada fonte, pela faixa de ids locais
    for fonte in fontes:
        fim = hoje
        if fonte == "rotacao":
            inicio = hoje - timedelta(days=DIAS_REVEZAMENTO - 1)
        elif fonte == "maceio_historico":
            inicio = inicio_minimo
        elif fonte == "famup_retroativo":
            inicio, fim = periodo_retroativo_famup(hoje)
        elif fonte == "historico":
            inicio, fim = bloco_historico(snap.historico_desde, hoje) or (hoje, hoje)
        else:
            inicio = calcular_inicio(snap.ultima_boa.get(fonte), hoje)
        logger.info("Fonte %s: %s a %s.", fonte, inicio, fim)
        resultados[fonte] = coletar_fonte(fonte, inicio, fim, url_local)
        with psycopg.connect(url_local) as local:
            faixas.append((fonte, int(local.execute(
                "SELECT COALESCE(MAX(id), 0) FROM diarios").fetchone()[0])))

    with obter_conexao(url_local, timeout_segundos=10) as local:
        total = int(local.execute("SELECT COUNT(*) FROM trechos").fetchone()[0])
        logger.info("Gerando embeddings de %d trecho(s).", total)
        minutos = int(os.environ.get("MINUTOS_EMBEDDINGS", MINUTOS_EMBEDDINGS))
        indexados = indexar_pendentes(
            local,
            tamanho_lote=LOTE_EMBEDDINGS,
            parar_em=time.monotonic() + minutos * 60,
            ao_concluir_lote=lambda _n, feitos: (
                logger.info("Embeddings: %d de %d.", feitos, total) if feitos % 2048 < 256 else None
            ),
        )
        local.commit()
        incompletos = diarios_sem_vetor(local)
    logger.info("Embeddings gerados para %d trecho(s).", indexados)
    for id_local in incompletos:
        res = resultados.get(_fonte_do_id(id_local, faixas) or "")
        if res:
            # Não conta como coleta boa: a próxima execução volta a este período.
            res.ok, res.erro = False, "faltou tempo para parte dos diários (ficam para a próxima)"

    erro_geral: str | None = None
    resumo: dict[str, Any] = {}
    t1 = time.monotonic()
    try:
        resumo = copiar_novos(url_local, url_producao, snap.max_id_marcador, resultados, limite,
                              faixas, incompletos)
    except Exception as erro:  # noqa: BLE001
        # Erro de conexão pode trazer o endereço do banco: aí só o tipo é impresso.
        erro_geral = (type(erro).__name__ if isinstance(erro, psycopg.OperationalError)
                      else f"{type(erro).__name__}: {erro}")
        logger.error("Gravação na produção falhou: %s", erro_geral)
    if not erro_geral and not incompletos:
        try:
            resumo["vetores_completados"] = completar_vetores_producao(
                url_producao, time.monotonic() + 40 * 60
            )
            logger.info("Vetores completados na produção: %d.", resumo["vetores_completados"])
        except Exception as erro:  # noqa: BLE001 - tenta de novo amanhã
            logger.warning("Vetores pendentes não foram completados: %s", type(erro).__name__)
    resumo["segundos_gravando"] = round(time.monotonic() - t1, 1)
    try:
        registrar_execucao(url_producao, resultados, resumo, erro_geral)
    except Exception as erro:  # noqa: BLE001
        logger.error("Não consegui registrar a execução: %s", type(erro).__name__)
        erro_geral = erro_geral or "registro da execução falhou"

    texto = _tabela(resultados, resumo)
    print(texto)
    destino = os.environ.get("GITHUB_STEP_SUMMARY")
    if destino:
        with open(destino, "a", encoding="utf-8") as saida:
            saida.write("## Coleta diária\n\n" + texto + "\n")
            if erro_geral:
                saida.write(f"\n**Erro na gravação:** {erro_geral}\n")
            if desativadas:
                saida.write(f"\nFontes desativadas: {', '.join(sorted(desativadas))}\n")

    falhou = erro_geral is not None or any(
        not r.ok for fonte, r in resultados.items() if fonte not in FONTES_DE_REFORCO or len(resultados) == 1
    )
    return 1 if falhou else 0


if __name__ == "__main__":
    sys.exit(main())
