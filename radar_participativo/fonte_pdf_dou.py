"""
fonte_pdf_dou.py — Plano B do Diário Oficial da União via PDF inteiro das seções.

Ação A-113 (Decisão 144):
- Consulta a lista do dia em pesquisa.in.gov.br/imprensa/core/jornalList.action
  a cada execução (nunca guarda links temporários com chave arg1/arg2).
- Baixa o PDF da seção em arquivo temporário (tempfile, stream=True, 1 tentativa).
- Extrai os atos com pypdf no mesmo formato do INLABS, com `origem_pdf: True`.
- Apaga o PDF temporário sempre no bloco `finally`, com sucesso ou com erro.
"""

from __future__ import annotations

import datetime
import html as html_lib
import math
import os
import re
import tempfile
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

try:
    from coletor_dou import HEADERS_DOU
except Exception:
    try:
        from radar_participativo.coletor_dou import HEADERS_DOU
    except Exception:
        HEADERS_DOU = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/130.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
            "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8",
            "Sec-Ch-Ua": '"Chromium";v="130", "Google Chrome";v="130", "Not?A_Brand";v="99"',
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Windows"',
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "Upgrade-Insecure-Requests": "1",
        }


URL_LISTA_DOU = "https://pesquisa.in.gov.br/imprensa/core/jornalList.action"
URL_VISUALIZA_DOU = "http://pesquisa.in.gov.br/imprensa/jsp/visualiza/index.jsp"
MAX_CHARS_CONTENT = 600
MAX_CHARS_AMOSTRA_RESPOSTA = 600
MIN_TEMPO_INICIO_PDF_S = 15

JORNAL_PADRAO_POR_SECAO: Dict[str, str] = {
    "do1": "515",
    "do2": "529",
    "do3": "530",
    "do1e": "1000",
    "do2e": "1001",
    "do3e": "1002",
}

SECAO_POR_JORNAL: Dict[str, str] = {
    "515": "do1",
    "529": "do2",
    "530": "do3",
    "1000": "do1e",
    "600": "do1e",
    "521": "do1e",
    "1001": "do2e",
    "1002": "do3e",
}

# Preposições/conjunções que ficam em minúsculas na capitalização de órgãos
_PREPOSICOES_MIN = {
    "de", "da", "do", "das", "dos", "e", "em", "na", "no", "nas", "nos",
    "a", "o", "as", "os", "à", "às", "ao", "aos", "para", "por", "pela",
    "pelo", "com", "sem", "sob", "sobre", "entre", "contra", "ou",
}

# Siglas que permanecem em maiúsculas
_SIGLAS_MAIUSC = {
    "ANTT", "ANTAQ", "ANAC", "ANP", "ANEEL", "ANATEL", "ANA", "ANM", "ANS",
    "ANVISA", "ANCINE", "DNIT", "PPI", "CPPI", "MPOR", "MT", "SOG", "SIA",
    "SSA", "SUROD", "SUPAS", "SUROC", "SUFER", "SUCAR", "SENATRAN", "INFRAERO",
    "CDP", "CODERN", "CDRJ", "CODEBA", "CODESA", "SPA", "APS", "CGU", "AGU",
    "TCU", "MPU", "DPU", "IBAMA", "ICMBIO", "INCRA", "INSS", "RFB", "CVM",
    "SUSEP", "BACEN", "BCB", "CMN", "BNDES", "SPL", "SPO", "SGP", "SRF",
    "SRRF", "DRJ", "CARF", "CADE", "INMETRO", "INPI", "IBGE", "IPEA", "CNPq",
    "CAPES", "FNDE", "INEP", "MEC", "MRE", "MDIC", "MME", "MMA", "MGI", "MPO",
    "MF", "MJSP", "MD", "MS", "MAPA", "MDA", "MDS", "MCID", "MCOM", "MCTI",
    "MINC", "MEsp", "MTur", "MPA", "MPI", "MIR", "MMULHERES", "MDHC", "MPOG",
    "SRE", "SRL", "SRM", "DR", "GR", "UR", "UF", "DF", "AC", "AL", "AP", "AM",
    "BA", "CE", "ES", "GO", "MA", "MT", "MS", "MG", "PA", "PB", "PR", "PE",
    "PI", "RJ", "RN", "RS", "RO", "RR", "SC", "SP", "SE", "TO", "II", "III",
    "IV", "VI", "VII", "VIII", "IX", "XI", "XII", "XIII", "XIV", "XV",
}

# Prefixos de órgãos de topo (nível 0)
_REGEX_ORGAO_TOPO = re.compile(
    r"^(?:"
    r"ATOS\s+DO\s+PODER\s+(?:EXECUTIVO|LEGISLATIVO|JUDICI[ÁA]RIO)|"
    r"PRESID[ÊE]NCIA\s+DA\s+REP[ÚU]BLICA|"
    r"MINIST[ÉE]RIO\s+(?:DE|DA|DO|DAS|DOS)\s+.+|"
    r"MINIST[ÉE]RIO\s+P[ÚU]BLICO\s+DA\s+UNI[ÃA]O|"
    r"DEFENSORIA\s+P[ÚU]BLICA\s+DA\s+UNI[ÃA]O|"
    r"PODER\s+(?:LEGISLATIVO|JUDICI[ÁA]RIO)|"
    r"CONGRESSO\s+NACIONAL|"
    r"C[ÂA]MARA\s+DOS\s+DEPUTADOS|"
    r"SENADO\s+FEDERAL|"
    r"TRIBUNAL\s+DE\s+CONTAS\s+DA\s+UNI[ÃA]O|"
    r"CONTROLADORIA[- ]GERAL\s+DA\s+UNI[ÃA]O|"
    r"ADVOCACIA[- ]GERAL\s+DA\s+UNI[ÃA]O|"
    r"BANCO\s+CENTRAL\s+DO\s+BRASIL|"
    r"ENTIDADES\s+DE\s+FISCALIZA[ÇC][ÃA]O\s+DO\s+EXERC[ÍI]CIO\s+DAS\s+PROFISS[ÕO]ES\s+LIBERAIS|"
    r"INEDITORIAIS"
    r")$"
)

# Prefixos de subórgãos com nível hierárquico aproximado (1=entidade/secretaria, 2=diretoria/superintendência, 3=gerência/coordenação/setor)
_PREFIXOS_SUBORGAO: List[Tuple[int, re.Pattern]] = [
    (1, re.compile(
        r"^(?:"
        r"AG[ÊE]NCIA\s+NACIONAL\b|AG[ÊE]NCIA\s+BRASILEIRA\b|AG[ÊE]NCIA\s+ESPACIAL\b|"
        r"DEPARTAMENTO\s+NACIONAL\b|DEPARTAMENTO\s+DE\s+|"
        r"SECRETARIA\s+(?:EXECUTIVA|NACIONAL|ESPECIAL|GERAL|DE\s+|DA\s+|DO\s+)|"
        r"SECRETARIA[- ]GERAL\b|SECRETARIA[- ]EXECUTIVA\b|"
        r"CASA\s+CIVIL\b|GABINETE\s+(?:DO\s+MINISTRO|DA\s+MINISTRA|DE\s+SEGURAN[ÇC]A)|"
        r"EMPRESA\s+BRASILEIRA\b|EMPRESA\s+DE\s+|"
        r"COMPANHIA\s+(?:DOCAS|BRASILEIRA|DE\s+|NACIONAL)|"
        r"AUTORIDADE\s+PORTU[ÁA]RIA\b|"
        r"INSTITUTO\s+(?:NACIONAL|BRASILEIRO|CHICO|DE\s+|FEDERAL)|"
        r"FUNDA[ÇC][ÃA]O\s+|UNIVERSIDADE\s+FEDERAL\b|"
        r"CONSELHO\s+(?:NACIONAL|MONET[ÁA]RIO|SUPERIOR|DELIBERATIVO|DIRETOR|DE\s+|FEDERAL|REGIONAL|DO\s+PROGRAMA)|"
        r"COMISS[ÃA]O\s+(?:DE\s+VALORES|NACIONAL|INTERMINISTERIAL|ESPECIAL|PERMANENTE|T[ÉE]CNICA)|"
        r"COMIT[ÊE]\s+(?:GESTOR|INTERMINISTERIAL|NACIONAL|EXECUTIVO)|"
        r"PROGRAMA\s+DE\s+PARCERIAS\s+DE\s+INVESTIMENTOS\b|"
        r"BANCO\s+(?:NACIONAL|DO\s+BRASIL|DO\s+NORDESTE|DA\s+AMAZ[ÔO]NIA|CENTRAL)|"
        r"CAIXA\s+ECON[ÔO]MICA\b|"
        r"COMANDO\s+(?:DA\s+MARINHA|DO\s+EX[ÉE]RCITO|DA\s+AERON[ÁA]UTICA)|"
        r"PROCURADORIA[- ]GERAL\b|ADVOCACIA[- ]GERAL\b|CORREGEDORIA[- ]GERAL\b|"
        r"OUVIDORIA[- ]GERAL\b|AUDITORIA[- ]GERAL\b|CONSULTORIA\s+JUR[ÍI]DICA\b|"
        r"SUPERINTEND[ÊE]NCIA\s+DE\s+SEGUROS\s+PRIVADOS\b|"
        r"SUPERINTEND[ÊE]NCIA\s+NACIONAL\s+DE\s+PREVID[ÊE]NCIA\b|"
        r"VALEC\b|INFRA\s+S\.?A\.?\b|EPL\b|NAVEGA[ÇC][ÃA]O\s+BRASILEIRA\b|"
        r"PORTO\s+DE\s+|PORTOS\s+DO\s+"
        r")"
    )),
    (2, re.compile(
        r"^(?:"
        r"DIRETORIA\s+(?:COLEGIADA|EXECUTIVA|DE\s+|DA\s+|DO\s+|GERAL|ADMINISTRATIVA|T[ÉE]CNICA|OPERACIONAL)|"
        r"DIRETORIA[- ]GERAL\b|"
        r"SUPERINTEND[ÊE]NCIA\s+(?:DE\s+|DA\s+|DO\s+|REGIONAL|EXECUTIVA|GERAL|ESTADUAL)|"
        r"SUBSECRETARIA\s+|SECRETARIA[- ]ADJUNTA\b|"
        r"PRESID[ÊE]NCIA\b|"
        r"GABINETE\s+DO\s+DIRETOR\b|ADMINISTRA[ÇC][ÃA]O\s+DO\s+PORTO\b|"
        r"DELEGACIA\s+(?:DA\s+|DE\s+|REGIONAL|FEDERAL)|"
        r"PROCURADORIA\s+(?:FEDERAL|REGIONAL|ESPECIALIZADA)|"
        r"CORREGEDORIA\b|OUVIDORIA\b|AUDITORIA\b|"
        r"UNIDADE\s+REGIONAL\b|ESCRIT[ÓO]RIO\s+REGIONAL\b|"
        r"CENTRO\s+DE\s+"
        r")"
    )),
    (3, re.compile(
        r"^(?:"
        r"GER[ÊE]NCIA\s+(?:DE\s+|DA\s+|DO\s+|GERAL|REGIONAL|EXECUTIVA|T[ÉE]CNICA|ADMINISTRATIVA)|"
        r"GER[ÊE]NCIA[- ]GERAL\b|"
        r"COORDENA[ÇC][ÃA]O[- ]GERAL\b|COORDENA[ÇC][ÃA]O\s+(?:DE\s+|DA\s+|DO\s+|REGIONAL)|"
        r"COORDENADORIA\s+(?:DE\s+|DA\s+|DO\s+|GERAL|REGIONAL)|"
        r"ASSESSORIA\s+(?:DE\s+|ESPECIAL|T[ÉE]CNICA|JUR[ÍI]DICA)|"
        r"SERVI[ÇC]O\s+(?:DE\s+|\d)|SETOR\s+DE\s+|DIVIS[ÃA]O\s+DE\s+|N[ÚU]CLEO\s+DE\s+|"
        r"C[ÂA]MARA\s+(?:DE\s+|T[ÉE]CNICA|ESPECIAL)|"
        r"(?:PRIMEIRA|SEGUNDA|TERCEIRA|QUARTA|QUINTA|SEXTA|S[ÉE]TIMA|OITAVA|NONA|D[ÉE]CIMA).*TURMA\b|"
        r"\d+[ªº]\s+TURMA\b|TURMA\s+DE\s+"
        r")"
    )),
]

# Tipos de atos que iniciam uma matéria no DOU (sempre em MAIÚSCULAS na linha de título)
_TIPOS_ATO_PADROES: List[Tuple[str, re.Pattern]] = [
    ("Portaria Conjunta", re.compile(r"^PORTARIA\s+CONJUNTA\b")),
    ("Portaria Interministerial", re.compile(r"^PORTARIA\s+INTERMINISTERIAL\b")),
    ("Portaria Normativa", re.compile(r"^PORTARIA\s+NORMATIVA\b")),
    ("Portaria Regulatória", re.compile(r"^PORTARIA\s+REGULAT[ÓO]RIA\b")),
    ("Portaria", re.compile(r"^PORTARIA(?:S)?(?:\s+[A-ZÀ-Ÿ0-9/.\-]+){0,4}\s+(?:N[ºO°]|DE\s+\d|S/N)|^PORTARIA(?:S)?$")),
    ("Resolução Conjunta", re.compile(r"^RESOLU[ÇC][ÃA]O\s+CONJUNTA\b")),
    ("Resolução Normativa", re.compile(r"^RESOLU[ÇC][ÃA]O\s+NORMATIVA\b")),
    ("Resolução", re.compile(r"^RESOLU[ÇC][ÃA]O(?:-[A-Z]+)?\b")),
    ("Deliberação", re.compile(r"^DELIBERA[ÇC][ÃA]O(?:-[A-Z]+)?\b")),
    ("Decisão", re.compile(r"^DECIS[ÃA]O(?:-[A-Z]+)?\b")),
    ("Acórdão", re.compile(r"^AC[ÓO]RD[ÃA]O(?:-[A-Z]+)?\b")),
    ("Despacho", re.compile(r"^DESPACHOS?(?:\s|$)")),
    ("Decreto Legislativo", re.compile(r"^DECRETO\s+LEGISLATIVO\b")),
    ("Decreto", re.compile(r"^DECRETO(?:\s+(?:N[ºO°]|DE\s+\d|S/N)|\s*$)")),
    ("Medida Provisória", re.compile(r"^MEDIDA\s+PROVIS[ÓO]RIA\b")),
    ("Lei Complementar", re.compile(r"^LEI\s+COMPLEMENTAR\b")),
    ("Lei", re.compile(r"^LEI\s+N[ºO°]\b")),
    ("Instrução Normativa", re.compile(r"^INSTRU[ÇC][ÃA]O\s+NORMATIVA\b")),
    ("Ato Declaratório Executivo", re.compile(r"^ATO\s+DECLARAT[ÓO]RIO\s+EXECUTIVO\b")),
    ("Ato Declaratório", re.compile(r"^ATO\s+DECLARAT[ÓO]RIO\b")),
    ("Ato", re.compile(r"^ATO(?:\s+[A-Z0-9/\-]+)?\s+(?:N[ºO°]|DE\s+\d)")),
    ("Termo de Liberação de Operação", re.compile(r"^TERMO\s+DE\s+LIBERA[ÇC][ÃA]O\s+DE\s+OPERA[ÇC][ÃA]O\b")),
    ("Termo de Autorização", re.compile(r"^TERMO\s+DE\s+AUTORIZA[ÇC][ÃA]O\b")),
    ("Termo Aditivo", re.compile(r"^TERMO\s+ADITIVO\b")),
    ("Termo", re.compile(r"^TERMO\s+DE\s+")),
    ("Extrato de Termo Aditivo", re.compile(r"^EXTRATO\s+DE\s+TERMO\s+ADITIVO\b")),
    ("Extrato de Contrato", re.compile(r"^EXTRATO\s+DE\s+CONTRATO\b")),
    ("Extrato de Acordo", re.compile(r"^EXTRATO\s+DE\s+ACORDO\b")),
    ("Extrato de Convênio", re.compile(r"^EXTRATO\s+DE\s+CONV[ÊE]NIO\b")),
    ("Extrato de Dispensa de Licitação", re.compile(r"^EXTRATO\s+DE\s+DISPENSA\b")),
    ("Extrato de Inexigibilidade de Licitação", re.compile(r"^EXTRATO\s+DE\s+INEXIGIBILIDADE\b")),
    ("Extrato de Apostilamento", re.compile(r"^EXTRATO\s+DE\s+APOSTILAMENTO\b")),
    ("Extrato de Rescisão", re.compile(r"^EXTRATO\s+DE\s+RESCIS[ÃA]O\b")),
    ("Extrato", re.compile(r"^EXTRATOS?\b")),
    ("Aviso de Licitação", re.compile(r"^AVISO\s+DE\s+LICITA[ÇC][ÃA]O\b")),
    ("Aviso de Chamamento Público", re.compile(r"^AVISO\s+DE\s+CHAMAMENTO\b")),
    ("Aviso de Consulta Pública", re.compile(r"^AVISO\s+DE\s+CONSULTA\s+P[ÚU]BLICA\b")),
    ("Aviso de Audiência Pública", re.compile(r"^AVISO\s+DE\s+AUDI[ÊE]NCIA\s+P[ÚU]BLICA\b")),
    ("Aviso", re.compile(r"^AVISOS?\b")),
    ("Edital", re.compile(r"^EDITA(?:L|IS)\b")),
    ("Resultado de Julgamento", re.compile(r"^RESULTADO\s+DE\s+JULGAMENTO\b")),
    ("Resultado de Habilitação", re.compile(r"^RESULTADO\s+DE\s+HABILITA[ÇC][ÃA]O\b")),
    ("Resultado", re.compile(r"^RESULTADO\s+(?:DE|DA|DO)\s+")),
    ("Retificação", re.compile(r"^RETIFICA[ÇC][ÃA]O\b")),
    ("Errata", re.compile(r"^ERRATA\b")),
    ("Pauta", re.compile(r"^PAUTA\s+(?:DE\s+|DA\s+|N[ºO°])|^PAUTA$")),
    ("Comunicado", re.compile(r"^COMUNICADO\b")),
    ("Convocação", re.compile(r"^CONVOCA[ÇC][ÃA]O\b")),
    ("Homologação", re.compile(r"^HOMOLOGA[ÇC][ÃA]O\b")),
    ("Adjudicação", re.compile(r"^ADJUDICA[ÇC][ÃA]O\b")),
    ("Apostila", re.compile(r"^APOSTILA(?:MENTO)?\b")),
    ("Súmula", re.compile(r"^S[ÚU]MULA\b")),
    ("Circular", re.compile(r"^(?:CARTA[- ])?CIRCULAR\b")),
    ("Ordem de Serviço", re.compile(r"^ORDEM\s+DE\s+SERVI[ÇC]O\b")),
    ("Orientação Normativa", re.compile(r"^ORIENTA[ÇC][ÃA]O\s+NORMATIVA\b")),
    ("Recomendação", re.compile(r"^RECOMENDA[ÇC][ÃA]O\b")),
    ("Alvará", re.compile(r"^ALVAR[ÁA]\b")),
    ("Solução de Consulta", re.compile(r"^SOLU[ÇC][ÃA]O\s+DE\s+(?:CONSULTA|DIVERG[ÊE]NCIA)\b")),
    ("Provimento", re.compile(r"^PROVIMENTO\b")),
    ("Autorização", re.compile(r"^AUTORIZA[ÇC][ÃA]O\s+(?:N[ºO°]|DE\s+\d)")),
    ("Dispensa de Licitação", re.compile(r"^DISPENSA\s+DE\s+LICITA[ÇC][ÃA]O\b")),
    ("Inexigibilidade de Licitação", re.compile(r"^INEXIGIBILIDADE\s+DE\s+LICITA[ÇC][ÃA]O\b")),
]

# Linhas em maiúsculas que NÃO são títulos de atos (são partes internas de um ato)
_REGEX_NAO_TITULO = re.compile(
    r"^(?:"
    r"RESOLVE\s*:?|DECRETA\s*:?|DECIDE\s*:?|DETERMINA\s*:?|CONSIDERANDO\b|"
    r"ART\.?\s*\d|PAR[ÁA]GRAFO\s+[ÚU]NICO|CAP[ÍI]TULO\s+[IVX\d]|SE[ÇC][ÃA]O\s+[IVX\d]|"
    r"SUBSE[ÇC][ÃA]O\s+[IVX\d]|T[ÍI]TULO\s+[IVX\d]|ANEXO(?:\s+[IVX\dÚU]|\s*$)|"
    r"TABELA\s+\d|QUADRO\s+\d|DISPOSI[ÇC][ÕO]ES\s+|"
    r"O\s+(?:MINISTRO|PRESIDENTE|DIRETOR|SUPERINTENDENTE|SECRET[ÁA]RIO|CHEFE)\b|"
    r"A\s+(?:MINISTRA|DIRETORIA|SUPERINTENDENTE|SECRET[ÁA]RIA)\b|"
    r"NO\s+USO\s+DAS?\s+ATRIBUI[ÇC][ÕO]ES\b|"
    r"D[ÊE]-SE\s+CI[ÊE]NCIA\b|PUBLIQUE-SE\b|CUMPRA-SE\b|REGISTRE-SE\b"
    r")"
)

# Linhas de cabeçalho/rodapé de página do DOU a descartar
_REGEX_CABECALHO_RODAPE = re.compile(
    r"^(?:"
    r"Di[áa]rio\s+Oficial\s+da\s+Uni[ãa]o\s*[-–—]\s*Se[çc][ãa]o\s+\d|"
    r"ISSN\s+\d{4}-\d{4}|"
    r"N[ºo°]\s*\d+\s*,\s*(?:segunda|ter[çc]a|quarta|quinta|sexta|s[áa]bado|domingo)|"
    r"Este\s+documento\s+pode\s+ser\s+verificado\s+no\s+endere[çc]o\s+eletr[ôo]nico|"
    r"http://www\.in\.gov\.br/autenticidade\.html|"
    r"pelo\s+c[óo]digo\s+\d{10,}|"
    r"Documento\s+assinado\s+digitalmente\s+conforme\s+MP|"
    r"que\s+institui\s+a\s+Infraestrutura\s+de\s+Chaves\s+P[úu]blicas|"
    r"ICP-Brasil\.?|"
    r"SE[ÇC][ÃA]O\s+[123](?:\s*[-–—]\s*EXTRA)?$"
    r")",
    re.I,
)

# Indicadores de página de bloqueio (WAF / captcha / acesso negado)
_REGEX_BLOQUEIO_HTML = re.compile(
    r"access\s+denied|acesso\s+negado|cloudflare|attention\s+required|"
    r"captcha|too\s+many\s+requests|request\s+blocked|403\s+forbidden",
    re.I,
)


class ErroListaPdfDou(RuntimeError):
    """Erro ao consultar a lista de PDFs do DOU."""

    def __init__(self, mensagem: str, status_code: Optional[int] = None, tipo_falha: str = "outro"):
        super().__init__(mensagem)
        self.status_code = status_code
        self.tipo_falha = tipo_falha


def _normalizar_data(data_str: str) -> datetime.date:
    """Aceita DD-MM-AAAA, DD/MM/AAAA ou AAAA-MM-DD e devolve datetime.date."""
    s = (data_str or "").strip()
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Formato de data inválido: {data_str!r}")


def _sem_acentos_lower(texto: str) -> str:
    s = unicodedata.normalize("NFKD", texto or "")
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", s).strip().lower()


def _remover_chave_url(url: str) -> str:
    """Remove parâmetros temporários (arg1/arg2) de uma URL de PDF para registro seguro."""
    if not url:
        return ""
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc}{p.path}"


def _extrair_amostra_texto_resposta(raw_bytes: bytes, limite: int = MAX_CHARS_AMOSTRA_RESPOSTA) -> str:
    """Extrai os primeiros `limite` caracteres em texto puro de uma resposta não-PDF, sem chaves de URL."""
    if not raw_bytes:
        return ""
    texto = raw_bytes.decode("utf-8", errors="replace")
    if re.search(r"<(?:!doctype|html|head|body|title|div|p|span|script|style|h[1-6])\b", texto, re.I):
        try:
            soup = BeautifulSoup(texto, "html.parser")
            for tag in soup(["script", "style"]):
                tag.decompose()
            texto = soup.get_text(" ", strip=True)
        except Exception:
            texto = re.sub(r"<[^>]+>", " ", texto)
    # Remove chaves temporárias (arg1/arg2) e query strings em links de PDF
    texto = re.sub(r"(\.pdf)\?[^\s'\"<>]+", r"\1", texto, flags=re.I)
    texto = re.sub(r"\b(?:arg1|arg2)=[^&\s'\"<>]+", "", texto, flags=re.I)
    texto = re.sub(r"\s+", " ", texto).strip()
    return texto[:limite]


def _capitalizar_orgao(nome: str) -> str:
    """Converte nome de órgão em maiúsculas para capitalização padrão em português."""
    limpo = re.sub(r"\s+", " ", (nome or "").strip())
    if not limpo:
        return ""
    # Se já está em caixa mista (veio do sumário), preserva
    letras = [c for c in limpo if c.isalpha()]
    if letras and any(c.islower() for c in letras):
        return limpo

    palavras = limpo.split(" ")
    saida: List[str] = []
    for idx, pal in enumerate(palavras):
        # Trata palavras com hífen (ex.: SECRETARIA-EXECUTIVA, ADVOCACIA-GERAL)
        partes = pal.split("-")
        partes_out: List[str] = []
        for p_idx, parte in enumerate(partes):
            pu = parte.upper()
            pl = parte.lower()
            if pu in _SIGLAS_MAIUSC:
                partes_out.append(pu)
            elif (idx > 0 or p_idx > 0) and pl in _PREPOSICOES_MIN:
                partes_out.append(pl)
            elif pl:
                partes_out.append(pl[0].upper() + pl[1:])
            else:
                partes_out.append("")
        saida.append("-".join(partes_out))
    return " ".join(saida)


def _inferir_secao_e_jornal(
    url_pdf: str,
    texto_linha: str,
    jornal_encontrado: str = "",
) -> Tuple[str, str, bool]:
    """Infere (secao_lower, codigo_jornal, eh_extra) a partir da URL e do texto da linha."""
    url_l = (url_pdf or "").lower()
    txt_l = _sem_acentos_lower(texto_linha)
    eh_extra = ("extra" in txt_l) or ("extra" in url_l) or bool(re.search(r"_do[123]e\.pdf", url_l))

    secao = ""
    m_arq = re.search(r"_do([123]e?)(?:_[a-z0-9]+)?\.pdf", url_l)
    if m_arq:
        base = m_arq.group(1)
        if base.endswith("e"):
            secao = f"do{base}"
            eh_extra = True
        else:
            secao = f"do{base}e" if eh_extra else f"do{base}"

    if not secao:
        m_sec_url = re.search(r"/secao([123])/", url_l)
        if m_sec_url:
            num = m_sec_url.group(1)
            secao = f"do{num}e" if eh_extra else f"do{num}"

    if not secao:
        m_sec_txt = re.search(r"secao\s*([123])", txt_l)
        if m_sec_txt:
            num = m_sec_txt.group(1)
            secao = f"do{num}e" if eh_extra else f"do{num}"

    if not secao and jornal_encontrado in SECAO_POR_JORNAL:
        secao = SECAO_POR_JORNAL[jornal_encontrado]
        if secao.endswith("e"):
            eh_extra = True

    jornal = jornal_encontrado or JORNAL_PADRAO_POR_SECAO.get(secao, "")
    return secao, jornal, eh_extra


def parsear_html_lista_pdfs(html_texto: str, data_str: str) -> List[Dict[str, Any]]:
    """
    Extrai os itens de PDF da página jornalList.action (função pura, testável sem rede).
    Devolve lista vazia se não houver edição para a data.
    """
    data_obj = _normalizar_data(data_str)
    data_br = data_obj.strftime("%d/%m/%Y")

    if not html_texto or not html_texto.strip():
        return []

    soup = BeautifulSoup(html_texto, "html.parser")
    texto_pagina = soup.get_text(" ", strip=True)

    # Localiza todos os elementos com redirecionaSelect('...') ou links diretos para .pdf
    candidatos: List[Tuple[str, Any]] = []
    rgx_redir = re.compile(r"redirecionaSelect\(\s*['\"]([^'\"]+\.pdf[^'\"]*)['\"]\s*\)", re.I)

    for el in soup.find_all(attrs={"onclick": True}):
        onclick = el.get("onclick") or ""
        m = rgx_redir.search(onclick)
        if m:
            url_raw = html_lib.unescape(m.group(1).strip())
            candidatos.append((url_raw, el))

    # Fallback: se algum <a href="...pdf..."> existir sem onclick
    if not candidatos:
        for a in soup.find_all("a", href=True):
            href = html_lib.unescape((a.get("href") or "").strip())
            if ".pdf" in href.lower() and ("download.in.gov.br" in href.lower() or "/sgpub/" in href.lower()):
                candidatos.append((href, a))

    # Também tenta regex direto no HTML bruto caso o atributo esteja malformado
    if not candidatos:
        for m in rgx_redir.finditer(html_texto):
            url_raw = html_lib.unescape(m.group(1).strip())
            candidatos.append((url_raw, None))

    if not candidatos:
        # Só acusa bloqueio se houver indicador claro e não for página normal "sem registros"
        if _REGEX_BLOQUEIO_HTML.search(texto_pagina) and "jornal" not in texto_pagina.lower():
            raise ErroListaPdfDou("Página de bloqueio detectada na lista de PDFs do DOU.", status_code=403, tipo_falha="acesso")
        return []

    itens: List[Dict[str, Any]] = []
    urls_vistas = set()

    for url_raw, el in candidatos:
        url_pdf = urljoin(URL_LISTA_DOU, url_raw)
        url_sem_chave = _remover_chave_url(url_pdf)
        if url_sem_chave in urls_vistas:
            continue
        urls_vistas.add(url_sem_chave)

        # Contexto da linha da tabela (<tr>) ou elemento pai
        container = el.find_parent("tr") if el is not None else None
        if container is None and el is not None:
            container = el.find_parent(["div", "li", "p"]) or el
        texto_ctx = container.get_text(" ", strip=True) if container is not None else ""
        html_ctx = str(container) if container is not None else ""

        # Código do jornal (ex.: jornal=515 em links da mesma linha)
        jornal = ""
        m_jor = re.search(r"jornal=(\d+)", html_ctx, re.I)
        if m_jor:
            jornal = m_jor.group(1)
        else:
            qs = parse_qs(urlparse(url_pdf).query)
            if "jornal" in qs and qs["jornal"]:
                jornal = qs["jornal"][0]

        secao, jornal, eh_extra = _inferir_secao_e_jornal(url_pdf, texto_ctx, jornal)
        if not secao:
            continue

        # Total de páginas
        total_paginas = 0
        m_pag = re.search(r"(\d{1,5})\s*p[áa]gina", texto_ctx, re.I)
        if m_pag:
            total_paginas = int(m_pag.group(1))
        elif container is not None:
            # Em tabelas do displaytag, uma célula pode trazer só o número de páginas
            celulas = [td.get_text(" ", strip=True) for td in container.find_all("td")]
            for cel in reversed(celulas):
                if re.fullmatch(r"\d{1,5}", cel):
                    val = int(cel)
                    if val > 0:
                        total_paginas = val
                        break

        # Número da edição (se constar na linha)
        numero_edicao = ""
        m_ed = re.search(r"(?:edi[çc][ãa]o|n[ºo°]\.?)\s*(\d+[A-Za-z]?)", texto_ctx, re.I)
        if m_ed:
            numero_edicao = m_ed.group(1)

        itens.append({
            "secao": secao,
            "pub_name": secao.upper(),
            "url_pdf": url_pdf,
            "url_pdf_sem_chave": url_sem_chave,
            "jornal": jornal,
            "numero_edicao": numero_edicao,
            "total_paginas": total_paginas,
            "data": data_br,
            "extra": eh_extra,
        })

    return itens


def listar_pdfs_do_dia(
    data_str: str,
    timeout: int = 30,
    sessao: Optional[requests.Session] = None,
    meta_out: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Consulta a página jornalList.action para a data informada (1 tentativa)
    e devolve a lista de seções disponíveis com link do PDF, código do jornal,
    número da edição e total de páginas. Sem item para a data: lista vazia, sem exceção.
    """
    data_obj = _normalizar_data(data_str)
    dd_mm = data_obj.strftime("%d/%m")
    ano = data_obj.strftime("%Y")

    params = {
        "edicao.dtInicio": dd_mm,
        "edicao.ano": ano,
        "edicao.dtFim": dd_mm,
        "d-7825134-p": "1",
    }

    cliente = sessao or requests
    t0 = time.monotonic()
    try:
        resp = cliente.get(URL_LISTA_DOU, params=params, headers=HEADERS_DOU, timeout=timeout)
    except Exception as e:
        if meta_out is not None:
            meta_out.update({
                "url": URL_LISTA_DOU,
                "params": params,
                "http_status": None,
                "bytes": 0,
                "tempo_s": round(time.monotonic() - t0, 3),
                "erro": f"erro_rede: {e}",
            })
        raise ErroListaPdfDou(f"Falha de rede ao consultar lista de PDFs ({data_str}): {e}", tipo_falha="outro") from e

    elapsed = round(time.monotonic() - t0, 3)
    tamanho = len(resp.content or b"")
    if meta_out is not None:
        meta_out.update({
            "url": resp.url,
            "http_status": resp.status_code,
            "bytes": tamanho,
            "tempo_s": elapsed,
            "erro": None,
        })

    if resp.status_code in (403, 429):
        raise ErroListaPdfDou(
            f"Lista de PDFs recusada (HTTP {resp.status_code}) para {data_str}.",
            status_code=resp.status_code,
            tipo_falha="acesso",
        )
    if resp.status_code == 404:
        return []
    if resp.status_code != 200:
        raise ErroListaPdfDou(
            f"Erro HTTP {resp.status_code} ao consultar lista de PDFs para {data_str}.",
            status_code=resp.status_code,
            tipo_falha="outro",
        )

    return parsear_html_lista_pdfs(resp.text, data_str)


def baixar_pdf(
    url: str,
    timeout: int = 180,
    sessao: Optional[requests.Session] = None,
    meta_out: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[str], str]:
    """
    Baixa o PDF em blocos (stream=True, 1 tentativa) para arquivo temporário do sistema.
    Retorna (caminho_temporario, "ok") em sucesso, ou (None, motivo_erro_com_http) em falha.
    Em erro, garante que nenhum arquivo temporário fique no disco.
    """
    if not url or not url.strip():
        return None, "url_vazia"

    cliente = sessao or requests
    caminho_temp: Optional[str] = None
    t0 = time.monotonic()

    try:
        with cliente.get(url, headers=HEADERS_DOU, timeout=timeout, stream=True) as resp:
            status = resp.status_code
            if status != 200:
                elapsed = round(time.monotonic() - t0, 3)
                amostra_err = ""
                try:
                    raw_err = b""
                    for bloco in resp.iter_content(chunk_size=4096):
                        if not bloco:
                            continue
                        raw_err += bloco
                        if len(raw_err) >= 8192:
                            break
                    amostra_err = _extrair_amostra_texto_resposta(raw_err)
                except Exception:
                    amostra_err = ""
                if meta_out is not None:
                    meta_out.update({
                        "url_sem_chave": _remover_chave_url(url),
                        "http_status": status,
                        "bytes": 0,
                        "tempo_s": elapsed,
                        "amostra_resposta": amostra_err or None,
                    })
                return None, f"HTTP {status}"

            fd, caminho_temp = tempfile.mkstemp(prefix="dou_pdf_", suffix=".pdf")
            total_bytes = 0
            primeiros_bytes = b""
            amostra_bruta = b""
            try:
                with os.fdopen(fd, "wb") as f:
                    for bloco in resp.iter_content(chunk_size=65536):
                        if not bloco:
                            continue
                        if len(primeiros_bytes) < 16:
                            primeiros_bytes += bloco[: 16 - len(primeiros_bytes)]
                        if len(amostra_bruta) < 8192:
                            amostra_bruta += bloco[: 8192 - len(amostra_bruta)]
                        f.write(bloco)
                        total_bytes += len(bloco)
            except Exception:
                _apagar_arquivo_silencioso(caminho_temp)
                raise

            elapsed = round(time.monotonic() - t0, 3)
            eh_pdf = total_bytes > 0 and primeiros_bytes.lstrip().startswith(b"%PDF")
            amostra_txt = None if eh_pdf else _extrair_amostra_texto_resposta(amostra_bruta)
            if meta_out is not None:
                meta_out.update({
                    "url_sem_chave": _remover_chave_url(url),
                    "http_status": status,
                    "bytes": total_bytes,
                    "tempo_s": elapsed,
                    "amostra_resposta": amostra_txt,
                    "caminho_pdf_temporario": caminho_temp,
                })

            if not eh_pdf:
                _apagar_arquivo_silencioso(caminho_temp)
                return None, f"HTTP {status} (resposta_nao_pdf, {total_bytes} bytes)"

            return caminho_temp, "ok"

    except Exception as e:
        _apagar_arquivo_silencioso(caminho_temp)
        elapsed = round(time.monotonic() - t0, 3)
        if meta_out is not None:
            meta_out.update({
                "url_sem_chave": _remover_chave_url(url),
                "http_status": None,
                "bytes": 0,
                "tempo_s": elapsed,
            })
        return None, f"erro_rede: {e}"


def _apagar_arquivo_silencioso(caminho: Optional[str]) -> None:
    if caminho and os.path.exists(caminho):
        try:
            os.remove(caminho)
        except OSError:
            pass


def _extrair_sumario(paginas_texto: List[str]) -> Tuple[List[Tuple[int, str]], int]:
    """
    Lê o sumário nas primeiras páginas do PDF.
    Retorna (lista_ordenada_de_(pagina_impressa, nome_orgao), qtd_paginas_de_sumario).
    """
    entradas: List[Tuple[int, str]] = []
    vistas = set()
    rgx_linha_sum = re.compile(r"^(.+?)\s*(?:\.{2,}|(?:\.\s+){2,}|…+)\s*(\d{1,5})\s*$")
    paginas_sumario = 0

    for idx in range(min(4, len(paginas_texto))):
        txt = paginas_texto[idx] or ""
        achou_na_pagina = 0
        for linha_raw in txt.splitlines():
            linha = re.sub(r"\s+", " ", linha_raw).strip()
            if not linha:
                continue
            m = rgx_linha_sum.match(linha)
            if not m:
                continue
            nome = m.group(1).strip(" .-\t")
            pag = int(m.group(2))
            if not nome or pag <= 0:
                continue
            # Ignora cabeçalho "Página" ou linhas muito curtas
            if len(nome) < 3 or _sem_acentos_lower(nome) in ("sumario", "pagina", "secao"):
                continue
            chave = (pag, _sem_acentos_lower(nome))
            if chave not in vistas:
                vistas.add(chave)
                entradas.append((pag, nome))
                achou_na_pagina += 1
        if achou_na_pagina > 0:
            paginas_sumario = idx + 1
        elif idx == 0 and "sumário" in txt.lower():
            paginas_sumario = 1
        elif idx > 0:
            break

    entradas.sort(key=lambda x: x[0])
    return entradas, paginas_sumario


def _detectar_numero_edicao_e_pagina(texto_pagina: str) -> Tuple[Optional[str], Optional[int]]:
    """Extrai (numero_edicao, pagina_impressa) do cabeçalho/rodapé de uma página do DOU."""
    linhas = [re.sub(r"\s+", " ", ln).strip() for ln in (texto_pagina or "").splitlines() if ln.strip()]
    if not linhas:
        return None, None

    num_edicao: Optional[str] = None
    pagina_imp: Optional[int] = None

    cabecalho = linhas[:10]
    rodape = linhas[-6:] if len(linhas) > 10 else []

    for ln in cabecalho:
        if num_edicao is None:
            m_ed = re.search(r"\bN[ºo°]\s*(\d+[A-Za-z]?)\s*,", ln)
            if m_ed:
                num_edicao = m_ed.group(1)

        # Página impressa no cabeçalho: linha só com dígitos ou número colado ao ISSN / Seção
        if pagina_imp is None:
            if re.fullmatch(r"\d{1,5}", ln):
                val = int(ln)
                if 1 <= val <= 9999:
                    pagina_imp = val
            else:
                m_issn = re.search(r"ISSN\s+\d{4}-\d{4}\s+(\d{1,5})\b", ln, re.I)
                if m_issn:
                    pagina_imp = int(m_issn.group(1))
                else:
                    m_sec = re.search(r"^(\d{1,5})\s+Di[áa]rio\s+Oficial\s+da\s+Uni[ãa]o", ln, re.I)
                    if m_sec:
                        pagina_imp = int(m_sec.group(1))

    if pagina_imp is None:
        for ln in rodape:
            if re.fullmatch(r"\d{1,5}", ln):
                val = int(ln)
                if 1 <= val <= 9999:
                    pagina_imp = val
                    break

    return num_edicao, pagina_imp


def _mapear_paginas_impressas(
    paginas_texto: List[str],
    paginas_sumario: int,
) -> Tuple[List[int], str]:
    """
    Calcula o número da página impressa para cada página do PDF,
    conferindo o deslocamento entre o índice no arquivo e a numeração impressa.
    Também extrai `numero_edicao` do cabeçalho caso não tenha vindo da lista.
    """
    n = len(paginas_texto)
    detectadas: List[Optional[int]] = [None] * n
    edicao_detectada = ""
    deslocamentos: List[int] = []

    for idx, txt in enumerate(paginas_texto):
        ed, pag = _detectar_numero_edicao_e_pagina(txt)
        if ed and not edicao_detectada:
            edicao_detectada = ed
        detectadas[idx] = pag
        if pag is not None and idx >= max(1, paginas_sumario):
            deslocamentos.append((idx + 1) - pag)

    # Deslocamento mediano (ex.: se página 2 do PDF é página impressa 1, deslocamento = 1; se página 1 é 1, deslocamento = 0)
    if deslocamentos:
        deslocamentos.sort()
        deslocamento = deslocamentos[len(deslocamentos) // 2]
    else:
        deslocamento = 0

    resultado: List[int] = []
    for idx in range(n):
        esperada = max(1, (idx + 1) - deslocamento)
        det = detectadas[idx]
        if det is not None and abs(det - esperada) <= 2:
            resultado.append(det)
        else:
            resultado.append(esperada)

    return resultado, edicao_detectada


def _normalizar_chave_orgao(nome: str) -> str:
    """Normaliza nome de órgão para comparação com o sumário (sem acentos, minúsculas, hífens padronizados)."""
    s = _sem_acentos_lower(nome)
    s = re.sub(r"[–—]", "-", s)
    s = re.sub(r"\s*-\s*", "-", s)
    s = s.strip(" .:-")
    return re.sub(r"\s+", " ", s)


@dataclass
class LinhaPdf:
    """Linha extraída de uma página do PDF com metadados tipográficos."""
    texto: str
    tamanho: float = 0.0
    tamanho_max: float = 0.0
    negrito: bool = False
    fonte: str = ""


def _tamanho_efetivo_fonte(cm: Any, tm: Any, font_size: Any) -> float:
    """Calcula o tamanho efetivo da fonte em pontos a partir de font_size, tm e cm."""
    try:
        fs = float(font_size or 0.0)
    except (TypeError, ValueError):
        fs = 0.0
    if fs <= 0.0:
        fs = 1.0

    escala_tm = 1.0
    if tm and len(tm) >= 4:
        try:
            s_y = math.hypot(float(tm[2]), float(tm[3]))
            s_x = math.hypot(float(tm[0]), float(tm[1]))
            escala_tm = s_y if s_y > 0 else (s_x if s_x > 0 else 1.0)
        except (TypeError, ValueError):
            escala_tm = 1.0

    escala_cm = 1.0
    if cm and len(cm) >= 4:
        try:
            c_y = math.hypot(float(cm[2]), float(cm[3]))
            c_x = math.hypot(float(cm[0]), float(cm[1]))
            escala_cm = c_y if c_y > 0 else (c_x if c_x > 0 else 1.0)
        except (TypeError, ValueError):
            escala_cm = 1.0

    return round(fs * escala_tm * escala_cm, 2)


def _nome_fonte(font_dict: Any) -> str:
    if not font_dict:
        return ""
    try:
        bf = font_dict.get("/BaseFont", "")
        return str(bf or "")
    except Exception:
        return ""


def _fonte_eh_negrito(nome_fonte: str) -> bool:
    n = (nome_fonte or "").lower()
    return bool(
        re.search(
            r"bold|semibold|demibold|demi|black|heavy|extrabold|ultrabold|[-_,]bd\b|[-_,]b\b",
            n,
        )
    )


def _extrair_linhas_com_fonte(page: Any) -> Tuple[str, List[LinhaPdf]]:
    """
    Extrai o texto e as linhas com metadados de fonte/tamanho de uma página do pypdf
    em uma única passagem via `extract_text(visitor_text=...)`.
    """
    linhas_out: List[LinhaPdf] = []
    partes_txt: List[str] = []
    chars_total = 0
    chars_negrito = 0
    peso_tam: Dict[float, int] = {}
    peso_fonte: Dict[str, int] = {}
    tam_max = 0.0

    def _fechar_linha() -> None:
        nonlocal partes_txt, chars_total, chars_negrito, peso_tam, peso_fonte, tam_max
        texto = re.sub(r"\s+", " ", "".join(partes_txt)).strip()
        if texto:
            if peso_tam:
                tam_dom = max(peso_tam.items(), key=lambda kv: (kv[1], kv[0]))[0]
            else:
                tam_dom = 0.0
            if peso_fonte:
                fonte_dom = max(peso_fonte.items(), key=lambda kv: kv[1])[0]
            else:
                fonte_dom = ""
            eh_neg = (chars_negrito / chars_total) >= 0.6 if chars_total > 0 else False
            linhas_out.append(
                LinhaPdf(
                    texto=texto,
                    tamanho=tam_dom,
                    tamanho_max=tam_max,
                    negrito=eh_neg,
                    fonte=fonte_dom,
                )
            )
        partes_txt = []
        chars_total = 0
        chars_negrito = 0
        peso_tam = {}
        peso_fonte = {}
        tam_max = 0.0

    def _visitor(text: str, cm: Any, tm: Any, font_dict: Any, font_size: Any) -> None:
        nonlocal chars_total, chars_negrito, tam_max
        if not text:
            return
        tam = _tamanho_efetivo_fonte(cm, tm, font_size)
        nome_f = _nome_fonte(font_dict)
        eh_neg = _fonte_eh_negrito(nome_f)

        segmentos = text.split("\n")
        for idx_seg, seg in enumerate(segmentos):
            if seg:
                partes_txt.append(seg)
                n_ch = sum(1 for c in seg if not c.isspace())
                if n_ch > 0:
                    chars_total += n_ch
                    if eh_neg:
                        chars_negrito += n_ch
                    peso_tam[tam] = peso_tam.get(tam, 0) + n_ch
                    if nome_f:
                        peso_fonte[nome_f] = peso_fonte.get(nome_f, 0) + n_ch
                    if tam > tam_max:
                        tam_max = tam
            if idx_seg < len(segmentos) - 1:
                _fechar_linha()

    try:
        txt = page.extract_text(visitor_text=_visitor) or ""
    except TypeError:
        # Fallback caso algum objeto de página simulado não aceite visitor_text
        try:
            txt = page.extract_text() or ""
        except Exception:
            txt = ""
    except Exception:
        txt = ""

    _fechar_linha()

    if not linhas_out and txt:
        for raw in txt.splitlines():
            ln = re.sub(r"\s+", " ", raw).strip()
            if ln:
                linhas_out.append(LinhaPdf(texto=ln))

    return txt, linhas_out


def _calcular_tamanho_corpo(
    linhas_por_pag: Dict[int, List[LinhaPdf]],
    paginas_sumario: int,
) -> float:
    """Estima o tamanho de fonte dominante do corpo do texto (moda ponderada por caracteres)."""
    cont_longas: Counter = Counter()
    cont_todas: Counter = Counter()

    for idx_pag, linhas in linhas_por_pag.items():
        if idx_pag < paginas_sumario and len(linhas_por_pag) > paginas_sumario:
            continue
        for ln in linhas:
            if ln.tamanho <= 0.0:
                continue
            if _REGEX_CABECALHO_RODAPE.match(ln.texto):
                continue
            n_ch = sum(1 for c in ln.texto if not c.isspace())
            if n_ch <= 0:
                continue
            tam_arred = round(ln.tamanho, 1)
            cont_todas[tam_arred] += n_ch
            if len(ln.texto) >= 20 and not ln.negrito:
                cont_longas[tam_arred] += n_ch

    if cont_longas:
        return float(cont_longas.most_common(1)[0][0])
    if cont_todas:
        return float(cont_todas.most_common(1)[0][0])
    return 0.0


def _linha_eh_destaque_orgao(linha: LinhaPdf, tamanho_corpo: float) -> bool:
    """Retorna True se a linha está em negrito e em tamanho maior que o corpo do texto."""
    if tamanho_corpo <= 0.0 or linha.tamanho <= 0.0:
        return False
    return bool(linha.negrito and linha.tamanho >= tamanho_corpo + 0.35)


def _atualizar_pilha_orgaos(
    pilha: List[Tuple[int, str]],
    nivel: int,
    nome: str,
) -> List[Tuple[int, str]]:
    """
    Atualiza a pilha de níveis hierárquicos [(nivel, nome), ...].
    Ao aparecer um título de nível N, descarta os níveis >= N e empilha (N, nome).
    """
    nova = [(nv, nm) for nv, nm in pilha if nv < nivel]
    nome_limpo = re.sub(r"\s+", " ", (nome or "").strip())
    if nome_limpo:
        if not nova or _normalizar_chave_orgao(nova[-1][1]) != _normalizar_chave_orgao(nome_limpo):
            nova.append((nivel, nome_limpo))
    return nova


def _calcular_faixas_sumario(
    sumario: List[Tuple[int, str]],
    total_paginas_imp: int,
) -> List[Tuple[int, int, str]]:
    """
    Calcula (pagina_inicio, pagina_fim, nome_orgao) para cada entrada do sumário.
    A página final inclui a página de fronteira do órgão seguinte (pois o órgão pode terminar no meio dela).
    """
    if not sumario:
        return []
    faixas: List[Tuple[int, int, str]] = []
    n = len(sumario)
    for idx, (pag_ini, nome) in enumerate(sumario):
        if idx + 1 < n:
            pag_fim = max(pag_ini, sumario[idx + 1][0])
        else:
            pag_fim = max(pag_ini, total_paginas_imp)
        faixas.append((pag_ini, pag_fim, nome))
    return faixas


def _selecionar_indices_orgaos_alvo(
    sumario: List[Tuple[int, str]],
    orgaos_alvo: Optional[List[str]],
    total_paginas_pdf: int,
    deslocamento: int,
) -> Optional[List[int]]:
    """
    Retorna lista ordenada de índices 0-based do PDF a extrair para `orgaos_alvo`,
    cobrindo cada faixa do sumário mais 1 página antes e 1 página depois.
    Retorna None se não houver filtro aplicável (extrair todas as páginas).
    Retorna [] se o sumário existe mas nenhum órgão-alvo consta nele.
    """
    if not orgaos_alvo or not sumario or total_paginas_pdf <= 0:
        return None
    alvos_norm = {_normalizar_chave_orgao(o) for o in orgaos_alvo if (o or "").strip()}
    if not alvos_norm:
        return None

    total_paginas_imp = max(1, total_paginas_pdf - deslocamento)
    faixas = _calcular_faixas_sumario(sumario, total_paginas_imp)
    indices: set = set()
    for pag_ini, pag_fim, nome in faixas:
        if _normalizar_chave_orgao(nome) in alvos_norm:
            p_start = max(1, pag_ini - 1)
            p_end = min(total_paginas_imp, pag_fim + 1)
            for p_imp in range(p_start, p_end + 1):
                idx_pdf = (p_imp - 1) + deslocamento
                if 0 <= idx_pdf < total_paginas_pdf:
                    indices.add(idx_pdf)
    return sorted(indices)


def _info_sumario_pagina(
    sumario: List[Tuple[int, str]],
    pagina_impressa: int,
) -> Tuple[str, List[str]]:
    """
    Retorna (orgao_anterior, orgaos_iniciando_nesta_pagina) para `pagina_impressa`.
    - orgao_anterior: último órgão do sumário com pag_ini < pagina_impressa ("" se nenhum).
    - orgaos_iniciando_nesta_pagina: órgãos do sumário com pag_ini == pagina_impressa, na ordem do sumário.
    """
    if not sumario:
        return "", []
    org_ant = ""
    iniciam: List[str] = []
    for pag_ini, nome in sumario:
        if pag_ini < pagina_impressa:
            org_ant = nome
        elif pag_ini == pagina_impressa:
            iniciam.append(nome)
        else:
            break
    return org_ant, iniciam


def _eh_linha_maiuscula(linha: str) -> bool:
    letras = [c for c in linha if c.isalpha()]
    if len(letras) < 3:
        return False
    maiusc = sum(1 for c in letras if c.isupper())
    return (maiusc / len(letras)) >= 0.85


def _detectar_tipo_ato(titulo: str) -> Optional[str]:
    """Se a linha em maiúsculas for início de ato do DOU, retorna o artType; senão None."""
    s = re.sub(r"\s+", " ", (titulo or "").strip())
    if not s or len(s) < 4 or len(s) > 220:
        return None
    if not _eh_linha_maiuscula(s):
        return None
    if _REGEX_NAO_TITULO.match(s):
        return None
    # Não confundir título com frase terminada em ponto final (exceto abreviação ou "S/N.")
    if s.endswith(".") and not re.search(r"(?:S/N|N[ºO°])\.$", s):
        return None

    for tipo, rgx in _TIPOS_ATO_PADROES:
        if rgx.match(s):
            return tipo
    return None


def _detectar_nivel_suborgao(linha: str, permitir_caixa_mista: bool = False) -> Optional[int]:
    """
    Retorna nível (1, 2 ou 3) se a linha for título de subórgão.
    Quando `permitir_caixa_mista=True` (título reconhecido pela fonte em negrito e maior que o corpo),
    aceita também caixa mista/título além de caixa alta.
    """
    s = re.sub(r"\s+", " ", (linha or "").strip())
    if not s or len(s) < 5 or len(s) > 160:
        return None
    if not permitir_caixa_mista and not _eh_linha_maiuscula(s):
        return None
    if s.endswith((".", ";", ":", ",")):
        return None
    s_upper = s.upper()
    if re.search(r"\bN[ºO°]\s*\d|\bDE\s+\d{1,2}\s+DE\s+", s_upper):
        return None
    if _detectar_tipo_ato(s) is not None:
        return None
    for nivel, rgx in _PREFIXOS_SUBORGAO:
        if rgx.match(s_upper):
            return nivel
    return None


def _limpar_linhas_pagina(texto_pagina: str, pagina_impressa: int) -> List[str]:
    """Remove cabeçalhos/rodapés repetitivos do DOU e devolve linhas úteis da página."""
    saida: List[str] = []
    for raw in (texto_pagina or "").splitlines():
        ln = re.sub(r"\s+", " ", raw).strip()
        if not ln:
            continue
        if _REGEX_CABECALHO_RODAPE.match(ln):
            continue
        if ln == str(pagina_impressa):
            continue
        saida.append(ln)
    return saida


def _limpar_linhas_com_fonte(linhas_raw: List[LinhaPdf], pagina_impressa: int) -> List[LinhaPdf]:
    """Remove cabeçalhos/rodapés repetitivos do DOU preservando metadados tipográficos."""
    saida: List[LinhaPdf] = []
    pag_str = str(pagina_impressa)
    for ln in linhas_raw:
        txt = ln.texto
        if not txt:
            continue
        if _REGEX_CABECALHO_RODAPE.match(txt):
            continue
        if txt == pag_str:
            continue
        saida.append(ln)
    return saida


def _eh_continuacao_cabecalho_maiusculo(linha_atual: str, proxima: str) -> bool:
    """Verifica se `proxima` continua um título de órgão ou ato quebrado em coluna estreita."""
    if not proxima or not _eh_linha_maiuscula(proxima):
        return False
    if len(proxima) > 100:
        return False
    if _REGEX_NAO_TITULO.match(proxima):
        return False
    if _detectar_tipo_ato(proxima) is not None:
        return False
    if _REGEX_ORGAO_TOPO.match(proxima):
        return False
    if _detectar_nivel_suborgao(proxima) is not None:
        return False
    # Continua se a linha atual termina com preposição/conjunção/vírgula/hífen ou número incompleto
    if re.search(
        r"(?:\b(?:DE|DA|DO|DAS|DOS|E|EM|NA|NO|NAS|NOS|A|O|PARA|POR|COM|N[ºO°]|AO|ÀS?|PELA|PELO)|[,-/])$",
        linha_atual,
    ):
        return True
    # Ou se a próxima linha é continuação óbvia de data/número (ex.: "DEZEMBRO DE 2026", "Nº 123, DE ...")
    if re.match(
        r"^(?:N[ºO°]\s*\d|DE\s+\d{1,2}\s+DE\s+|(?:JANEIRO|FEVEREIRO|MAR[ÇC]O|ABRIL|MAIO|JUNHO|JULHO|AGOSTO|SETEMBRO|OUTUBRO|NOVEMBRO|DEZEMBRO)\s+DE\s+\d{4}|20\d{2}$)",
        proxima,
    ):
        return True
    return False


def _eh_continuacao_cabecalho_orgao(
    linha_atual: LinhaPdf,
    proxima: LinhaPdf,
    eh_destaque: bool,
    mapa_sumario_norm: Dict[str, str],
) -> bool:
    """Verifica se `proxima` continua um título de subórgão quebrado em coluna estreita."""
    txt_prox = proxima.texto
    if not txt_prox or len(txt_prox) > 100:
        return False
    if txt_prox.endswith((".", ";", ":")):
        return False
    txt_prox_up = txt_prox.upper()
    if _REGEX_NAO_TITULO.match(txt_prox_up):
        return False
    if _detectar_tipo_ato(txt_prox) is not None:
        return False
    if _normalizar_chave_orgao(txt_prox) in mapa_sumario_norm:
        return False
    if re.search(r"\bN[ºO°]\s*\d|\bDE\s+\d{1,2}\s+DE\s+", txt_prox_up):
        return False

    if eh_destaque:
        if not proxima.negrito:
            return False
        if linha_atual.tamanho > 0 and proxima.tamanho > 0:
            if abs(proxima.tamanho - linha_atual.tamanho) > 0.5:
                return False
        if _detectar_nivel_suborgao(txt_prox, permitir_caixa_mista=True) is not None:
            return False
        if re.search(
            r"(?:\b(?:de|da|do|das|dos|e|em|na|no|nas|nos|a|o|para|por|com|ao|às?|pela|pelo)|[,-/])$",
            linha_atual.texto,
            re.I,
        ):
            return True
        if len(txt_prox) <= 60:
            return True
        return False

    return _eh_continuacao_cabecalho_maiusculo(linha_atual.texto, txt_prox)


def _orgao_sumario_para_pagina(sumario: List[Tuple[int, str]], pagina_impressa: int) -> Tuple[str, int]:
    """Retorna (orgao_topo, pagina_inicial_no_sumario) cuja faixa cobre `pagina_impressa`."""
    if not sumario:
        return "", 0
    escolhido = sumario[0][1]
    pag_ini_esc = sumario[0][0]
    for pag_ini, nome in sumario:
        if pag_ini <= pagina_impressa:
            escolhido = nome
            pag_ini_esc = pag_ini
        else:
            break
    return escolhido, pag_ini_esc


def _texto_eh_suspeito(titulo: str, texto_integral: str) -> bool:
    """Marca `texto_suspeito=True` quando o texto extraído do ato está vazio ou ilegível."""
    corpo = texto_integral
    if titulo and corpo.startswith(titulo):
        corpo = corpo[len(titulo):].strip()
    if len(corpo) < 15:
        return True
    if "\ufffd" in corpo or "(cid:" in corpo.lower():
        return True
    total_chars = len(corpo)
    letras = sum(1 for c in corpo if c.isalpha())
    if total_chars > 0 and (letras / total_chars) < 0.40:
        return True
    tokens = corpo.split()
    if len(tokens) >= 12:
        tokens_1char = sum(1 for t in tokens if len(t) == 1 and t.isalpha())
        if (tokens_1char / len(tokens)) > 0.35:
            return True
    return False


def extrair_atos_pdf(
    caminho_pdf: str,
    secao: str,
    data_str: str,
    numero_edicao: str = "",
    jornal: str = "",
    meta_out: Optional[Dict[str, Any]] = None,
    orgaos_alvo: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Extrai os atos de um PDF de seção do DOU no mesmo formato do INLABS.
    Campos: pubName, title, artType, hierarchyStr, hierarchyList, numberPage,
    pubDate, editionNumber, content, texto_integral, url_oficial, urlTitle, origem_pdf.

    Se `orgaos_alvo` for informado (lista de nomes de órgãos de topo do sumário),
    lê o sumário e extrai apenas as páginas das faixas desses órgãos (±1 página).
    """
    t0_ext = time.monotonic()
    data_obj = _normalizar_data(data_str)
    data_br = data_obj.strftime("%d/%m/%Y")
    data_compacta = data_obj.strftime("%Y%m%d")
    secao_lower = (secao or "do1").strip().lower()
    pub_name = secao_lower.upper()
    codigo_jornal = (jornal or "").strip() or JORNAL_PADRAO_POR_SECAO.get(secao_lower, "515")

    reader = PdfReader(caminho_pdf)
    total_paginas_pdf = len(reader.pages)
    if meta_out is not None:
        meta_out["total_paginas_pdf"] = total_paginas_pdf

    if total_paginas_pdf == 0:
        if meta_out is not None:
            meta_out["paginas_extraidas"] = 0
            meta_out["tempo_extracao_s"] = 0.0
            meta_out["segundos_extracao_por_pagina"] = 0.0
        return []

    # Cache de páginas extraídas nesta execução: idx_pdf -> (texto, linhas_com_fonte)
    cache_paginas: Dict[int, Tuple[str, List[LinhaPdf]]] = {}

    def _obter_pagina(idx: int) -> Tuple[str, List[LinhaPdf]]:
        if idx not in cache_paginas:
            cache_paginas[idx] = _extrair_linhas_com_fonte(reader.pages[idx])
        return cache_paginas[idx]

    # 1. Lê apenas as páginas iniciais necessárias para o sumário (até 4, parando ao fim do sumário)
    rgx_linha_sumario = re.compile(r"^.+?\s*(?:\.{2,}|(?:\.\s+){2,}|…+)\s*\d{1,5}\s*$")
    paginas_iniciais_texto: List[str] = []
    for idx in range(min(4, total_paginas_pdf)):
        txt_i, _ = _obter_pagina(idx)
        paginas_iniciais_texto.append(txt_i)
        if idx > 0 and not any(rgx_linha_sumario.match(re.sub(r"\s+", " ", ln).strip()) for ln in txt_i.splitlines()):
            break

    sumario, paginas_sumario = _extrair_sumario(paginas_iniciais_texto)

    # 2. Determina deslocamento entre índice do PDF e página impressa (e número da edição)
    edicao_pdf = ""
    deslocamentos_amostra: List[int] = []
    indices_amostra = list(range(len(paginas_iniciais_texto)))
    # Garante pelo menos 1 página após o sumário para confirmar o deslocamento
    for extra_idx in (paginas_sumario, paginas_sumario + 1):
        if 0 <= extra_idx < total_paginas_pdf and extra_idx not in indices_amostra:
            _obter_pagina(extra_idx)
            indices_amostra.append(extra_idx)

    for idx in sorted(set(indices_amostra)):
        txt_i, _ = cache_paginas[idx]
        ed_i, pag_i = _detectar_numero_edicao_e_pagina(txt_i)
        if ed_i and not edicao_pdf:
            edicao_pdf = ed_i
        if pag_i is not None and idx >= max(1, paginas_sumario):
            deslocamentos_amostra.append((idx + 1) - pag_i)

    if deslocamentos_amostra:
        deslocamentos_amostra.sort()
        deslocamento = deslocamentos_amostra[len(deslocamentos_amostra) // 2]
    else:
        deslocamento = 0

    # 3. Seleciona quais páginas extrair (todas ou apenas as faixas de orgaos_alvo ±1 página)
    indices_alvo = _selecionar_indices_orgaos_alvo(
        sumario=sumario,
        orgaos_alvo=orgaos_alvo,
        total_paginas_pdf=total_paginas_pdf,
        deslocamento=deslocamento,
    )

    if indices_alvo is not None:
        indices_processar = indices_alvo
    else:
        indices_processar = list(range(total_paginas_pdf))

    for idx in indices_processar:
        _obter_pagina(idx)

    # Refina mapeamento de páginas impressas nas páginas extraídas
    paginas_impressas_mapa: Dict[int, int] = {}
    deslocamentos_todos: List[int] = list(deslocamentos_amostra)
    detectadas_mapa: Dict[int, Optional[int]] = {}
    for idx in sorted(cache_paginas.keys()):
        txt_i, _ = cache_paginas[idx]
        ed_i, pag_i = _detectar_numero_edicao_e_pagina(txt_i)
        if ed_i and not edicao_pdf:
            edicao_pdf = ed_i
        detectadas_mapa[idx] = pag_i
        if pag_i is not None and idx >= max(1, paginas_sumario):
            deslocamentos_todos.append((idx + 1) - pag_i)

    if deslocamentos_todos:
        deslocamentos_todos.sort()
        deslocamento = deslocamentos_todos[len(deslocamentos_todos) // 2]

    for idx in indices_processar:
        esperada = max(1, (idx + 1) - deslocamento)
        det = detectadas_mapa.get(idx)
        if det is not None and abs(det - esperada) <= 2:
            paginas_impressas_mapa[idx] = det
        else:
            paginas_impressas_mapa[idx] = esperada

    edicao_final = (numero_edicao or "").strip() or edicao_pdf

    if not indices_processar:
        tempo_ext = round(time.monotonic() - t0_ext, 3)
        pags_ext = len(cache_paginas)
        if meta_out is not None:
            meta_out["paginas_extraidas"] = pags_ext
            meta_out["tempo_extracao_s"] = tempo_ext
            meta_out["segundos_extracao_por_pagina"] = round(tempo_ext / pags_ext, 4) if pags_ext > 0 else 0.0
        return []

    linhas_por_pag: Dict[int, List[LinhaPdf]] = {idx: cache_paginas[idx][1] for idx in indices_processar}
    tamanho_corpo = _calcular_tamanho_corpo(linhas_por_pag, paginas_sumario)

    # Mapa normalizado dos órgãos do sumário (trava do órgão de topo)
    mapa_sumario_norm: Dict[str, str] = {}
    paginas_por_orgao_sumario: Dict[str, List[int]] = {}
    for pag_s, nome_s in sumario:
        chave_s = _normalizar_chave_orgao(nome_s)
        mapa_sumario_norm[chave_s] = nome_s
        paginas_por_orgao_sumario.setdefault(chave_s, []).append(pag_s)

    # Pilha hierárquica: [(0, topo), (1, vinculada), (2, unidade), (3, setor)]
    pilha_orgaos: List[Tuple[int, str]] = []
    atos_brutos: List[Dict[str, Any]] = []
    ato_atual: Optional[Dict[str, Any]] = None
    ordem_por_pagina: Dict[int, int] = {}

    def _orgao_topo_atual() -> str:
        for nv, nm in pilha_orgaos:
            if nv == 0:
                return nm
        return ""

    def _hierarquia_atual(pag_imp: int) -> List[str]:
        if pilha_orgaos:
            return [nm for _, nm in pilha_orgaos]
        org_s, _ = _orgao_sumario_para_pagina(sumario, pag_imp)
        return [org_s] if org_s else []

    def _fechar_ato() -> None:
        nonlocal ato_atual
        if ato_atual is None:
            return
        linhas_corpo = ato_atual["linhas"]
        texto_integral = re.sub(r"\s+", " ", " ".join(linhas_corpo)).strip()
        # Junta palavras hifenizadas na quebra de linha de coluna (ex.: "administra- ção" -> "administração")
        texto_integral = re.sub(r"([A-Za-zÀ-ÿ])-\s+([a-zà-ÿ])", r"\1\2", texto_integral)
        titulo_limpo = re.sub(r"\s+", " ", ato_atual["title"]).strip()
        if not texto_integral.startswith(titulo_limpo):
            texto_integral = f"{titulo_limpo} {texto_integral}".strip()

        pag_imp = ato_atual["pagina_impressa"]
        ordem_por_pagina[pag_imp] = ordem_por_pagina.get(pag_imp, 0) + 1
        ordem = ordem_por_pagina[pag_imp]

        hier_list = ato_atual["hierarchyList"]
        hier_str = "/".join(hier_list)
        url_oficial = (
            f"{URL_VISUALIZA_DOU}?data={data_br}&jornal={codigo_jornal}&pagina={pag_imp}"
        )
        url_title = f"pdf-{data_compacta}-{secao_lower}-{pag_imp}-{ordem}"

        item: Dict[str, Any] = {
            "pubName": pub_name,
            "title": titulo_limpo,
            "content": texto_integral[:MAX_CHARS_CONTENT].strip(),
            "artType": ato_atual["artType"],
            "hierarchyStr": hier_str,
            "hierarchyList": hier_list,
            "hierarchyLevelSize": len(hier_list),
            "numberPage": str(pag_imp),
            "pubDate": data_br,
            "editionNumber": edicao_final,
            "titulo": "",
            "subTitulo": "",
            "urlTitle": url_title,
            "url_oficial": url_oficial,
            "texto_integral": texto_integral,
            "origem_pdf": True,
        }
        if _texto_eh_suspeito(titulo_limpo, texto_integral):
            item["texto_suspeito"] = True

        atos_brutos.append(item)
        ato_atual = None

    def _tentar_casar_orgao_topo_sumario(
        linhas_pag: List[LinhaPdf],
        pos: int,
        pag_imp: int,
        validos_na_pag_norm: set,
    ) -> Tuple[Optional[str], int]:
        """
        Verifica se a partir de `pos` (1 a 3 linhas consecutivas com fonte de destaque)
        há um cabeçalho de órgão de topo que coincide com o sumário.
        Retorna (nome_orgao_sumario, indice_final_consumido) ou (None, pos).
        """
        ln0 = linhas_pag[pos]
        eh_dest0 = _linha_eh_destaque_orgao(ln0, tamanho_corpo)
        # Se há metadados de fonte no PDF, exige destaque tipográfico; se não há, aceita maiúsculas
        if tamanho_corpo > 0.0:
            if not eh_dest0:
                return None, pos
        else:
            if not _eh_linha_maiuscula(ln0.texto):
                return None, pos

        # Tenta combinar 3, 2 ou 1 linhas consecutivas de destaque com tamanho compatível
        max_span = min(3, len(linhas_pag) - pos)
        for span in range(max_span, 0, -1):
            if span > 1:
                compativel = True
                for k in range(1, span):
                    lnk = linhas_pag[pos + k]
                    if tamanho_corpo > 0.0:
                        if not _linha_eh_destaque_orgao(lnk, tamanho_corpo):
                            compativel = False
                            break
                        if abs(lnk.tamanho - ln0.tamanho) > 0.6:
                            compativel = False
                            break
                    else:
                        if not _eh_linha_maiuscula(lnk.texto):
                            compativel = False
                            break
                if not compativel:
                    continue
            cand_txt = " ".join(linhas_pag[pos + k].texto for k in range(span))
            cand_norm = _normalizar_chave_orgao(cand_txt)
            if cand_norm in mapa_sumario_norm:
                # Aceita se for válido na página atual ou iniciar dentro de ±1 página no sumário
                pags_ini = paginas_por_orgao_sumario.get(cand_norm, [])
                eh_proximo = any(abs(p - pag_imp) <= 1 for p in pags_ini)
                if cand_norm in validos_na_pag_norm or eh_proximo:
                    return mapa_sumario_norm[cand_norm], pos + span - 1

        return None, pos

    idx_anterior: Optional[int] = None

    for idx_pdf in indices_processar:
        pag_imp = paginas_impressas_mapa[idx_pdf]
        linhas = _limpar_linhas_com_fonte(linhas_por_pag[idx_pdf], pag_imp)

        # Em salto não contíguo (ex.: entre faixas de `orgaos_alvo`), fecha ato e reinicia pilha
        salto = idx_anterior is not None and idx_pdf != idx_anterior + 1
        if salto:
            _fechar_ato()
            pilha_orgaos = []
        idx_anterior = idx_pdf

        # Trava pelo sumário para o órgão de topo na página atual
        org_ant, iniciam_pag = _info_sumario_pagina(sumario, pag_imp)
        validos_na_pag_norm = set()
        if org_ant:
            validos_na_pag_norm.add(_normalizar_chave_orgao(org_ant))
        for nm_ini in iniciam_pag:
            validos_na_pag_norm.add(_normalizar_chave_orgao(nm_ini))

        if sumario:
            topo_atual = _orgao_topo_atual()
            if not iniciam_pag:
                # Página não é fronteira: o órgão de topo é obrigatoriamente o do sumário cuja faixa cobre a página
                org_cobertura = org_ant or sumario[0][1]
                if not topo_atual or _normalizar_chave_orgao(topo_atual) != _normalizar_chave_orgao(org_cobertura):
                    pilha_orgaos = _atualizar_pilha_orgaos(pilha_orgaos, 0, org_cobertura)
            else:
                # Página de fronteira: só troca de órgão quando o título reconhecido pela fonte coincidir com o seguinte
                if not topo_atual:
                    inicial = org_ant if org_ant else iniciam_pag[0]
                    pilha_orgaos = _atualizar_pilha_orgaos(pilha_orgaos, 0, inicial)
                elif _normalizar_chave_orgao(topo_atual) not in validos_na_pag_norm:
                    inicial = org_ant if org_ant else iniciam_pag[0]
                    pilha_orgaos = _atualizar_pilha_orgaos(pilha_orgaos, 0, inicial)

        i = 0
        while i < len(linhas):
            ln_obj = linhas[i]
            ln = ln_obj.texto

            # Pula linhas do próprio sumário nas páginas iniciais
            if idx_pdf < paginas_sumario and (
                rgx_linha_sumario.match(ln) or _sem_acentos_lower(ln) in ("sumario", "pagina", "página")
            ):
                i += 1
                continue

            # 1) Cabeçalho de órgão de topo (travado pelo sumário quando há sumário)
            if sumario:
                nome_topo, novo_i = _tentar_casar_orgao_topo_sumario(linhas, i, pag_imp, validos_na_pag_norm)
                if nome_topo is not None:
                    _fechar_ato()
                    pilha_orgaos = _atualizar_pilha_orgaos(pilha_orgaos, 0, nome_topo)
                    i = novo_i + 1
                    continue
            else:
                # Fallback apenas quando o PDF não possui sumário
                eh_dest0 = _linha_eh_destaque_orgao(ln_obj, tamanho_corpo)
                if (eh_dest0 or _eh_linha_maiuscula(ln)) and _REGEX_ORGAO_TOPO.match(ln.upper()):
                    _fechar_ato()
                    j = i
                    acum = ln
                    while j + 1 < len(linhas) and _eh_continuacao_cabecalho_orgao(
                        linhas[j], linhas[j + 1], eh_dest0, mapa_sumario_norm
                    ):
                        acum = f"{acum} {linhas[j + 1].texto}"
                        j += 1
                    pilha_orgaos = _atualizar_pilha_orgaos(pilha_orgaos, 0, _capitalizar_orgao(acum))
                    i = j + 1
                    continue

            # 2) Início de ato (título em maiúsculas)
            tipo_ato = _detectar_tipo_ato(ln)
            if tipo_ato is not None:
                _fechar_ato()
                titulo_acum = ln
                j = i
                # Junta até 2 linhas de continuação do título (número/data quebrados na coluna)
                while j + 1 < len(linhas) and (j - i) < 2 and _eh_continuacao_cabecalho_maiusculo(
                    titulo_acum, linhas[j + 1].texto
                ):
                    titulo_acum = f"{titulo_acum} {linhas[j + 1].texto}"
                    j += 1
                i = j
                # Reavalia tipo_ato no título completo (ex.: "EXTRATO DE\nTERMO ADITIVO")
                tipo_completo = _detectar_tipo_ato(titulo_acum) or tipo_ato
                ato_atual = {
                    "title": titulo_acum,
                    "artType": tipo_completo,
                    "pagina_impressa": pag_imp,
                    "hierarchyList": _hierarquia_atual(pag_imp),
                    "linhas": [titulo_acum],
                }
                i += 1
                continue

            # 3) Cabeçalho de subórgão (reconhecido pela fonte em destaque ou por maiúsculas)
            eh_dest = _linha_eh_destaque_orgao(ln_obj, tamanho_corpo)
            nivel_sub = _detectar_nivel_suborgao(ln, permitir_caixa_mista=eh_dest)
            if nivel_sub is not None:
                _fechar_ato()
                sub_acum = ln
                j = i
                while j + 1 < len(linhas) and (j - i) < 2 and _eh_continuacao_cabecalho_orgao(
                    linhas[j], linhas[j + 1], eh_dest, mapa_sumario_norm
                ):
                    sub_acum = f"{sub_acum} {linhas[j + 1].texto}"
                    j += 1
                i = j
                # Garante órgão de topo na pilha se ainda não existir
                if not _orgao_topo_atual() and sumario:
                    org_s, _ = _orgao_sumario_para_pagina(sumario, pag_imp)
                    if org_s:
                        pilha_orgaos = _atualizar_pilha_orgaos(pilha_orgaos, 0, org_s)
                pilha_orgaos = _atualizar_pilha_orgaos(pilha_orgaos, nivel_sub, _capitalizar_orgao(sub_acum))
                i += 1
                continue

            # 4) Linha de corpo do ato corrente
            if ato_atual is not None:
                ato_atual["linhas"].append(ln)

            i += 1

    _fechar_ato()

    tempo_ext = round(time.monotonic() - t0_ext, 3)
    pags_ext = len(cache_paginas)
    if meta_out is not None:
        meta_out["paginas_extraidas"] = pags_ext
        meta_out["tempo_extracao_s"] = tempo_ext
        meta_out["segundos_extracao_por_pagina"] = round(tempo_ext / pags_ext, 4) if pags_ext > 0 else 0.0

    return atos_brutos


def coletar_secao_pdf(
    data_str: str,
    secao: str = "do1",
    timeout_lista: int = 30,
    timeout_download: int = 120,
    *,
    sessao: Optional[requests.Session] = None,
    itens_lista: Optional[List[Dict[str, Any]]] = None,
    meta_lista_out: Optional[Dict[str, Any]] = None,
    orgaos_alvo: Optional[List[str]] = None,
    tempo_restante_s: Optional[float] = None,
) -> Dict[str, Any]:
    """
    Fluxo completo do plano B (PDF das seções) para uma data e seção.
    Devolve o mesmo contrato de `fonte_inlabs.coletar_secao_inlabs`, com:
      - sucesso, fonte ("pdf"), itens, erro, tipo_falha
      - tamanho_pdf_bytes, tempo_download_s, tempo_extracao_s, total_paginas_pdf
      - paginas_extraidas, segundos_extracao_por_pagina, amostra_resposta
      - caminho_pdf_temporario (sempre apagado no `finally`)
    Lê a lista do dia imediatamente antes de cada download (não reaproveita links).
    """
    secao_lower = (secao or "do1").strip().lower()
    base_res: Dict[str, Any] = {
        "sucesso": False,
        "fonte": "pdf",
        "tipo_falha": None,
        "erro": None,
        "itens": [],
        "tamanho_pdf_bytes": 0,
        "tempo_download_s": 0.0,
        "tempo_extracao_s": 0.0,
        "total_paginas_pdf": 0,
        "paginas_extraidas": 0,
        "segundos_extracao_por_pagina": 0.0,
        "caminho_pdf_temporario": None,
        "jornal": None,
        "numero_edicao": None,
        "url_pdf_sem_chave": None,
        "http_status_download": None,
        "amostra_resposta": None,
    }

    t0_coleta = time.monotonic()
    # Verificação de tempo suficiente antes de iniciar a coleta
    limite_efetivo_dl = float(timeout_download)
    if tempo_restante_s is not None:
        limite_efetivo_dl = min(limite_efetivo_dl, float(tempo_restante_s))
    if limite_efetivo_dl < MIN_TEMPO_INICIO_PDF_S:
        base_res["tipo_falha"] = "outro"
        base_res["erro"] = (
            f"Tempo insuficiente para iniciar coleta via PDF ({limite_efetivo_dl:.1f}s < {MIN_TEMPO_INICIO_PDF_S}s)."
        )
        return base_res

    timeout_lista_efetivo = int(min(timeout_lista, max(1, int(limite_efetivo_dl))))

    # 1. Lista do dia lida imediatamente antes de cada download (sem reaproveitar link)
    try:
        itens_lista_atual = listar_pdfs_do_dia(
            data_str,
            timeout=timeout_lista_efetivo,
            sessao=sessao,
            meta_out=meta_lista_out,
        )
    except ErroListaPdfDou as e:
        base_res["tipo_falha"] = e.tipo_falha
        base_res["erro"] = str(e)
        return base_res
    except Exception as e:
        base_res["tipo_falha"] = "outro"
        base_res["erro"] = f"Erro inesperado ao listar PDFs ({data_str}): {e}"
        return base_res

    alvo = next((it for it in itens_lista_atual if (it.get("secao") or "").lower() == secao_lower), None)
    if alvo is None:
        base_res["tipo_falha"] = "edicao_ausente"
        base_res["erro"] = f"PDF não encontrado na lista do dia ({data_str}, {secao_lower})."
        return base_res

    base_res["jornal"] = alvo.get("jornal")
    base_res["numero_edicao"] = alvo.get("numero_edicao")
    base_res["url_pdf_sem_chave"] = alvo.get("url_pdf_sem_chave") or _remover_chave_url(alvo.get("url_pdf", ""))

    # Recalcula tempo restante após a consulta da lista
    if tempo_restante_s is not None:
        restante_pos_lista = float(tempo_restante_s) - (time.monotonic() - t0_coleta)
        timeout_dl_efetivo = min(float(timeout_download), restante_pos_lista)
    else:
        timeout_dl_efetivo = float(timeout_download)

    if timeout_dl_efetivo < MIN_TEMPO_INICIO_PDF_S:
        base_res["tipo_falha"] = "outro"
        base_res["erro"] = (
            f"Tempo insuficiente após lista para baixar PDF ({timeout_dl_efetivo:.1f}s < {MIN_TEMPO_INICIO_PDF_S}s)."
        )
        return base_res

    # 2. Download do PDF em arquivo temporário
    meta_dl: Dict[str, Any] = {}
    caminho_temp, status_dl = baixar_pdf(
        alvo.get("url_pdf", ""),
        timeout=int(timeout_dl_efetivo),
        sessao=sessao,
        meta_out=meta_dl,
    )
    base_res["caminho_pdf_temporario"] = caminho_temp or meta_dl.get("caminho_pdf_temporario")
    base_res["tamanho_pdf_bytes"] = int(meta_dl.get("bytes", 0))
    base_res["tempo_download_s"] = float(meta_dl.get("tempo_s", 0.0))
    base_res["http_status_download"] = meta_dl.get("http_status")
    base_res["amostra_resposta"] = meta_dl.get("amostra_resposta")

    if not caminho_temp:
        if (
            status_dl.startswith("HTTP 401")
            or status_dl.startswith("HTTP 403")
            or status_dl.startswith("HTTP 429")
            or "resposta_nao_pdf" in status_dl
        ):
            base_res["tipo_falha"] = "acesso"
        elif status_dl.startswith("HTTP 404"):
            base_res["tipo_falha"] = "edicao_ausente"
        else:
            base_res["tipo_falha"] = "outro"
        base_res["erro"] = f"Falha ao baixar PDF ({data_str} {secao_lower}): {status_dl}"
        return base_res

    # 3. Extração e descarte obrigatório do PDF temporário no finally
    t0_ext = time.monotonic()
    meta_ext: Dict[str, Any] = {}
    try:
        itens = extrair_atos_pdf(
            caminho_pdf=caminho_temp,
            secao=secao_lower,
            data_str=data_str,
            numero_edicao=alvo.get("numero_edicao") or "",
            jornal=alvo.get("jornal") or "",
            meta_out=meta_ext,
            orgaos_alvo=orgaos_alvo,
        )
        tempo_ext = round(time.monotonic() - t0_ext, 3)
        pags_ext = int(meta_ext.get("paginas_extraidas", 0))
        base_res["total_paginas_pdf"] = int(meta_ext.get("total_paginas_pdf", 0))
        base_res["paginas_extraidas"] = pags_ext
        base_res["tempo_extracao_s"] = tempo_ext
        base_res["segundos_extracao_por_pagina"] = round(tempo_ext / pags_ext, 4) if pags_ext > 0 else 0.0
        base_res["itens"] = itens
        if itens and not base_res["numero_edicao"]:
            base_res["numero_edicao"] = itens[0].get("editionNumber") or ""
        base_res["sucesso"] = True
        base_res["tipo_falha"] = None
        base_res["erro"] = None
        return base_res
    except Exception as e:
        base_res["tempo_extracao_s"] = round(time.monotonic() - t0_ext, 3)
        base_res["sucesso"] = False
        base_res["tipo_falha"] = "outro"
        base_res["erro"] = f"Falha ao extrair atos do PDF ({data_str} {secao_lower}): {e}"
        base_res["itens"] = []
        return base_res
    finally:
        _apagar_arquivo_silencioso(caminho_temp)
