"""Detecção de município e UF citados na pergunta usando a tabela `municipios`."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

import psycopg

UFS_BRASIL: dict[str, str] = {
    "AC": "Acre",
    "AL": "Alagoas",
    "AM": "Amazonas",
    "AP": "Amapá",
    "BA": "Bahia",
    "CE": "Ceará",
    "DF": "Distrito Federal",
    "ES": "Espírito Santo",
    "GO": "Goiás",
    "MA": "Maranhão",
    "MG": "Minas Gerais",
    "MS": "Mato Grosso do Sul",
    "MT": "Mato Grosso",
    "PA": "Pará",
    "PB": "Paraíba",
    "PE": "Pernambuco",
    "PI": "Piauí",
    "PR": "Paraná",
    "RJ": "Rio de Janeiro",
    "RN": "Rio Grande do Norte",
    "RO": "Rondônia",
    "RR": "Roraima",
    "RS": "Rio Grande do Sul",
    "SC": "Santa Catarina",
    "SE": "Sergipe",
    "SP": "São Paulo",
    "TO": "Tocantins",
}

SIGLAS_UF: frozenset[str] = frozenset(UFS_BRASIL.keys())

MENSAGEM_SEM_DIARIOS = (
    "Ainda não temos os diários de {nome}/{uf}. Ele entrou na lista de pedidos."
)

# Palavras comuns em perguntas de concurso que também são nomes de município.
# Só são tratadas como município quando aparecem capitalizadas, com UF ou com prefixo explícito.
_MUNICIPIOS_HOMONIMOS_COMUNS: frozenset[str] = frozenset({"saude", "modelo"})

_PADRAO_IBGE = re.compile(r"^[0-9]{7}$")
_PADRAO_TOKEN = re.compile(r"[^\W_]+", re.UNICODE)
_PADRAO_SEPARADOR_UF = re.compile(r"^\s*[/,\-–—]\s*$")
_PREFIXOS_ESTADO = frozenset({"estado", "uf"})
_PREPOSICOES_LIGACAO = frozenset({"de", "do", "da"})
_PREFIXOS_MUNICIPIO = frozenset({"municipio", "cidade", "prefeitura"})


@dataclass(frozen=True)
class MunicipioInfo:
    """Metadados mínimos de um município carregado da tabela `municipios`."""

    codigo_ibge: str
    nome: str
    uf: str


@dataclass(frozen=True)
class DeteccaoMunicipio:
    """Resultado da etapa de interpretação geográfica da pergunta."""

    territorio_ids: list[str] | None
    uf: str | None
    municipio_sem_dados: MunicipioInfo | None
    detalhe: str


@dataclass(frozen=True)
class _Token:
    norm: str
    inicio: int
    fim: int
    original: str


@dataclass(frozen=True)
class _OcorrenciaMunicipio:
    inicio_idx: int
    fim_idx: int
    nome_norm: str
    candidatos: list[MunicipioInfo]
    eh_nome_de_uf: bool


def normalizar_nome(texto: str) -> str:
    """Remove acentos, converte para minúsculas e normaliza separadores."""
    sem_acentos = "".join(
        caractere
        for caractere in unicodedata.normalize("NFKD", texto)
        if not unicodedata.combining(caractere)
    )
    limpo = re.sub(r"[^\w]+", " ", sem_acentos.lower().replace("_", " "))
    return re.sub(r"\s+", " ", limpo).strip()


def _tokenizar(texto: str) -> list[_Token]:
    tokens: list[_Token] = []
    for match in _PADRAO_TOKEN.finditer(texto):
        original = match.group(0)
        norm = normalizar_nome(original)
        if norm:
            tokens.append(
                _Token(
                    norm=norm,
                    inicio=match.start(),
                    fim=match.end(),
                    original=original,
                )
            )
    return tokens


_NOMES_UF_TOKENS: dict[tuple[str, ...], str] = {
    tuple(normalizar_nome(nome).split()): sigla
    for sigla, nome in UFS_BRASIL.items()
}
_MAX_TOKENS_UF = max(len(chave) for chave in _NOMES_UF_TOKENS)


def validar_codigo_ibge(codigo: str) -> str:
    """Valida um código IBGE de 7 dígitos."""
    limpo = codigo.strip()
    if not _PADRAO_IBGE.fullmatch(limpo):
        raise ValueError("O campo 'municipio' deve ser um código IBGE de 7 dígitos.")
    return limpo


def validar_uf(uf: str) -> str:
    """Valida uma sigla de UF brasileira de 2 letras."""
    limpa = uf.strip().upper()
    if limpa not in SIGLAS_UF:
        raise ValueError("O campo 'uf' deve ser uma sigla de UF válida (ex.: AL, PB).")
    return limpa


def formatar_mensagem_sem_diarios(municipio: MunicipioInfo) -> str:
    """Monta a resposta padrão quando o município ainda não tem diários no banco."""
    return MENSAGEM_SEM_DIARIOS.format(nome=municipio.nome, uf=municipio.uf)


def municipio_tem_diarios(conexao: psycopg.Connection, territorio_id: str) -> bool:
    """Indica se há ao menos um diário gravado no banco para o código IBGE informado."""
    linha = conexao.execute(
        "SELECT 1 FROM diarios WHERE territorio_id = %s LIMIT 1",
        (territorio_id.strip(),),
    ).fetchone()
    return linha is not None


def _buscar_municipios_com_diarios(
    conexao: psycopg.Connection,
    codigos: list[str],
) -> set[str]:
    if not codigos:
        return set()
    linhas = conexao.execute(
        "SELECT DISTINCT territorio_id FROM diarios WHERE territorio_id = ANY(%s)",
        (codigos,),
    ).fetchall()
    return {str(linha[0]) for linha in linhas}


def _carregar_indice_municipios(
    conexao: psycopg.Connection,
) -> tuple[dict[tuple[str, ...], list[MunicipioInfo]], int]:
    linhas = conexao.execute(
        "SELECT codigo_ibge, nome, uf FROM municipios ORDER BY codigo_ibge"
    ).fetchall()
    indice: dict[tuple[str, ...], list[MunicipioInfo]] = {}
    max_tokens = 1
    for codigo, nome, uf in linhas:
        chave = tuple(normalizar_nome(str(nome)).split())
        if not chave:
            continue
        info = MunicipioInfo(
            codigo_ibge=str(codigo),
            nome=str(nome),
            uf=str(uf).strip().upper(),
        )
        indice.setdefault(chave, []).append(info)
        if len(chave) > max_tokens:
            max_tokens = len(chave)
    return indice, max_tokens


def _precedido_por_estado(tokens: list[_Token], inicio_idx: int) -> bool:
    if inicio_idx >= 1 and tokens[inicio_idx - 1].norm in _PREFIXOS_ESTADO:
        return True
    if (
        inicio_idx >= 2
        and tokens[inicio_idx - 1].norm in _PREPOSICOES_LIGACAO
        and tokens[inicio_idx - 2].norm in _PREFIXOS_ESTADO
    ):
        return True
    return False


def _precedido_por_prefixo_municipio(tokens: list[_Token], inicio_idx: int) -> bool:
    if inicio_idx >= 1 and tokens[inicio_idx - 1].norm in _PREFIXOS_MUNICIPIO:
        return True
    if (
        inicio_idx >= 2
        and tokens[inicio_idx - 1].norm in _PREPOSICOES_LIGACAO
        and tokens[inicio_idx - 2].norm in _PREFIXOS_MUNICIPIO
    ):
        return True
    return False


def _separador_entre(texto: str, tok_a: _Token, tok_b: _Token) -> str:
    return texto[tok_a.fim : tok_b.inicio]


def _extrair_ufs_texto(
    texto: str,
    tokens: list[_Token],
) -> tuple[list[tuple[int, int, str]], set[tuple[int, int]]]:
    """Detecta nomes por extenso e siglas de UF no texto com seus intervalos de token."""
    achados: list[tuple[int, int, str]] = []
    spans_ocupados: set[tuple[int, int]] = set()
    n = len(tokens)

    # 1) Nomes por extenso (ex.: "Paraíba", "Rio Grande do Norte", "São Paulo").
    i = 0
    while i < n:
        casou = False
        for tam in range(min(_MAX_TOKENS_UF, n - i), 0, -1):
            chave = tuple(t.norm for t in tokens[i : i + tam])
            sigla = _NOMES_UF_TOKENS.get(chave)
            if sigla is None:
                continue
            # Evita confundir a preposição "para" (sem acento e minúscula) com o estado do Pará.
            if chave == ("para",):
                original = tokens[i].original
                tem_acento_ou_maiuscula = original != "para"
                if not tem_acento_ou_maiuscula and not _precedido_por_estado(tokens, i):
                    continue
            achados.append((i, i + tam, sigla))
            spans_ocupados.add((i, i + tam))
            i += tam
            casou = True
            break
        if not casou:
            i += 1

    # 2) Siglas de 2 letras (ex.: "PB", "AL", "SC").
    for idx, tok in enumerate(tokens):
        if any(ini <= idx < fim for ini, fim in spans_ocupados):
            continue
        if len(tok.original) != 2:
            continue
        sigla = tok.original.upper()
        if sigla not in SIGLAS_UF:
            continue

        # Aceita sempre em maiúsculas ("PB", "AL", "SE"); em minúsculas apenas se vier
        # explicitamente após "estado de/do/da", "uf" ou separador de local ("/pb", "- pb", ", pb").
        eh_maiuscula = tok.original == sigla
        eh_contexto_estado = _precedido_por_estado(tokens, idx)
        eh_apos_separador = idx >= 1 and bool(
            _PADRAO_SEPARADOR_UF.fullmatch(_separador_entre(texto, tokens[idx - 1], tok))
        )
        if eh_maiuscula or eh_contexto_estado or eh_apos_separador:
            achados.append((idx, idx + 1, sigla))
            spans_ocupados.add((idx, idx + 1))

    return achados, spans_ocupados


def _eh_municipio_valido_no_contexto(
    texto: str,
    tokens: list[_Token],
    inicio_idx: int,
    fim_idx: int,
    chave: tuple[str, ...],
    spans_uf: list[tuple[int, int, str]],
) -> bool:
    if len(chave) != 1 or chave[0] not in _MUNICIPIOS_HOMONIMOS_COMUNS:
        return True
    if tokens[inicio_idx].original[0].isupper():
        return True
    if _precedido_por_prefixo_municipio(tokens, inicio_idx):
        return True
    # Se houver uma UF logo depois (ex.: "saude/ba" ou "saude ba"), aceita mesmo em minúsculas.
    for uf_ini, _uf_fim, _sigla in spans_uf:
        if uf_ini == fim_idx:
            return True
    return False


def _extrair_ocorrencias_municipios(
    texto: str,
    tokens: list[_Token],
    indice: dict[tuple[str, ...], list[MunicipioInfo]],
    max_tokens: int,
    spans_uf: list[tuple[int, int, str]],
) -> list[_OcorrenciaMunicipio]:
    """Encontra nomes inteiros de municípios priorizando a correspondência mais longa."""
    ocorrencias: list[_OcorrenciaMunicipio] = []
    n = len(tokens)
    i = 0
    while i < n:
        casou = False
        limite_tam = min(max_tokens, n - i)
        for tam in range(limite_tam, 0, -1):
            chave = tuple(t.norm for t in tokens[i : i + tam])
            candidatos = indice.get(chave)
            if not candidatos:
                continue
            if not _eh_municipio_valido_no_contexto(texto, tokens, i, i + tam, chave, spans_uf):
                continue
            eh_nome_de_uf = chave in _NOMES_UF_TOKENS
            ocorrencias.append(
                _OcorrenciaMunicipio(
                    inicio_idx=i,
                    fim_idx=i + tam,
                    nome_norm=" ".join(chave),
                    candidatos=candidatos,
                    eh_nome_de_uf=eh_nome_de_uf,
                )
            )
            i += tam
            casou = True
            break
        if not casou:
            i += 1
    return ocorrencias


def _uf_associada_a_ocorrencia(
    ocorrencia: _OcorrenciaMunicipio,
    ufs_texto: list[tuple[int, int, str]],
) -> str | None:
    """Escolhe a UF mais provável associada a uma ocorrência de município."""
    if not ufs_texto:
        return None
    # Ignora o próprio span quando o nome da cidade coincide com o nome do estado (ex.: São Paulo).
    outras_ufs = [
        (ini, fim, sigla)
        for ini, fim, sigla in ufs_texto
        if not (ini == ocorrencia.inicio_idx and fim == ocorrencia.fim_idx)
    ]
    if not outras_ufs:
        return None
    # Prefere UF imediatamente após o nome do município (ex.: "Santa Luzia/PB").
    for ini, _fim, sigla in outras_ufs:
        if ini == ocorrencia.fim_idx:
            return sigla
    return outras_ufs[0][2]


def _resolver_municipio_unico(
    conexao: psycopg.Connection,
    candidatos: list[MunicipioInfo],
    *,
    uf_filtro: str | None,
    origem_detalhe: str,
) -> DeteccaoMunicipio:
    """Resolve uma lista de candidatos do mesmo nome para um único município ou ambiguidade."""
    if uf_filtro is not None:
        filtrados = [c for c in candidatos if c.uf == uf_filtro]
        if len(filtrados) == 1:
            escolhido = filtrados[0]
            if not municipio_tem_diarios(conexao, escolhido.codigo_ibge):
                return DeteccaoMunicipio(
                    territorio_ids=[escolhido.codigo_ibge],
                    uf=escolhido.uf,
                    municipio_sem_dados=escolhido,
                    detalhe=f"município: {escolhido.nome}/{escolhido.uf} (sem diários no banco)",
                )
            return DeteccaoMunicipio(
                territorio_ids=[escolhido.codigo_ibge],
                uf=escolhido.uf,
                municipio_sem_dados=None,
                detalhe=f"{origem_detalhe}: {escolhido.nome}/{escolhido.uf}",
            )
        if not filtrados:
            nome_ref = candidatos[0].nome
            return DeteccaoMunicipio(
                territorio_ids=None,
                uf=uf_filtro,
                municipio_sem_dados=None,
                detalhe=f"município {nome_ref} não encontrado em {uf_filtro}; filtro apenas por UF {uf_filtro}",
            )
        candidatos = filtrados

    if len(candidatos) == 1:
        escolhido = candidatos[0]
        if not municipio_tem_diarios(conexao, escolhido.codigo_ibge):
            return DeteccaoMunicipio(
                territorio_ids=[escolhido.codigo_ibge],
                uf=escolhido.uf,
                municipio_sem_dados=escolhido,
                detalhe=f"município: {escolhido.nome}/{escolhido.uf} (sem diários no banco)",
            )
        return DeteccaoMunicipio(
            territorio_ids=[escolhido.codigo_ibge],
            uf=escolhido.uf,
            municipio_sem_dados=None,
            detalhe=f"{origem_detalhe}: {escolhido.nome}/{escolhido.uf}",
        )

    # Nome ambíguo (mesmo nome em vários estados, sem UF): prefere o que tem dados no banco.
    codigos = [c.codigo_ibge for c in candidatos]
    com_dados = _buscar_municipios_com_diarios(conexao, codigos)
    escolhidos_com_dados = [c for c in candidatos if c.codigo_ibge in com_dados]

    nome_ref = candidatos[0].nome
    if len(escolhidos_com_dados) == 1:
        escolhido = escolhidos_com_dados[0]
        return DeteccaoMunicipio(
            territorio_ids=[escolhido.codigo_ibge],
            uf=escolhido.uf,
            municipio_sem_dados=None,
            detalhe=(
                f"município ambíguo ({nome_ref}); escolhido "
                f"{escolhido.nome}/{escolhido.uf} por ter dados no banco"
            ),
        )

    if len(escolhidos_com_dados) == 0:
        return DeteccaoMunicipio(
            territorio_ids=None,
            uf=uf_filtro,
            municipio_sem_dados=None,
            detalhe=(
                f"município ambíguo ({nome_ref}): nenhum com dados no banco; "
                "sem filtro de município"
            ),
        )

    return DeteccaoMunicipio(
        territorio_ids=None,
        uf=uf_filtro,
        municipio_sem_dados=None,
        detalhe=(
            f"município ambíguo ({nome_ref}): {len(escolhidos_com_dados)} com dados no banco; "
            "sem filtro de município"
        ),
    )


def detectar_municipio_e_uf(
    conexao: psycopg.Connection,
    pergunta: str,
    *,
    municipio_codigo: str | None = None,
    uf_informada: str | None = None,
) -> DeteccaoMunicipio:
    """Detecta município e UF a partir dos parâmetros explícitos ou do texto da pergunta."""
    uf_fixa = validar_uf(uf_informada) if uf_informada is not None else None

    if municipio_codigo is not None:
        codigo = validar_codigo_ibge(municipio_codigo)
        linha = conexao.execute(
            "SELECT codigo_ibge, nome, uf FROM municipios WHERE codigo_ibge = %s",
            (codigo,),
        ).fetchone()
        if linha is None:
            raise ValueError("Município não encontrado para o código IBGE informado.")
        info = MunicipioInfo(
            codigo_ibge=str(linha[0]),
            nome=str(linha[1]),
            uf=str(linha[2]).strip().upper(),
        )
        if uf_fixa is not None and info.uf != uf_fixa:
            raise ValueError("O código IBGE informado não pertence à UF informada.")
        if not municipio_tem_diarios(conexao, info.codigo_ibge):
            return DeteccaoMunicipio(
                territorio_ids=[info.codigo_ibge],
                uf=info.uf,
                municipio_sem_dados=info,
                detalhe=f"município informado: {info.nome}/{info.uf} (sem diários no banco)",
            )
        return DeteccaoMunicipio(
            territorio_ids=[info.codigo_ibge],
            uf=info.uf,
            municipio_sem_dados=None,
            detalhe=f"município informado: {info.nome}/{info.uf}",
        )

    tokens = _tokenizar(pergunta)
    if not tokens:
        if uf_fixa is not None:
            return DeteccaoMunicipio(None, uf_fixa, None, f"UF informada: {uf_fixa}")
        return DeteccaoMunicipio(None, None, None, "sem filtro de município")

    ufs_texto, _ = _extrair_ufs_texto(pergunta, tokens)
    indice, max_tokens = _carregar_indice_municipios(conexao)
    if not indice:
        uf_final = uf_fixa or (ufs_texto[0][2] if ufs_texto else None)
        if uf_final is not None:
            origem = "UF informada" if uf_fixa is not None else "UF"
            return DeteccaoMunicipio(None, uf_final, None, f"{origem}: {uf_final}")
        return DeteccaoMunicipio(None, None, None, "sem filtro de município")

    ocorrencias = _extrair_ocorrencias_municipios(
        pergunta,
        tokens,
        indice,
        max_tokens,
        ufs_texto,
    )

    # Remove ocorrências marcadas explicitamente como estado (ex.: "estado de São Paulo").
    ocorrencias_filtradas = [
        occ
        for occ in ocorrencias
        if not (occ.eh_nome_de_uf and _precedido_por_estado(tokens, occ.inicio_idx))
    ]

    # Se há outro município além de um nome que também é UF (ex.: "Campinas, São Paulo"),
    # trata o nome da UF como filtro de UF e mantém "Campinas".
    nao_uf = [occ for occ in ocorrencias_filtradas if not occ.eh_nome_de_uf]
    if nao_uf:
        ocorrencias_filtradas = nao_uf

    if not ocorrencias_filtradas:
        uf_final = uf_fixa or (ufs_texto[0][2] if ufs_texto else None)
        if uf_final is not None:
            origem = "UF informada" if uf_fixa is not None else "UF"
            return DeteccaoMunicipio(None, uf_final, None, f"{origem}: {uf_final}")
        return DeteccaoMunicipio(None, None, None, "sem filtro de município")

    # Agrupa pelo nome normalizado para não confundir repetição do mesmo município com ambiguidade.
    nomes_distintos = {occ.nome_norm for occ in ocorrencias_filtradas}
    if len(nomes_distintos) > 1:
        return DeteccaoMunicipio(
            territorio_ids=None,
            uf=uf_fixa,
            municipio_sem_dados=None,
            detalhe="múltiplos municípios citados; sem filtro de município",
        )

    ocorrencia = ocorrencias_filtradas[0]
    uf_detectada = uf_fixa or _uf_associada_a_ocorrencia(ocorrencia, ufs_texto)
    return _resolver_municipio_unico(
        conexao,
        ocorrencia.candidatos,
        uf_filtro=uf_detectada,
        origem_detalhe="município",
    )
