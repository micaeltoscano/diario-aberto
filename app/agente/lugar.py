"""Descobre de qual cidade ou estado a pessoa está falando, mesmo com erro de digitação.

A decisão é sempre do código, com a tabela `municipios`. As cidades sugeridas pelo LLM são só
uma pista: valem apenas se parecerem com algo que a pessoa escreveu.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import psycopg

from app.agente.municipio import (
    _MUNICIPIOS_HOMONIMOS_COMUNS,
    UFS_BRASIL,
    MunicipioInfo,
    _buscar_municipios_com_diarios,
    _carregar_indice_municipios,
    _extrair_ufs_texto,
    _precedido_por_estado,
    _precedido_por_prefixo_municipio,
    _tokenizar,
    normalizar_nome,
    validar_codigo_ibge,
    validar_uf,
)

TERRITORIO_UNIAO = "BR"

Indice = dict[tuple[str, ...], list[MunicipioInfo]]

# Palavras do dia a dia (ou da linguagem dos editais) que também são nomes de município.
_PALAVRAS_COMUNS: frozenset[str] = _MUNICIPIOS_HOMONIMOS_COMUNS | frozenset(
    """acao alegre alegria aluminio angulo armazem barra campanha capitao caridade central centenario
    concordia condado conde consolacao contagem contenda corrente cortes cristal cruz cruzeiro
    delta descanso desterro diamante divino encanto escada esplanada estacao esteio estreito fama
    faro feliz franca fundao gentil gloria graca harmonia horizonte imperatriz inocencia jardim
    lagoa laje leme liberdade logradouro luz marco meridiano messias milha moeda montanha morros
    ouro painel panorama paraiso passagem passos patrocinio paulista paz penha perola piedade
    planalto portao posse pote prado prata primavera princesa promissao realeza redencao
    regeneracao registro riqueza roteiro seara serio socorro solidao sombrio sorriso sumidouro
    talisma touros trindade uniao valente vereda machado pilar rosario colinas reserva brasileira datas
    propria marcacao sonora independencia placas assuncao pendencias sossego tesouro custodia
    combinado""".split()
)

# Apelidos usados no dia a dia. A chave é comparada sem acento e em minúsculas.
_APELIDOS: dict[tuple[str, ...], tuple[str, str]] = {
    ("jampa",): ("João Pessoa", "PB"),
    ("jp",): ("João Pessoa", "PB"),
    ("j", "pessoa"): ("João Pessoa", "PB"),
    ("campina",): ("Campina Grande", "PB"),
    ("sampa",): ("São Paulo", "SP"),
    ("floripa",): ("Florianópolis", "SC"),
    ("bh",): ("Belo Horizonte", "MG"),
    ("beaga",): ("Belo Horizonte", "MG"),
    ("belo", "horizonti"): ("Belo Horizonte", "MG"),
    ("poa",): ("Porto Alegre", "RS"),
    ("bsb",): ("Brasília", "DF"),
    ("ssa",): ("Salvador", "BA"),
    ("rj", "capital"): ("Rio de Janeiro", "RJ"),
    ("sp", "capital"): ("São Paulo", "SP"),
    ("goiania",): ("Goiânia", "GO"),
}
_ABREVIACOES = {"sta": "santa", "sto": "santo", "s": "sao", "gde": "grande", "dto": "distrito"}

# Siglas que, em minúsculas, não se confundem com palavras do português.
_SIGLAS_SEGURAS = frozenset(
    {"ba", "ce", "df", "mg", "ms", "mt", "pb", "pe", "pi", "rj", "rn", "rs", "sc", "sp"}
)
_PREPOSICOES_LUGAR = frozenset({"em", "no", "na", "do", "da", "de"})
_GATILHOS = frozenset(
    """em no na nos nas do da de dos das pra para por perto cidade prefeitura municipio camara
    guarda concurso concursos vaga vagas selecao seletivo aqui moro sou""".split()
)
# Palavras que nunca fazem parte de um nome de cidade digitado errado.
_NAO_CIDADE = frozenset(
    """concurso concursos publico publica vaga vagas selecao processo seletivo edital editais prova
    provas inscricao inscricoes professor professora professores enfermeiro enfermagem medico medicina
    guarda municipal municipio prefeitura camara cidade estado estadual federal governo saude educacao
    escola escolas tecnico auxiliar motorista estagio estagiario salario resultado convocacao
    nomeacao aberto aberta abertos abertas hoje ontem semana mes ano janeiro fevereiro marco abril
    maio junho julho agosto setembro outubro novembro dezembro trabalho emprego area cargo nivel medio
    superior fundamental posse contrato taxa data local quando onde como qual quais quanto quem minha
    meu minhas meus aqui uma um uns umas que para pra pro pela pelo com sem por tem ter ser esse essa
    este esta isso todo toda todos todas algum alguma pessoa pessoas brasil diario oficial diarios
    receita bolo tecnologia informatica direito engenharia psicologia administracao agente comunitario
    policia civil militar bombeiro bombeiros banco""".split()
)
_ESTADOS_QUE_SAO_CIDADE = frozenset({"SP", "RJ"})
_PADRAO_FEDERAL = re.compile(
    r"\b(?:federal|federais|governo federal|da uniao|dou|diario oficial da uniao|ministerio)\b"
)


@dataclass
class Lugar:
    """De onde a pergunta fala e o que o banco tem desse lugar."""

    territorio_ids: list[str] | None = None
    uf: str | None = None
    # "professor na PB ou em AL": mais de um estado e nenhuma cidade.
    ufs: list[str] = field(default_factory=list)
    com_dados: list[MunicipioInfo] = field(default_factory=list)
    sem_dados: list[MunicipioInfo] = field(default_factory=list)
    # Nome repetido em vários estados, sem diários de nenhum.
    ambigua_sem_dados: list[MunicipioInfo] = field(default_factory=list)
    desconhecidas: list[str] = field(default_factory=list)
    federal: bool = False
    # "concurso no nordeste": vira a lista de cidades com diários na região.
    regiao: str = ""
    notas: list[str] = field(default_factory=list)

    @property
    def informado(self) -> bool:
        return bool(
            self.com_dados
            or self.sem_dados
            or self.ambigua_sem_dados
            or self.desconhecidas
            or self.uf
            or self.ufs
            or self.federal
            or self.regiao
        )

    @property
    def cidade_sem_resposta(self) -> bool:
        """A pessoa citou cidade, mas nenhuma delas tem diários aqui."""
        citou = self.sem_dados or self.ambigua_sem_dados or self.desconhecidas
        return bool(citou) and not self.com_dados

    def descrever(self) -> str:
        """Nome do lugar pesquisado para as mensagens (ex.: "de Maceió/AL")."""
        if self.com_dados:
            return "de " + juntar([f"{m.nome}/{m.uf}" for m in self.com_dados])
        if self.regiao:
            return f"da região {self.regiao}"
        if self.federal:
            return "da União"
        if self.ufs:
            return "dos estados " + juntar([NOMES_COM_ARTIGO[u] for u in self.ufs])
        if self.uf:
            return f"do estado {NOMES_COM_ARTIGO[self.uf]}"
        return "que tenho"

    def detalhe(self) -> str:
        partes = []
        for rotulo, itens in (
            ("com dados", self.com_dados),
            ("sem dados", self.sem_dados),
            ("ambígua sem dados", self.ambigua_sem_dados),
        ):
            if itens:
                partes.append(f"{rotulo}: " + ", ".join(f"{m.nome}/{m.uf}" for m in itens[:4]))
        if self.desconhecidas:
            partes.append(f"{len(self.desconhecidas)} cidade(s) desconhecida(s)")
        if self.federal:
            partes.append("União")
        if self.uf or self.ufs:
            partes.append("UF " + ", ".join(self.ufs or [str(self.uf)]))
        return "; ".join(partes) or "sem lugar na pergunta"


_ARTIGO = {
    "AL": "de", "GO": "de", "MG": "de", "MT": "de", "MS": "de", "PE": "de", "RO": "de",
    "RR": "de", "SC": "de", "SE": "de", "SP": "de", "BA": "da", "PB": "da",
}
NOMES_COM_ARTIGO: dict[str, str] = {
    sigla: f"{_ARTIGO.get(sigla, 'do')} {nome}" for sigla, nome in UFS_BRASIL.items()
}


_REGIOES = {
    "norte": ("Norte", "AC AM AP PA RO RR TO"),
    "nordeste": ("Nordeste", "AL BA CE MA PB PE PI RN SE"),
    "sudeste": ("Sudeste", "ES MG RJ SP"),
    "sul": ("Sul", "PR RS SC"),
    "centro oeste": ("Centro-Oeste", "DF GO MS MT"),
    "centroeste": ("Centro-Oeste", "DF GO MS MT"),
}
_PADRAO_REGIAO = re.compile(r"\b(?:no|do|regiao|pelo) (norte|nordeste|sudeste|sul|centro oeste|centroeste)\b")


def _regiao_citada(conexao: psycopg.Connection, norm: list[str]) -> Lugar | None:
    achado = _PADRAO_REGIAO.search(" ".join(norm))
    if not achado:
        return None
    nome, ufs = _REGIOES[achado.group(1)]
    linhas = conexao.execute(
        "SELECT DISTINCT territorio_id FROM diarios WHERE uf = ANY(%s)", (ufs.split(),)
    ).fetchall()
    return Lugar(regiao=nome, territorio_ids=[str(i) for (i,) in linhas]) if linhas else None


def juntar(itens: list[str]) -> str:
    """Lista em português: "a", "a e b", "a, b e c"."""
    if len(itens) <= 1:
        return "".join(itens)
    return ", ".join(itens[:-1]) + " e " + itens[-1]


def distancia(a: str, b: str, teto: int) -> int:
    """Distância de edição com troca de letras vizinhas; para quando passa do teto."""
    if abs(len(a) - len(b)) > teto:
        return teto + 1
    antes: list[int] = []
    atual = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        nova = [i]
        for j, cb in enumerate(b, 1):
            valor = min(atual[j] + 1, nova[j - 1] + 1, atual[j - 1] + (ca != cb))
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                valor = min(valor, antes[j - 2] + 1)
            nova.append(valor)
        if min(nova) > teto:
            return teto + 1
        antes, atual = atual, nova
    return atual[-1]


def _teto_erros(tamanho: int) -> int:
    if tamanho < 5:
        return 0
    if tamanho < 8:
        return 1
    return 2 if tamanho < 15 else 3


def _achar_parecida(nome: str, indice: Indice, folga: int = 0) -> tuple[str, ...] | None:
    """Cidade de nome mais parecido, ignorando espaços; None se nada estiver perto."""
    alvo = nome.replace(" ", "")
    teto = _teto_erros(len(alvo))
    if teto == 0:
        return None
    melhor: tuple[int, tuple[str, ...]] | None = None
    for chave in indice:
        candidato = "".join(chave)
        if candidato[0] != alvo[0]:
            continue
        d = distancia(alvo, candidato, teto + folga)
        if d <= teto + folga and (melhor is None or d < melhor[0]):
            melhor = (d, chave)
    return melhor[1] if melhor else None


def _parece_com_pergunta(nome: str, tokens: list[str]) -> bool:
    """Confere se a cidade sugerida pelo LLM lembra algo escrito na pergunta."""
    alvo = nome.replace(" ", "")
    n_alvo = len(nome.split())
    teto = max(1, len(alvo) // 4)
    for tam in range(1, n_alvo + 2):
        for i in range(len(tokens) - tam + 1):
            if distancia("".join(tokens[i : i + tam]), alvo, teto) <= teto:
                return True
    return False


def _preparar_texto(pergunta: str) -> str:
    """Tira a caixa alta de quem escreve tudo em maiúsculas e abre abreviações comuns."""
    letras = [c for c in pergunta if c.isalpha()]
    if len(letras) > 6 and sum(c.isupper() for c in letras) / len(letras) > 0.8:
        pergunta = pergunta.lower()
    return re.sub(
        r"\b(sta|sto|s|gde)\b\.?(?=\s+\w)",
        lambda m: _ABREVIACOES[m.group(1).lower()],
        pergunta,
        flags=re.IGNORECASE,
    )


def _ufs_do_texto(texto: str, tokens: list, fins_cidade: dict[int, set[str]]) -> list[tuple[int, int, str]]:
    """UFs citadas, aceitando também siglas em minúsculas quando não há dúvida."""
    achados, ocupados = _extrair_ufs_texto(texto, tokens)
    for i, tok in enumerate(tokens):
        if any(a <= i < b for a, b in ocupados) or len(tok.norm) != 2:
            continue
        sigla = tok.norm.upper()
        if sigla not in UFS_BRASIL:
            continue
        # "itaporanga pb": a sigla logo depois da cidade só vale se existir cidade assim lá.
        depois_cidade = sigla in fins_cidade.get(i, set())
        depois_preposicao = (
            i >= 1
            and tokens[i - 1].norm in _PREPOSICOES_LUGAR
            and (tok.norm in _SIGLAS_SEGURAS or i == len(tokens) - 1)
        )
        if depois_cidade or depois_preposicao or tok.norm in _SIGLAS_SEGURAS:
            achados.append((i, i + 1, sigla))
    # "pb ou al", "rs e sc": a segunda sigla vale por estar ligada a um estado.
    for fim in {b for _a, b, _s in achados}:
        if fim + 1 < len(tokens) and tokens[fim].norm in ("ou", "e"):
            sigla = tokens[fim + 1].norm.upper()
            if sigla in UFS_BRASIL and not any(x == fim + 1 for x, _b, _s in achados):
                achados.append((fim + 1, fim + 2, sigla))
    if not achados:
        # Nome de estado com erro de digitação ("pernanbuco", "santa catarna").
        for sigla, nome in UFS_BRASIL.items():
            alvo = normalizar_nome(nome).replace(" ", "")
            if len(alvo) < 7:
                continue
            tam = len(nome.split())
            for i in range(len(tokens) - tam + 1):
                junto = "".join(t.norm for t in tokens[i : i + tam])
                if junto[0] == alvo[0] and distancia(junto, alvo, 1) <= 1:
                    achados.append((i, i + tam, sigla))
    return sorted(achados)


def _cidade_comum_vale(tokens: list, i: int, chave: tuple[str, ...], ufs: list, fim: int) -> bool:
    if len(chave) != 1 or chave[0] not in _PALAVRAS_COMUNS:
        return True
    if any(a == fim for a, _b, _s in ufs) or _precedido_por_prefixo_municipio(tokens, i):
        return True
    if i >= 1 and tokens[i - 1].norm == "em":
        return True
    return i >= 1 and tokens[i].original[0].isupper()


def resolver_lugar(
    conexao: psycopg.Connection,
    pergunta: str,
    *,
    municipio_codigo: str | None = None,
    uf_informada: str | None = None,
    cidades_llm: list[str] | None = None,
) -> Lugar:
    """Transforma o que a pessoa escreveu (e o filtro da tela) em filtro de busca.

    `cidades_llm=None` significa que o LLM não ajudou: aí o código tenta sozinho corrigir
    nomes digitados errado, com mais cuidado.
    """
    uf_fixa = validar_uf(uf_informada) if uf_informada is not None else None
    fixo: MunicipioInfo | None = None
    if municipio_codigo is not None:
        linha = conexao.execute(
            "SELECT codigo_ibge, nome, uf FROM municipios WHERE codigo_ibge = %s",
            (validar_codigo_ibge(municipio_codigo),),
        ).fetchone()
        if linha is None:
            raise ValueError("Município não encontrado para o código IBGE informado.")
        fixo = MunicipioInfo(str(linha[0]), str(linha[1]), str(linha[2]).strip().upper())
        if uf_fixa is not None and fixo.uf != uf_fixa:
            raise ValueError("O código IBGE informado não pertence à UF informada.")

    texto = _preparar_texto(pergunta)
    tokens = _tokenizar(texto)
    norm = [t.norm for t in tokens]
    indice, max_tokens = _carregar_indice_municipios(conexao)

    # 1) Nomes exatos (sem acento e sem caixa) e apelidos.
    ocorrencias: list[tuple[int, int, str, list[MunicipioInfo]]] = []
    fins: dict[int, set[str]] = {}
    ufs_exatas, _ = _extrair_ufs_texto(texto, tokens)
    # "Catarina" dentro de "Santa Catarina" não é cidade; "São Paulo" inteiro continua valendo.
    nomes_estado = [(a, b) for a, b, _s in ufs_exatas if b - a > 1]
    i = 0
    while i < len(tokens):
        passo = 1
        for tam in range(min(max_tokens, len(tokens) - i), 0, -1):
            chave = tuple(norm[i : i + tam])
            candidatos = indice.get(chave)
            if any(a <= i and i + tam <= b and tam < b - a for a, b in nomes_estado):
                candidatos = None
            if candidatos:
                fins.setdefault(i + tam, set()).update(c.uf for c in candidatos)
                ocorrencias.append((i, i + tam, " ".join(chave), candidatos))
                passo = tam
                break
            apelido = _APELIDOS.get(chave)
            if apelido:
                nome, uf_ap = apelido
                achados = [
                    c for c in indice.get(tuple(normalizar_nome(nome).split()), []) if c.uf == uf_ap
                ]
                if achados:
                    fins.setdefault(i + tam, set()).add(uf_ap)
                    ocorrencias.append((i, i + tam, normalizar_nome(nome), achados))
                    passo = tam
                    break
        i += passo

    ufs = _ufs_do_texto(texto, tokens, fins) if indice else ufs_exatas
    if not ufs and not any(nome not in _PALAVRAS_COMUNS for _i, _f, nome, _c in ocorrencias):
        regiao = _regiao_citada(conexao, norm)
        if regiao:
            return regiao
    sugeridas = {normalizar_nome(c) for c in cidades_llm or []}
    siglas_por_nome = {normalizar_nome(n): s for s, n in UFS_BRASIL.items()}

    validas = []
    for ini, fim, nome, candidatos in ocorrencias:
        chave = tuple(nome.split())
        sigla_estado = siglas_por_nome.get(nome)
        if sigla_estado is not None:
            com_prefixo = _precedido_por_prefixo_municipio(tokens, ini)
            if _precedido_por_estado(tokens, ini):
                continue
            # "no tocantins" é o estado, não Tocantins/MG. São Paulo e Rio ficam com a cidade.
            if sigla_estado not in _ESTADOS_QUE_SAO_CIDADE and not com_prefixo:
                continue
        if nome not in sugeridas and not _cidade_comum_vale(tokens, ini, chave, ufs, fim):
            continue
        validas.append((ini, fim, nome, candidatos))
    nao_uf = [v for v in validas if v[2] not in siglas_por_nome]
    if nao_uf:
        validas = nao_uf  # "Campinas, São Paulo": São Paulo é o estado
    if len(validas) > 1:
        # "prazo de Posse em Maceió": palavra comum perde para uma cidade de verdade.
        fortes = [v for v in validas if v[2] not in _PALAVRAS_COMUNS or v[2] in sugeridas]
        validas = fortes or validas

    lugar = Lugar()
    cidades: dict[str, tuple[int, list[MunicipioInfo]]] = {}
    for ini, fim, nome, candidatos in validas:
        cidades.setdefault(nome, (fim, candidatos))

    # 2) Nomes digitados errado: pela pista do LLM ou, sem ele, só depois de palavra de lugar.
    ocupados = {k for ini, fim, _n, _c in validas for k in range(ini, fim)}
    ocupados |= {k for a, b, _s in ufs for k in range(a, b)}
    if cidades_llm is not None:
        for original in cidades_llm[:4]:
            nome = normalizar_nome(re.split(r"[/,(]", original)[0])
            if not nome or nome in cidades or nome in siglas_por_nome or nome in _NAO_CIDADE:
                continue
            if nome.upper() in UFS_BRASIL or not _parece_com_pergunta(nome, norm):
                continue
            if any(_teto_erros(len(nome)) and distancia(nome, c, 2) <= 2 for c in cidades):
                continue
            chave_p = tuple(nome.split())
            if chave_p not in indice:
                chave_p = _achar_parecida(nome, indice) or ()
            if not chave_p:
                if not cidades and all(p in norm for p in nome.split()):
                    lugar.desconhecidas.append(original.strip()[:60])
                continue
            novo = " ".join(chave_p)
            if novo not in cidades:
                cidades[novo] = (-1, indice[chave_p])
                if novo not in " ".join(norm):
                    lugar.notas.append(f"Entendi que você quis dizer {indice[chave_p][0].nome}.")
    elif not cidades:
        for k, tok in enumerate(norm):
            if tok not in _GATILHOS:
                continue
            for tam in range(min(4, len(norm) - k - 1), 0, -1):
                janela = norm[k + 1 : k + 1 + tam]
                if any(p in _NAO_CIDADE or p in _GATILHOS - {"de", "do", "da"} for p in janela):
                    continue
                if any(p in ocupados for p in range(k + 1, k + 1 + tam)):
                    continue
                chave_p = _achar_parecida(" ".join(janela), indice)
                if chave_p:
                    cidades[" ".join(chave_p)] = (-1, indice[chave_p])
                    lugar.notas.append(f"Entendi que você quis dizer {indice[chave_p][0].nome}.")
                    break
            if cidades:
                break

    # 3) Casa cada cidade com o estado citado e com o que existe no banco.
    todos = [c.codigo_ibge for _f, cs in cidades.values() for c in cs]
    tem = _buscar_municipios_com_diarios(conexao, todos)
    for nome, (fim, candidatos) in cidades.items():
        uf_ref = next((s for a, _b, s in ufs if a == fim), None)
        if uf_ref is None and ufs and len({s for _a, _b, s in ufs}) == 1:
            uf_ref = ufs[0][2]
            if siglas_por_nome.get(nome) == uf_ref and candidatos[0].uf == uf_ref:
                uf_ref = None if len(candidatos) == 1 else uf_ref
        escolhidos = candidatos
        if uf_ref is not None:
            na_uf = [c for c in candidatos if c.uf == uf_ref]
            if na_uf:
                escolhidos = na_uf
            else:
                lugar.notas.append(
                    f"Não existe {candidatos[0].nome} {_em_estado(uf_ref)}. "
                    f"Existe {candidatos[0].nome}/{juntar([c.uf for c in candidatos[:4]])}."
                )
        elif uf_fixa is not None and any(c.uf == uf_fixa for c in candidatos):
            escolhidos = [c for c in candidatos if c.uf == uf_fixa]
        com = [c for c in escolhidos if c.codigo_ibge in tem]
        if com:
            lugar.com_dados.extend(com)
            if len(candidatos) > 1 and uf_ref is None and len(escolhidos) > 1:
                lugar.notas.append(
                    f"Existe mais de uma cidade chamada {candidatos[0].nome}. Usei "
                    f"{juntar([f'{c.nome}/{c.uf}' for c in com[:4]])}."
                )
        elif len(escolhidos) == 1:
            lugar.sem_dados.append(escolhidos[0])
        else:
            lugar.ambigua_sem_dados.extend(escolhidos)

    citadas = lugar.com_dados + lugar.sem_dados + lugar.ambigua_sem_dados
    if citadas or lugar.desconhecidas:
        if fixo and fixo.codigo_ibge not in {c.codigo_ibge for c in citadas}:
            lugar.notas.append(
                f"O filtro estava em {fixo.nome}/{fixo.uf}, mas usei a cidade da sua pergunta."
            )
        elif uf_fixa and citadas and uf_fixa not in {c.uf for c in citadas}:
            lugar.notas.append(
                f"O filtro estava em {uf_fixa}, mas usei a cidade da sua pergunta."
            )
        if lugar.com_dados:
            lugar.territorio_ids = [c.codigo_ibge for c in lugar.com_dados]
        return lugar

    if fixo is not None:
        if _buscar_municipios_com_diarios(conexao, [fixo.codigo_ibge]):
            lugar.com_dados = [fixo]
            lugar.territorio_ids = [fixo.codigo_ibge]
        else:
            lugar.sem_dados = [fixo]
        return lugar

    siglas = {s for _a, _b, s in ufs}
    if len(siglas) == 1:
        lugar.uf = siglas.pop()
    elif siglas:
        lugar.ufs = sorted(siglas)[:3]
    elif not siglas and uf_fixa:
        lugar.uf = uf_fixa
    elif not siglas and _PADRAO_FEDERAL.search(" ".join(norm)):
        lugar.federal = True
        lugar.territorio_ids = [TERRITORIO_UNIAO]
    return lugar


def _em_estado(uf: str) -> str:
    artigo, nome = NOMES_COM_ARTIGO[uf].split(" ", 1)
    return {"de": "em", "da": "na", "do": "no"}[artigo] + " " + nome
