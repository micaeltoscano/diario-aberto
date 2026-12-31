"""Termos do tema (concursos e processos seletivos) e filtro de páginas.

Separa termos FORTES (que já identificam o tema sozinhos e são usados na busca
do Querido Diário) de termos FRACOS (genéricos como 'edital' ou 'homologação',
que só contam quando aparecem perto de palavras do tema e fora de contexto de
licitação ou de cargos em comissão).
"""

import re
import unicodedata

JANELA_CONTEXTO_CARACTERES = 200

# Termos que identificam concursos/seleções sozinhos e alimentam a consulta ao Querido Diário.
TERMOS_FORTES: tuple[str, ...] = (
    "concurso público",
    "processo seletivo",
    "seleção pública",
    "seleção simplificada",
    "PSS",
    "convocação de aprovados",
    "convocação de candidatos",
    "nomeação de aprovados",
    "nomeação de candidatos",
    "posse de aprovados",
    "posse de candidatos",
    "homologação de concurso",
    "homologação de seleção",
    "resultado de seleção",
    "edital de abertura de concurso",
    "edital de abertura de seleção",
    "cadastro de reserva",
    "estágio",
    "residência médica",
    "residência jurídica",
    "residência multiprofissional",
)

# Mantido por compatibilidade com contratos que importam TERMOS_TEMA.
TERMOS_TEMA: tuple[str, ...] = TERMOS_FORTES

# Termos genéricos que aparecem muito em licitações e portarias administrativas.
# Só aceitam a página se estiverem perto de palavras de contexto do tema e fora
# de contexto exclusivo de licitação / cargo em comissão.
TERMOS_FRACOS: tuple[str, ...] = (
    "edital",
    "homologação",
    "convocação",
    "nomeação",
)

# Palavras de apoio que confirmam um termo fraco dentro da janela de ~200 caracteres.
TERMOS_CONTEXTO_TEMA: tuple[str, ...] = (
    "candidato",
    "aprovado",
    "vagas",
    "cargo",
    "inscrição",
    "prova",
    "classificação",
)

# Expressões típicas de compras públicas / Lei 14.133 usadas para descartar
# páginas cujo contexto do termo fraco é apenas licitação.
TERMOS_LICITACAO: tuple[str, ...] = (
    "licitação",
    "pregão",
    "lei 14.133",
    "dispensa de licitação",
    "inexigibilidade",
    "ata de registro de preços",
    "concorrência eletrônica",
    "contratação direta",
    "contratação de empresa",
)


def _normalizar_texto(texto: str) -> str:
    """Remove acentos, converte para minúsculas e colapsa espaços em um único espaço."""
    sem_acentos = "".join(
        caractere
        for caractere in unicodedata.normalize("NFKD", texto)
        if not unicodedata.combining(caractere)
    )
    return re.sub(r"\s+", " ", sem_acentos.lower()).strip()


def _padrao_palavra(palavra: str) -> str:
    """Monta regex para uma palavra tolerando perda da letra 's' em PDFs antigos.

    Em alguns PDFs a fonte perde o glifo 's', deixando vazio ou um espaço no lugar
    (por exemplo: 'proce o eletivo' ou 'proceo eletivo' no lugar de 'processo seletivo').
    Siglas curtas (até 3 letras, como 'pss') exigem correspondência exata para não
    casarem com letras soltas.
    """
    if len(palavra) <= 3:
        return re.escape(palavra)

    aceitar_plural_cao = palavra.endswith("cao")
    base = palavra[:-3] if aceitar_plural_cao else palavra

    partes: list[str] = []
    indice = 0
    tamanho = len(base)

    while indice < tamanho:
        if base[indice] == "s":
            while indice < tamanho and base[indice] == "s":
                indice += 1
            partes.append(r"(?:s+|\s)?")
        else:
            partes.append(re.escape(base[indice]))
            indice += 1

    if aceitar_plural_cao:
        # Aceita singular e plural ('selecao'/'selecoes', 'convocacao'/'convocacoes').
        partes.append(r"c(?:ao|oes)")
    elif not palavra.endswith("s"):
        # Aceita plural simples no final (ex.: 'concursos públicos').
        partes.append(r"s?")

    return "".join(partes)


def _compilar_padrao(termo: str) -> re.Pattern[str]:
    palavras = _normalizar_texto(termo).split(" ")
    expressao_palavras = r"\s+".join(_padrao_palavra(palavra) for palavra in palavras)
    return re.compile(rf"(?<!\w){expressao_palavras}(?!\w)")


def _flexionar_termo_contexto(palavra: str) -> str:
    """Monta regex flexível para palavras de contexto (gênero e plural)."""
    normalizada = _normalizar_texto(palavra)
    if normalizada in ("candidato", "aprovado"):
        return rf"(?<!\w){normalizada[:-1]}[oa]s?(?!\w)"
    if normalizada == "vagas":
        return r"(?<!\w)vagas?(?!\w)"
    return rf"(?<!\w){_padrao_palavra(normalizada)}(?!\w)"


# Padrões FORTES diretos (dispensam janela extra de contexto).
_PADROES_FORTES_DIRETOS: tuple[re.Pattern[str], ...] = (
    _compilar_padrao("concurso público"),
    _compilar_padrao("processo seletivo"),
    _compilar_padrao("seleção pública"),
    _compilar_padrao("seleção simplificada"),
    # Sigla PSS (aceita pontos opcionais: 'PSS' ou 'P.S.S.').
    re.compile(r"(?<!\w)p\.?\s*s\.?\s*s\.?(?!\w)"),
    # Convocação/nomeação/posse explicitamente de aprovados ou candidatos.
    re.compile(
        r"(?<!\w)(?:convocac(?:ao|oes)|nomeac(?:ao|oes)|posse)\s+"
        r"(?:d[eoa]s?\s+)?(?:candidat[oa]s?|aprovad[oa]s?)(?!\w)"
    ),
    # Homologação de concurso, seleção ou processo seletivo.
    re.compile(
        r"(?<!\w)homologac(?:ao|oes)\s+(?:final\s+|parcial\s+)?"
        r"(?:d[eoa]s?\s+)?(?:concursos?(?:\s+publicos?)?|selecao|selecoes|"
        r"processos?\s+seletivos?|pss)(?!\w)"
    ),
    # Resultado (final/preliminar/etc.) de seleção, concurso ou PSS.
    re.compile(
        r"(?<!\w)resultado\s+(?:final\s+|preliminar\s+|provisorio\s+|parcial\s+)?"
        r"(?:d[eoa]s?\s+)?(?:selecao|selecoes|processos?\s+seletivos?|"
        r"concursos?(?:\s+publicos?)?|pss)(?!\w)"
    ),
    # Edital de abertura de concurso, seleção, PSS ou inscrições (não de licitação).
    re.compile(
        r"(?<!\w)edital\s+de\s+abertura\s+(?:d[eoa]s?\s+)?"
        r"(?:concursos?(?:\s+publicos?)?|selecao|selecoes|"
        r"processos?\s+seletivos?|inscric(?:ao|oes)|pss)(?!\w)"
    ),
    # Residência acadêmica/profissional (evita 'comprovante de residência').
    re.compile(
        r"(?<!\w)(?:programa\s+de\s+|vagas?\s+de\s+|edital\s+de\s+|"
        r"processo\s+seletivo\s+(?:de|para)\s+)?"
        r"residencia\s+(?:medica|juridica|multiprofissional|pedagogica|"
        r"odontologica|em\s+saude|em\s+enfermagem)(?!\w)"
    ),
)

_PADRAO_ESTAGIO: re.Pattern[str] = _compilar_padrao("estágio")
_PADRAO_ESTAGIO_FALSO: re.Pattern[str] = re.compile(
    r"estagio\s+probatorio|"
    r"estagio\s+(?:atual\s+)?d[ao]\s+(?:obra|execucao|politica|processo|licitacao|projeto)|"
    r"estagios?\s+de\s+regulacao|"
    r"\b\d+\s+estagios?\b|"
    r"estagio\s+de\s+(?:assistencia|saude|financas|desenvolvimento|implementacao)"
)

_PADRAO_CADASTRO_RESERVA: re.Pattern[str] = _compilar_padrao("cadastro de reserva")
_PADRAO_ARP_CONTEXTO: re.Pattern[str] = re.compile(
    r"registro\s+de\s+precos?|licitante|signatario|fornecedor|"
    r"14\.?133|impossibilidade\s+de\s+atendimento|ata\s+de\s+registro"
)

_PADRAO_FRACO: re.Pattern[str] = re.compile(
    r"(?<!\w)(?:edita(?:l|is)|homologac(?:ao|oes)|convocac(?:ao|oes)|nomeac(?:ao|oes))(?!\w)"
)

_PADRAO_CONTEXTO_TEMA: re.Pattern[str] = re.compile(
    "|".join(_flexionar_termo_contexto(termo) for termo in TERMOS_CONTEXTO_TEMA)
)

_PADRAO_LICITACAO: re.Pattern[str] = re.compile(
    r"(?<!\w)(?:"
    r"licitac(?:ao|oes)|pregao|pregoes|"
    r"lei\s*(?:federal\s*)?(?:n[°º.]?\s*)?14\.?133|"
    r"dispensa\s+(?:de\s+licitac(?:ao|oes)|eletronica|presencial|n[°º.])|"
    r"inexigibilidade|"
    r"ata\s+de\s+registro\s+de\s+precos?|registro\s+de\s+precos?|"
    r"concorrencia\s+(?:eletronica|presencial|publica)|tomada\s+de\s+precos?|"
    r"credenciamento|chamamento\s+publico|licitantes?|adjudicacao|signatario|"
    r"impossibilidade\s+de\s+atendimento|fornecedor(?:es)?|"
    r"contratacao\s+(?:direta|de\s+empresa|de\s+servicos?|de\s+obra)|"
    r"agente\s+de\s+contratacao|aviso\s+de\s+licitacao|extrato\s+de\s+contrato|"
    r"fiscal\s+de\s+contrato|gestor\s+de\s+contrato"
    r")(?!\w)"
)

_PADRAO_CARGO_COMISSAO: re.Pattern[str] = re.compile(
    r"cargos?\s+(?:de\s+provimento\s+)?em\s+comissao|"
    r"cargos?\s+comissionados?|"
    r"livre\s+(?:escolha\s+e\s+)?nomeacao|"
    r"provimento\s+em\s+comissao|"
    r"de\s+confianca\s+e/ou\s+em\s+comissao|"
    r"funcao\s+gratificada"
)


_PADRAO_PROCESSO_ELETIVO: re.Pattern[str] = re.compile(
    r"(?<!\w)processos?\s+eletivos?(?!\w)"
)


def _janela(texto: str, inicio: int, fim: int, raio: int = JANELA_CONTEXTO_CARACTERES) -> str:
    return texto[max(0, inicio - raio) : min(len(texto), fim + raio)]


def _tem_termo_forte(normalizado: str) -> bool:
    for padrao in _PADROES_FORTES_DIRETOS:
        for achado in padrao.finditer(normalizado):
            # Evita confundir a expressão válida "processo eletivo" com
            # "processo seletivo" que perdeu a letra 's' em PDF antigo.
            if _PADRAO_PROCESSO_ELETIVO.fullmatch(achado.group(0)):
                continue
            return True

    for achado in _PADRAO_ESTAGIO.finditer(normalizado):
        if not _PADRAO_ESTAGIO_FALSO.search(_janela(normalizado, achado.start(), achado.end(), 60)):
            return True

    for achado in _PADRAO_CADASTRO_RESERVA.finditer(normalizado):
        if not _PADRAO_ARP_CONTEXTO.search(_janela(normalizado, achado.start(), achado.end(), 200)):
            return True

    return False


def _tem_termo_fraco_no_tema(normalizado: str) -> bool:
    for achado in _PADRAO_FRACO.finditer(normalizado):
        trecho = _janela(normalizado, achado.start(), achado.end(), JANELA_CONTEXTO_CARACTERES)
        if not _PADRAO_CONTEXTO_TEMA.search(trecho):
            continue
        if _PADRAO_LICITACAO.search(trecho):
            continue
        if _PADRAO_CARGO_COMISSAO.search(trecho):
            continue
        return True

    return False


def pagina_do_tema(texto: str) -> bool:
    """Indica se o texto da página trata de concursos, seleções, estágios ou residências.

    Regras:
    - Aceita se houver algum termo FORTE (ignorando falsos positivos comuns como
      'estágio probatório', 'comprovante de residência' e 'cadastro de reserva'
      em ata de registro de preços).
    - Termo FRACO ('edital', 'homologação', 'convocação', 'nomeação') só aceita a
      página se estiver perto (~200 caracteres) de palavras do tema e fora de
      contexto de licitação/pregão/Lei 14.133/dispensa/inexigibilidade ou cargo
      em comissão.
    """
    if not texto or not texto.strip():
        return False

    normalizado = _normalizar_texto(texto)
    return _tem_termo_forte(normalizado) or _tem_termo_fraco_no_tema(normalizado)


def consulta_querido_diario() -> str:
    """Devolve apenas os termos FORTES no formato de querystring (OR com '|') do Querido Diário."""
    return " | ".join(f'"{termo}"' for termo in TERMOS_FORTES)
