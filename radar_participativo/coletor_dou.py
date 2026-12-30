"""
coletor_dou.py — Coletor de Atos Oficiais do Diário Oficial da União (DOU).
Modo de Amostra (Fase 1 — Somente Leitura).

Travas e Regras Absolutas:
1. O link vem exclusivamente do urlTitle retornado no índice do DOU:
   https://www.in.gov.br/web/dou/-/{urlTitle}
   Teste HTTP 200 obrigatório na fonte oficial antes de qualquer ato entrar.
   Se não tiver link válido ou falhar na requisição, o ato é descartado e registrado com o motivo.
2. A ementa / primeira linha é a transcrição literal dos primeiros caracteres do texto do ato, sem paráfrase nem resumo.
3. Número do processo e relator são extraídos estritamente por regex do texto do ato; se não encontrados, o campo fica vazio ("").
4. Atos de REIDI e de Enquadramento prioritário:
   - No Radar: agrupamento por dia dos atos declaratórios da Receita com contagem e links. A portaria ministerial segue como item individual.
   - Fora do repositório: gravação de registro completo em dados_reidi/atos_AAAA-MM.jsonl.
   - Setor: gravado exclusivamente quando vier do texto da portaria do ministério (sem dedução).
5. Nenhum dado digitado à mão.
6. SOMENTE LEITURA: Não publica nada, não cria cards nem abas no Radar.
"""

import os
import sys
import re
import json
import time
import datetime
import hashlib
import unicodedata
import urllib.request
import urllib.error
from pathlib import Path
from collections import Counter, defaultdict
from typing import List, Dict, Any, Optional, Tuple

PASTA_ATUAL = Path(__file__).parent.resolve()
PASTA_RAIZ = PASTA_ATUAL.parent.resolve()
PASTA_CACHE_DOU = PASTA_ATUAL / "cache_dou"
PASTA_CACHE_DOU.mkdir(exist_ok=True)
PASTA_CACHE_ATOS = PASTA_CACHE_DOU / "atos_completos"
PASTA_CACHE_ATOS.mkdir(exist_ok=True)
ARQ_PARAMETROS_DOU = PASTA_ATUAL / "parametros_dou.json"
ARQ_PARAMETROS_CONSULTAS_DOU3 = PASTA_ATUAL / "parametros_consultas_dou3.json"

if str(PASTA_ATUAL) not in sys.path:
    sys.path.insert(0, str(PASTA_ATUAL))
try:
    import fonte_inlabs
except Exception:
    fonte_inlabs = None
try:
    import fonte_pdf_dou
except Exception:
    fonte_pdf_dou = None


def _carregar_parametros_dou() -> Dict[str, Any]:
    """Lê a ordem das fontes e os tempos de nova tentativa do arquivo de parâmetros."""
    padrao = {
        "ordem_fontes": ["inlabs", "leiturajornal", "pdf"],
        "clipping_retentativas": 1,
        "clipping_intervalo_segundos": 300,
        "timeout_login_segundos": 60,
        "timeout_download_segundos": 180,
        "pdf_orgaos_alvo": [
            "Ministério de Portos e Aeroportos",
            "Ministério dos Transportes",
        ],
        "pdf_timeout_lista_segundos": 30,
        "pdf_timeout_download_segundos": 120,
    }
    if not ARQ_PARAMETROS_DOU.exists():
        return padrao
    try:
        dados = json.loads(ARQ_PARAMETROS_DOU.read_text(encoding="utf-8"))
        if isinstance(dados, dict):
            ordem = dados.get("ordem_fontes")
            if isinstance(ordem, list) and ordem:
                padrao["ordem_fontes"] = [str(f).strip().lower() for f in ordem if str(f).strip()]
            orgaos_pdf = dados.get("pdf_orgaos_alvo")
            if isinstance(orgaos_pdf, list) and orgaos_pdf:
                padrao["pdf_orgaos_alvo"] = [str(o).strip() for o in orgaos_pdf if str(o).strip()]
            for chave in (
                "clipping_retentativas",
                "clipping_intervalo_segundos",
                "timeout_login_segundos",
                "timeout_download_segundos",
                "pdf_timeout_lista_segundos",
                "pdf_timeout_download_segundos",
            ):
                if chave in dados:
                    padrao[chave] = int(dados[chave])
    except Exception as e:
        print(f"[AVISO] Falha ao ler parametros_dou.json ({e}). Usando parâmetros padrão.")
    return padrao


def _obter_url_oficial_ato(it: Dict[str, Any]) -> str:
    """Retorna o link oficial do ato: pdfPage (INLABS) ou slug antigo (leiturajornal)."""
    url_oficial = (it.get("url_oficial") or "").strip()
    if url_oficial:
        return url_oficial
    url_title = (it.get("urlTitle") or "").strip()
    if url_title and not url_title.startswith("inlabs-"):
        return f"https://www.in.gov.br/web/dou/-/{url_title}"
    return ""


def _eh_item_xml_inlabs(it: Dict[str, Any], fonte_dia: str = "") -> bool:
    """Indica se o ato veio do XML do INLABS (nunca testar pesquisa.in.gov.br por HTTP)."""
    if (fonte_dia or "").lower() == "inlabs":
        return True
    if it.get("origem_xml") is True:
        return True
    if "pesquisa.in.gov.br" in (it.get("url_oficial") or "").lower():
        return True
    return False


def _confirmar_ato_no_xml(it: Dict[str, Any]) -> bool:
    """Substituto da Trava 4 para itens do INLABS: confirma presença do ato no XML do dia."""
    tem_id_ou_link = bool((it.get("url_oficial") or "").strip() or (it.get("idMateria") or "").strip())
    tem_texto = bool((it.get("texto_integral") or "").strip() or (it.get("content") or "").strip())
    return tem_id_ou_link and tem_texto

# Pasta de dados de REIDI fora do repositório (no .gitignore)
PASTA_DADOS_REIDI = PASTA_RAIZ / "dados_reidi"
# Decisão 41 (28/11/2026): o Radar deixou de gravar em dados_reidi/ (base migrou para o projeto P-16).
# A pasta existente permanece intacta apenas como registro histórico.

HEADERS_DOU = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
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

DATAS_AMOSTRA_2026 = [
    "29-10-2026",
    "30-10-2026",
    "03-11-2026",
    "04-11-2026",
    "05-11-2026",
]

PADROES_ORGAOS_FILTRO = [
    "atos do poder executivo",
    "presidência da república",
    "presidencia da republica",
    "ministério da fazenda",
    "ministerio da fazenda",
    "conselho monetário nacional",
    "conselho monetario nacional",
    "ministério de portos e aeroportos",
    "ministerio de portos e aeroportos",
    "ministério dos transportes",
    "ministerio dos transportes",
    "ministério de minas e energia",
    "ministerio de minas e energia",
    "ministério das comunicações",
    "ministerio das comunicacoes",
    "ministério das cidades",
    "ministerio das cidades",
    "ministério do planejamento",
    "ministerio do planejamento",
    "desenvolvimento, indústria, comércio",
    "desenvolvimento, industria, comercio",
    "banco central do brasil",
]

# Expressões regulares dos temas de interesse
REGEX_TEMAS = {
    "PND": re.compile(r"\bPND\b|Programa Nacional de Desestatiza[cç][aã]o", re.I),
    "PPI": re.compile(r"\bPPI\b|Programa de Parcerias? de Investimentos?", re.I),
    "CMN": re.compile(r"Conselho Monet[aá]rio Nacional|\bCMN\b", re.I),
    "FMM": re.compile(r"\bFMM\b|Fundo da Marinha Mercante|CDFMM", re.I),
    "FNAC": re.compile(r"\bFNAC\b|Fundo Nacional de Avia[cç][aã]o Civil", re.I),
    "fundos garantidores": re.compile(r"\b(FGE|FGI|FGO|FGHAB|FGC)\b|Fundos?\s+Garantidor(es)?|Fundo de Garantia [àa] Exporta[cç][aã]o|Fundo Garantidor para Investimentos|Fundo Garantidor de Opera[cç][õo]es|Fundo Garantidor da Habita[cç][aã]o|Fundo Garantidor de Cr[eé]ditos", re.I),
    "debêntures": re.compile(
        r"enquadramento,\s*como\s*priorit[aá]rio|"
        r"enquadramento\s*como\s*priorit[aá]rio|"
        r"Emissor/Controladora|"
        r"Lei\s*n?[ºo°]?\s*12\.431|"
        r"Lei\s*n?[ºo°]?\s*14\.801|"
        r"deb[eê]ntures?|"
        r"projetos?\s+priorit[aá]rios?",
        re.I
    ),
    "REIDI": re.compile(r"\bREIDI\b|Regime Especial de Incentivos? para o Desenvolvimento da Infraestrutura", re.I),
    "EVTEA": re.compile(r"\bEVTEA\b|Estudos?\s+de\s+Viabilidade\s+T[eé]cnica|Estudos?\s+de\s+Via\b", re.I),
}

# Filtro temático para deliberações e acórdãos da ANTAQ carregado de configuração externa
ARQ_FILTRO_ANTAQ = PASTA_ATUAL / "filtro_acordaos_antaq.json"
REGEX_ANTAQ_TEMAS = {}
REGEX_ANTAQ_EXCLUSOES = {}

if ARQ_FILTRO_ANTAQ.exists():
    try:
        cfg_antaq = json.loads(ARQ_FILTRO_ANTAQ.read_text(encoding="utf-8"))
        for k, v in cfg_antaq.get("criterios_inclusao", {}).items():
            REGEX_ANTAQ_TEMAS[k] = re.compile(v["regex"], re.I)
        for k, v in cfg_antaq.get("criterios_exclusao_expressa", {}).items():
            REGEX_ANTAQ_EXCLUSOES[k] = re.compile(v["regex"], re.I)
    except Exception as e:
        print(f"[AVISO] Falha ao carregar filtro_acordaos_antaq.json ({e}). Usando fallback.")

if not REGEX_ANTAQ_TEMAS:
    REGEX_ANTAQ_TEMAS = {
        "arrendamento": re.compile(r"\barrendament|\barrendat[aá]ri", re.I),
        "reequilíbrio": re.compile(r"reequil[ií]bri", re.I),
        "tarifa": re.compile(r"\btarif", re.I),
        "EVTEA": re.compile(r"\bEVTEA\b|Estudos?\s+de\s+Viabilidade|Portaria\s+530", re.I),
    }

TIPOS_VALIDOS_TEMATICOS = [
    "decreto", "decreto numerado", "resolução", "portaria", "acórdão",
    "deliberação", "despacho", "ato declaratório", "instrução normativa",
    "consulta pública", "audiência pública", "aviso de consulta", "edital"
]


def eh_orgao_filtro(hierarchy_str: str, hierarchy_list: List[str]) -> bool:
    h_str = (hierarchy_str or "").lower()
    h_list = [x.lower() for x in (hierarchy_list or [])]
    return any(p in h_str or any(p in x for x in h_list) for p in PADROES_ORGAOS_FILTRO)


def testar_url_http_200(url: str, timeout: int = 15) -> int:
    """Trava obrigatória: testa se o link existe e responde HTTP 200 na fonte oficial com retry."""
    if not url or "pesquisa.in.gov.br" in url.lower():
        return -1
    req = urllib.request.Request(url, headers=HEADERS_DOU, method="GET")
    for tentativa in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.status
        except urllib.error.HTTPError as e:
            return e.code
        except Exception:
            if tentativa == 1:
                return -1
            time.sleep(1)
    return -1


ULTIMAS_FALHAS_LEITURA_DOU: List[Dict[str, str]] = []


def obter_falhas_leitura_dou() -> List[Dict[str, str]]:
    """Retorna cópia das falhas de leitura do DOU registradas na última varredura."""
    return [dict(f) for f in ULTIMAS_FALHAS_LEITURA_DOU]


def _cache_dou_valido(data_str: str, secao: str = "do1") -> bool:
    """Retorna True se o cache do dia/seção existe e tem sucesso=True (inclui dia sem edição ordinária com typeNormDay)."""
    arq_cache = PASTA_CACHE_DOU / f"dou_{data_str}_{secao.lower()}.json"
    if not arq_cache.exists():
        return False
    try:
        dados = json.loads(arq_cache.read_text(encoding="utf-8"))
        if isinstance(dados, dict):
            return dados.get("sucesso") is True and "itens" in dados
        if isinstance(dados, list):
            return True
    except Exception:
        return False
    return False


def listar_datas_pendentes_dou(
    data_ref: Optional[datetime.date] = None,
    max_dias_uteis_anteriores: int = 3,
    secao: str = "do1",
) -> List[str]:
    """
    Lista, em ordem cronológica, os dias úteis anteriores (até max_dias_uteis_anteriores)
    cujo cache não existe ou falhou, mais a data de referência (hoje).
    Dias anteriores já lidos com sucesso não são incluídos.
    """
    if data_ref is None:
        data_ref = datetime.date.today()

    anteriores_pendentes: List[str] = []
    dia_cursor = data_ref - datetime.timedelta(days=1)
    dias_uteis_verificados = 0
    while dias_uteis_verificados < max_dias_uteis_anteriores:
        if dia_cursor.weekday() < 5:  # segunda a sexta
            dias_uteis_verificados += 1
            d_str = dia_cursor.strftime("%d-%m-%Y")
            if not _cache_dou_valido(d_str, secao=secao):
                anteriores_pendentes.append(d_str)
        dia_cursor -= datetime.timedelta(days=1)

    anteriores_pendentes.reverse()
    hoje_str = data_ref.strftime("%d-%m-%Y")
    anteriores_pendentes.append(hoje_str)
    return list(dict.fromkeys(anteriores_pendentes))


def _baixar_indice_leiturajornal(data_str: str, secao_lower: str, max_tentativas: int = 4, timeout: int = 35) -> Dict[str, Any]:
    """Leitura pela página antiga leiturajornal (segunda fonte na ordem configurável)."""
    url = f"https://www.in.gov.br/leiturajornal?data={data_str}&secao={secao_lower}"
    req = urllib.request.Request(url, headers=HEADERS_DOU)

    ultimo_erro = None
    ultimo_type_norm = {}
    ultimo_tipo_falha = "outro"

    for tentativa in range(1, max_tentativas + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                html = resp.read().decode("utf-8", errors="replace")

            m = re.search(r'<script\b[^>]*id=[\"\']params[\"\'][^>]*>(.*?)</script>', html, re.DOTALL)
            if m:
                payload = json.loads(m.group(1))
                itens = payload.get("jsonArray", [])
                ultimo_type_norm = payload.get("typeNormDay", {})

                if len(itens) > 0:
                    return {
                        "sucesso": True,
                        "de_cache": False,
                        "fonte": "leiturajornal",
                        "tentativas": tentativa,
                        "tipo_falha": None,
                        "erro": None,
                        "itens": itens,
                        "typeNormDay": ultimo_type_norm,
                    }
                else:
                    ultimo_erro = f"jsonArray vazio (0 atos). typeNormDay: {ultimo_type_norm}"
                    ultimo_tipo_falha = "edicao_ausente"
            else:
                ultimo_erro = f"Tentativa {tentativa}: script id='params' não encontrado no HTML"
                ultimo_tipo_falha = "outro"
        except urllib.error.HTTPError as e:
            ultimo_erro = f"Tentativa {tentativa} falhou: HTTP {e.code} {e.reason}"
            if e.code in (401, 403):
                ultimo_tipo_falha = "acesso"
            elif e.code == 404:
                ultimo_tipo_falha = "edicao_ausente"
            else:
                ultimo_tipo_falha = "outro"
        except Exception as e:
            ultimo_erro = f"Tentativa {tentativa} falhou: {e}"
            ultimo_tipo_falha = "outro"

        if tentativa < max_tentativas:
            time.sleep(2 * tentativa)

    return {
        "sucesso": True if ultimo_type_norm else False,
        "de_cache": False,
        "fonte": "leiturajornal" if ultimo_type_norm else None,
        "tentativas": max_tentativas,
        "tipo_falha": None if ultimo_type_norm else ultimo_tipo_falha,
        "erro": ultimo_erro if not ultimo_type_norm else f"Sem atos na edição ordinária ({secao_lower.upper()}). Extras indicadas: {ultimo_type_norm}",
        "itens": [],
        "typeNormDay": ultimo_type_norm,
    }


def _classificar_tipo_falha_texto(msg: Any) -> str:
    txt = str(msg or "").lower()
    if any(k in txt for k in ("404", "arquivo_inexistente", "dia_sem_pasta", "ainda não publicada", "jsonarray vazio")):
        return "edicao_ausente"
    if any(k in txt for k in ("401", "403", "sessao_encerrada", "login recusado", "falha de rede no login", "#01")):
        return "acesso"
    return "outro"


def _resumir_erro_curto(msg: Any, limite: int = 140) -> str:
    txt = " ".join(str(msg or "").split())
    if len(txt) <= limite:
        return txt or "falha"
    return txt[: limite - 1].rstrip() + "…"


def _cache_edicao_extra_vigente(dados: Dict[str, Any], data_str: str, arq_cache: Path) -> bool:
    """
    A edição extra cresce ao longo do dia (A, B, C...): o cache só é definitivo se lido depois do dia da edição.
    Leitura feita há menos de 30 minutos vale, para não repetir o download na mesma rodada.
    """
    try:
        lido = dados.get("lido_em")
        quando = datetime.datetime.fromisoformat(lido) if lido else datetime.datetime.fromtimestamp(arq_cache.stat().st_mtime)
        dia = datetime.datetime.strptime(data_str, "%d-%m-%Y").date()
    except Exception:
        return False
    if quando.date() > dia or (datetime.datetime.now() - quando) < datetime.timedelta(minutes=30):
        return True
    try:
        falha = datetime.datetime.fromisoformat(dados["ultima_falha_em"])
        return (datetime.datetime.now() - falha) < datetime.timedelta(minutes=30)
    except Exception:
        return False


def baixar_ou_carregar_indice_dou(
    data_str: str,
    secao: str,
    max_tentativas: int = 4,
    timeout: int = 35,
    forcar_atualizacao: bool = False,
    ordem_fontes_override: Optional[List[str]] = None,
    permitir_pdf: bool = False,
    tempo_restante_s: Optional[float] = None,
) -> Dict[str, Any]:
    secao_lower = secao.lower()
    arq_cache = PASTA_CACHE_DOU / f"dou_{data_str}_{secao_lower}.json"

    if not forcar_atualizacao and arq_cache.exists():
        try:
            dados = json.loads(arq_cache.read_text(encoding="utf-8"))
            if isinstance(dados, dict) and "itens" in dados:
                eh_extra = secao_lower.endswith("e")
                vigente = not eh_extra or _cache_edicao_extra_vigente(dados, data_str, arq_cache)
                if eh_extra and vigente and dados.get("sucesso") is False and dados.get("tipo_falha") == "edicao_ausente":
                    # Dia já encerrado e confirmado sem edição extra: não consulta de novo
                    dados["de_cache"] = True
                    dados["_medicao_fontes"] = {"de_cache": True}
                    return dados
                if dados.get("sucesso") is True and vigente:
                    dados["de_cache"] = True
                    dados.setdefault("fonte", "leiturajornal")
                    dados["_medicao_fontes"] = {"de_cache": True}
                    return dados
            elif isinstance(dados, list):
                return {
                    "sucesso": True,
                    "de_cache": True,
                    "fonte": "leiturajornal",
                    "tentativas": 0,
                    "erro": None,
                    "itens": dados,
                    "typeNormDay": {},
                    "_medicao_fontes": {"de_cache": True},
                }
        except Exception:
            pass

    params = _carregar_parametros_dou()
    ordem = ordem_fontes_override or params.get("ordem_fontes", ["inlabs", "leiturajornal", "pdf"])
    erros_fontes: List[str] = []
    tipos_falha: List[str] = []
    credencial_ausente = False
    pdfs_sem_xml: List[str] = []
    t0_fontes = time.monotonic()
    medicao_fontes: Dict[str, Any] = {
        "de_cache": False,
        "inlabs_s": None,
        "inlabs_resultado": None,
        "leiturajornal_s": None,
        "leiturajornal_resultado": None,
        "pdf_s": None,
        "pdf_resultado": None,
    }

    for fonte_nome in ordem:
        f_norm = (fonte_nome or "").strip().lower()
        if f_norm == "inlabs":
            t0_inl = time.monotonic()
            if fonte_inlabs is None:
                medicao_fontes["inlabs_s"] = round(time.monotonic() - t0_inl, 3)
                medicao_fontes["inlabs_resultado"] = "erro: modulo fonte_inlabs indisponivel"
                erros_fontes.append("inlabs: módulo fonte_inlabs indisponível")
                tipos_falha.append("outro")
                continue
            res_inlabs = fonte_inlabs.coletar_secao_inlabs(
                data_str=data_str,
                secao=secao_lower,
                timeout_login=int(params.get("timeout_login_segundos", 60)),
                timeout_download=int(params.get("timeout_download_segundos", 180)),
            )
            medicao_fontes["inlabs_s"] = round(time.monotonic() - t0_inl, 3)
            if res_inlabs.get("sucesso"):
                medicao_fontes["inlabs_resultado"] = "sucesso"
                resultado = {
                    "sucesso": True,
                    "de_cache": False,
                    "fonte": "inlabs",
                    "tentativas": 1,
                    "falha_acesso": False,
                    "tipo_falha": None,
                    "erro": None,
                    "itens": res_inlabs.get("itens", []),
                    "typeNormDay": {},
                    "arquivos_xml": res_inlabs.get("arquivos_xml", 0),
                    "pdfs_sem_xml": res_inlabs.get("pdfs_sem_xml") or [],
                    "lido_em": datetime.datetime.now().isoformat(timespec="seconds"),
                    "continuacoes_juntadas": res_inlabs.get("continuacoes_juntadas", 0),
                }
                arq_cache.write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")
                resultado["_medicao_fontes"] = medicao_fontes
                return resultado
            pdfs_sem_xml = res_inlabs.get("pdfs_sem_xml") or []
            if res_inlabs.get("credencial_ausente"):
                credencial_ausente = True
            tf_inl = res_inlabs.get("tipo_falha") or _classificar_tipo_falha_texto(res_inlabs.get("erro"))
            tipos_falha.append(tf_inl)
            medicao_fontes["inlabs_resultado"] = _resumir_erro_curto(
                res_inlabs.get("erro") or ("credencial_ausente" if res_inlabs.get("credencial_ausente") else "falha desconhecida")
            )
            erros_fontes.append(f"inlabs: {res_inlabs.get('erro', 'falha desconhecida')}")

        elif f_norm == "leiturajornal":
            t0_lj = time.monotonic()
            res_lj = _baixar_indice_leiturajornal(data_str, secao_lower, max_tentativas=max_tentativas, timeout=timeout)
            medicao_fontes["leiturajornal_s"] = round(time.monotonic() - t0_lj, 3)
            if res_lj.get("sucesso"):
                medicao_fontes["leiturajornal_resultado"] = "sucesso"
                res_lj.setdefault("falha_acesso", False)
                res_lj.setdefault("tipo_falha", None)
                arq_cache.write_text(json.dumps(res_lj, ensure_ascii=False, indent=2), encoding="utf-8")
                res_lj["_medicao_fontes"] = medicao_fontes
                return res_lj
            tf_lj = res_lj.get("tipo_falha") or _classificar_tipo_falha_texto(res_lj.get("erro"))
            tipos_falha.append(tf_lj)
            medicao_fontes["leiturajornal_resultado"] = _resumir_erro_curto(res_lj.get("erro") or "falha desconhecida")
            erros_fontes.append(f"leiturajornal: {res_lj.get('erro', 'falha desconhecida')}")

        elif f_norm == "pdf":
            if not permitir_pdf:
                continue
            t0_pdf = time.monotonic()
            if fonte_pdf_dou is None:
                medicao_fontes["pdf_s"] = round(time.monotonic() - t0_pdf, 3)
                medicao_fontes["pdf_resultado"] = "erro: modulo fonte_pdf_dou indisponivel"
                erros_fontes.append("pdf: módulo fonte_pdf_dou indisponível")
                tipos_falha.append("outro")
                continue
            orgaos_alvo_pdf = list(
                params.get(
                    "pdf_orgaos_alvo",
                    ["Ministério de Portos e Aeroportos", "Ministério dos Transportes"],
                )
            )
            timeout_lista_pdf = int(params.get("pdf_timeout_lista_segundos", 30))
            timeout_dl_pdf = int(params.get("pdf_timeout_download_segundos", 120))
            restante_pdf = (
                max(0.0, float(tempo_restante_s) - (time.monotonic() - t0_fontes))
                if tempo_restante_s is not None
                else None
            )
            res_pdf = fonte_pdf_dou.coletar_secao_pdf(
                data_str=data_str,
                secao=secao_lower,
                timeout_lista=timeout_lista_pdf,
                timeout_download=timeout_dl_pdf,
                orgaos_alvo=orgaos_alvo_pdf,
                tempo_restante_s=restante_pdf,
            )
            medicao_fontes["pdf_s"] = round(time.monotonic() - t0_pdf, 3)
            if res_pdf.get("sucesso"):
                medicao_fontes["pdf_resultado"] = "sucesso"
                resultado = {
                    "sucesso": True,
                    "de_cache": False,
                    "fonte": "pdf",
                    "parcial": True,
                    "orgaos_alvo": orgaos_alvo_pdf,
                    "tentativas": 1,
                    "falha_acesso": False,
                    "tipo_falha": None,
                    "erro": None,
                    "itens": res_pdf.get("itens", []),
                    "typeNormDay": {},
                    "total_paginas_pdf": res_pdf.get("total_paginas_pdf", 0),
                    "paginas_extraidas": res_pdf.get("paginas_extraidas", 0),
                }
                # Plano B (A-113): nunca grava no cache principal lido pelo radar
                arq_cache_pdf = PASTA_CACHE_DOU / f"dou_{data_str}_{secao_lower}_pdf.json"
                arq_cache_pdf.write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")
                resultado["_medicao_fontes"] = medicao_fontes
                return resultado
            tf_pdf = res_pdf.get("tipo_falha") or _classificar_tipo_falha_texto(res_pdf.get("erro"))
            tipos_falha.append(tf_pdf)
            medicao_fontes["pdf_resultado"] = _resumir_erro_curto(res_pdf.get("erro") or "falha desconhecida")
            if res_pdf.get("amostra_resposta"):
                medicao_fontes["pdf_amostra_resposta"] = res_pdf.get("amostra_resposta")
            erros_fontes.append(f"pdf: {res_pdf.get('erro', 'falha desconhecida')}")

    falha_acesso = (
        bool(tipos_falha)
        and all(tf in ("acesso", "outro") for tf in tipos_falha)
        and ("edicao_ausente" not in tipos_falha)
    )
    if "edicao_ausente" in tipos_falha:
        tipo_falha_resumo = "edicao_ausente"
    elif "acesso" in tipos_falha:
        tipo_falha_resumo = "acesso"
    else:
        tipo_falha_resumo = "outro"

    resultado = {
        "sucesso": False,
        "de_cache": False,
        "fonte": None,
        "credencial_ausente": credencial_ausente,
        "falha_acesso": falha_acesso,
        "tipo_falha": tipo_falha_resumo,
        "tentativas": max_tentativas,
        "erro": " | ".join(erros_fontes) if erros_fontes else "Nenhuma fonte do DOU disponível",
        "pdfs_sem_xml": pdfs_sem_xml,
        "lido_em": datetime.datetime.now().isoformat(timespec="seconds"),
        "itens": [],
        "typeNormDay": {},
    }
    if secao_lower.endswith("e") and arq_cache.exists():
        # A-120: nova leitura da edição extra falhou; mantém a última leitura boa, marcada como desatualizada
        try:
            anterior = json.loads(arq_cache.read_text(encoding="utf-8"))
        except Exception:
            anterior = {}
        if isinstance(anterior, dict) and anterior.get("sucesso") is True and anterior.get("itens"):
            anterior["leitura_desatualizada"] = True
            anterior["ultima_falha_em"] = datetime.datetime.now().isoformat(timespec="seconds")
            anterior["erro_ultima_leitura"] = resultado["erro"]
            arq_cache.write_text(json.dumps(anterior, ensure_ascii=False, indent=2), encoding="utf-8")
            anterior["falha_acesso"] = falha_acesso
            anterior["_medicao_fontes"] = medicao_fontes
            return anterior
    arq_cache.write_text(json.dumps(resultado, ensure_ascii=False, indent=2), encoding="utf-8")
    resultado["_medicao_fontes"] = medicao_fontes
    return resultado


def obter_texto_completo_ato(url: str, content_indice: str, item: Optional[Dict[str, Any]] = None) -> str:
    """Obtém o texto integral do ato: direto do XML (INLABS) ou do cache/página oficial (índice antigo)."""
    if isinstance(item, dict):
        txt_xml = (item.get("texto_integral") or "").strip()
        if txt_xml:
            return txt_xml
    if not url or "pesquisa.in.gov.br" in url.lower():
        return content_indice

    slug = url.rstrip("/").split("/")[-1]
    arq_cache_ato = PASTA_CACHE_ATOS / f"{slug}.txt"
    if arq_cache_ato.exists():
        try:
            return arq_cache_ato.read_text(encoding="utf-8")
        except Exception:
            pass

    req = urllib.request.Request(url, headers=HEADERS_DOU)
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            html = r.read().decode("utf-8", errors="replace")
        m = re.search(r'class="texto-dou">(.*?)</div>', html, re.DOTALL)
        if m:
            texto = re.sub(r'<[^>]+>', ' ', m.group(1))
            texto_limpo = " ".join(texto.split())
            arq_cache_ato.write_text(texto_limpo, encoding="utf-8")
            return texto_limpo
    except Exception:
        pass
    return content_indice


def extrair_processo_relator(content: str):
    """Regra estrita: se não encontrar processo ou relator, o campo fica vazio."""
    m_proc = re.search(r"Processo:\s*([0-9\.\/-]+)", content, re.IGNORECASE)
    if not m_proc:
        m_proc = re.search(r"Processo\s*n[ºo°]?\s*([0-9\.\/-]+)", content, re.IGNORECASE)
    processo = m_proc.group(1).strip() if m_proc else ""

    m_rel = re.search(r"Relator:\s*([^0-9\n\r;]+?)(?=\s*\d+\.|\s*Assunto|\s*Acórdão|\s*$|[;\.])/i", content)
    if not m_rel:
        m_rel = re.search(r"Relator:\s*([^\d\n\r;]+)", content, re.IGNORECASE)
    relator = m_rel.group(1).strip() if m_rel else ""
    if len(relator) > 50:
        relator = relator[:50].strip()

    return processo, relator


def extrair_primeira_linha(content: str) -> str:
    """Regra estrita: transcrição literal dos primeiros caracteres do texto do ato."""
    c = content.strip()
    linhas = [l.strip() for l in c.split("\n") if l.strip()]
    if linhas:
        return linhas[0][:150]
    return c[:150]


def extrair_objeto_ementa_literal(texto_completo: str) -> str:
    """
    Extrai estritamente a ementa ou frase de objeto literal do texto oficial do DOU:
    - Acórdão: frase entre 'tratam de...' e 'ACORDAM'
    - Despacho: trecho de 'Assunto:' até a decisão/autorização
    - Decreto/Portaria/Resolução: ementa oficial entre a data e a autoridade emissora
    """
    txt = texto_completo.strip()
    # 1. Se for acórdão com 'tratam de...'
    m_obj = re.search(r"tratam\s+d[eaoas]+\s+(.*?)(?=,\s*ACORDAM|\.\s*ACORDAM|\s*ACORDAM|$)", txt, re.I)
    if m_obj:
        obj = m_obj.group(1).strip()
        return re.sub(r"[\.,]?\s*ACORDAM.*$", "", obj, flags=re.I).strip()

    # 2. Se for despacho/processo com 'Assunto:'
    m_assunto = re.search(r"Assunto:\s*(.*?)(?=\.\s*Autorizo|\.\s*Decis[aã]o|\.\s*Determino|\.\s*Homologo|$)", txt, re.I | re.S)
    if m_assunto:
        assunto = re.sub(r"\s+", " ", m_assunto.group(1)).strip()
        if len(assunto) > 10:
            return assunto

    # 3. Se for ato normativo com dispositivo articulado (Portaria / Resolução), prioriza o Art. 1º literal após 'resolve:'
    m_resolve = re.search(r"(?:resolve|RESOLVE):\s*(Art\.\s*1[ºo°]\s*.*?)(?=(?:\.?\s*Art\.\s*2[ºo°]|\.?\s*Par[aá]grafo\s+[uú]nico|\.?\s*Art\.\s*3[ºo°]|$))", txt, re.I | re.S)
    if m_resolve:
        art = re.sub(r"\s+", " ", m_resolve.group(1)).strip()
        if not art.endswith("."):
            art += "."
        if len(art) > 15:
            return art

    # 4. Se for Decreto / Portaria / Resolução sem 'resolve:' articulado: captura a ementa literal entre a data do ato e a autoridade
    m_ementa = re.search(r"(?:DE\s+\d+\s+DE\s+[A-Za-zçÇ]+\s+DE\s+\d{4}|DE\s+\d{1,2}/\d{1,2}/\d{4})\s*[\r\n\s]+(.*?)(?=\.\s*O\s+PRESIDENTE|\.\s*O\s+MINISTRO|\.\s*O\s+Banco\s+Central|\.\s*A\s+DIRETORIA|\.\s*O\s+DIRETOR|\.\s*Art\.\s*1[ºo°]|$)", txt, re.I | re.S)
    if m_ementa:
        em = re.sub(r"\s+", " ", m_ementa.group(1)).strip()
        if len(em) > 10:
            return em

    # Fallback: primeira linha limpa
    linhas = [l.strip() for l in txt.split("\n") if l.strip()]
    if len(linhas) > 1:
        return re.sub(r"\s+", " ", " ".join(linhas[1:3]))[:350].strip()
    return re.sub(r"\s+", " ", txt[:350]).strip()


def extrair_dados_reidi_enquadramento(it: Dict[str, Any], texto_completo: str, data_pub: str, secao: str, url: str) -> Dict[str, Any]:
    """
    Extrai estritamente por regra os campos de REIDI / Enquadramento:
    - data, seção, tipo (enquadramento / prioritário / habilitação / coabilitação / cancelamento)
    - órgão emissor, número do ato, pessoa jurídica, CNPJ, número do processo
    - portaria de enquadramento citada, ministério, setor (apenas se vier do ministério)
    - urlTitle com HTTP 200 testado
    """
    titulo = it.get("title", "").strip()
    trecho_inicial = (titulo + " " + texto_completo[:350]).lower()

    # Subtipo baseado no início/ementa do ato (para não confundir com cláusulas rescisórias finais)
    if "cancela a habilitação" in trecho_inicial or "cancelar a habilitação" in trecho_inicial or "cancela o registro" in trecho_inicial:
        subtipo = "cancelamento"
    elif "coabilitação" in trecho_inicial or "co-habilitação" in trecho_inicial or "coabilita" in trecho_inicial:
        subtipo = "coabilitação"
    elif "concede habilitação" in trecho_inicial or "habilitada ao" in trecho_inicial or "habilitação ao" in trecho_inicial:
        subtipo = "habilitação"
    elif "como prioritário" in trecho_inicial or "projeto prioritário" in trecho_inicial:
        subtipo = "prioritário"
    elif "enquadramento" in trecho_inicial:
        subtipo = "enquadramento"
    else:
        subtipo = "enquadramento"

    # CNPJ
    m_cnpj = re.search(r"\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b", texto_completo)
    cnpj = m_cnpj.group(0) if m_cnpj else ""

    # Processo
    m_proc = re.search(r"Processo\s*(?:n[ºo°]?)?\s*([0-9\.\/-]+)", texto_completo, re.I)
    proc = m_proc.group(1).strip() if m_proc else ""

    # Pessoa Juridica
    pj = ""
    m_pj1 = re.search(r"pessoa jurídica\s+([A-Z0-9\.\s\-\/]+?)(?:,\s*CNPJ|,\s*inscrita|\s*\(|no CNPJ|\.\s*Art)", texto_completo, re.I)
    if m_pj1 and len(m_pj1.group(1).strip()) > 3:
        pj = m_pj1.group(1).strip()
    if not pj:
        m_pj2 = re.search(r"proposto pela\s+([A-Z0-9\.\s\-\/]+?)(?:\s*\(Emissor|\s*,\s*CNPJ|\.\s*O MINISTRO)", texto_completo, re.I)
        if m_pj2 and len(m_pj2.group(1).strip()) > 3:
            pj = m_pj2.group(1).strip()
    if not pj:
        m_pj3 = re.search(r"apresentado pela\s+([A-Z0-9\.\s\-\/]+?)(?:\.|\s*,\s*CNPJ|\.\s*O MINISTRO)", texto_completo, re.I)
        if m_pj3 and len(m_pj3.group(1).strip()) > 3:
            pj = m_pj3.group(1).strip()
    if not pj:
        m_pj4 = re.search(r"da empresa\s+([A-Z0-9\.\s\-\/]+?)(?:,\s*CNPJ|,\s*inscrita|\s*\()", texto_completo, re.I)
        if m_pj4 and len(m_pj4.group(1).strip()) > 3:
            pj = m_pj4.group(1).strip()

    # Portaria de enquadramento citada (para atos da Receita)
    port_enquad = ""
    m_pe = re.search(r"Portaria\s+([A-Za-z0-9\.\s\-\/º°]+?)(?:,\s*de\s+\d+|\s+de\s+\d+)", texto_completo, re.I)
    if m_pe:
        cand = m_pe.group(1).strip()
        if cand.lower() not in titulo.lower() and "rfb" not in cand.lower():
            port_enquad = f"Portaria {cand}"

    # Ministério
    minis = ""
    m_min = re.search(r"(Ministério\s+d[eao][s]?\s+[A-Za-z\s,]+?)(?:,|\.|\s+no uso|\s+aprova|\s*\(publicado)", texto_completo, re.I)
    if m_min:
        minis = m_min.group(1).strip()

    # Setor: REGRA ESTRITA — só grava quando vier do texto da portaria do ministério
    setor = ""
    eh_portaria_ministerio = "ministério" in (it.get("hierarchyStr") or "").lower() and "portaria" in (it.get("artType") or "").lower()
    if eh_portaria_ministerio:
        m_set = re.search(r"setor\s+de\s+([A-Za-z0-9\s,e]+?)(?:,|\.|\s+apresentado|\s+proposto|\s*\(Decreto)", texto_completo, re.I)
        if m_set:
            setor = m_set.group(1).strip()
        else:
            m_set2 = re.search(r"Setor\s+Prioritário\s+([A-Za-z0-9\s,e]+?)(?:,|\.|\s*\(Decreto)", texto_completo, re.I)
            if m_set2:
                setor = m_set2.group(1).strip()

    return {
        "data": data_pub,
        "secao": secao,
        "tipo": subtipo,
        "orgao_emissor": it.get("hierarchyStr", "").strip(),
        "numero_ato": titulo,
        "pessoa_juridica": pj,
        "cnpj": cnpj,
        "numero_processo": proc,
        "portaria_enquadramento": port_enquad,
        "ministerio": minis,
        "setor": setor,
        "urlTitle": it.get("urlTitle", "").strip(),
        "url": url,
    }


def gravar_registro_reidi_local(reg: Dict[str, Any]):
    """Grava o registro completo em dados_reidi/atos_AAAA-MM.jsonl (fora do repo)."""
    data_str = reg.get("data", "")
    # Extrai AAAA-MM
    m_ano_mes = re.search(r"(\d{2})-(\d{2})-(\d{4})", data_str)
    if m_ano_mes:
        chave_mes = f"{m_ano_mes.group(3)}-{m_ano_mes.group(2)}"
    else:
        chave_mes = "2026-11"

    arq_jsonl = PASTA_DADOS_REIDI / f"atos_{chave_mes}.jsonl"
    with open(arq_jsonl, "a", encoding="utf-8") as f:
        f.write(json.dumps(reg, ensure_ascii=False) + "\n")


def _listar_datas_janela_dou(dias_corridos: int = 30, data_ref: Optional[datetime.date] = None) -> List[str]:
    """Retorna os dias úteis (seg-sex) dentro da janela dos últimos `dias_corridos` dias até `data_ref` (mais recente primeiro)."""
    ref = data_ref or datetime.date.today()
    datas = []
    for delta in range(dias_corridos + 1):
        d = ref - datetime.timedelta(days=delta)
        if d.weekday() < 5:
            datas.append(d.strftime("%d-%m-%Y"))
    return datas


# Decisão de Marcos (29/12/2026): SUSEP e CNSP no filtro do Diário. Só atos normativos; portarias de rotina
# (autorizações, credenciamentos) e regras internas de gestão da autarquia ficam fora.
_RE_SEGUROS_ORGAO = re.compile(r"superintend[eê]ncia de seguros privados|conselho nacional de seguros privados", re.I)
_RE_SEGUROS_TIPO = re.compile(r"^\s*(resolu[cç][aã]o|circular|instru[cç][aã]o normativa)", re.I)
_RE_SEGUROS_INTERNO = re.compile(
    r"servidores da superintend[eê]ncia|presta[cç][aã]o de contas da superintend[eê]ncia|programa de gest[aã]o e desempenho", re.I
)
# Mudar este valor refaz a seleção dos dias já guardados em filtrado_abas_*.json
VERSAO_FILTRO_ABAS = "2026-12-29_susep_cnsp_ementa"


def _eh_normativo_seguros(hierarquia: str, tipo: str, titulo: str, texto: str) -> bool:
    """Resolução, circular ou instrução normativa da SUSEP ou do CNSP que não trate de gestão interna."""
    return bool(
        _RE_SEGUROS_ORGAO.search(hierarquia or "")
        and (_RE_SEGUROS_TIPO.search(tipo or "") or _RE_SEGUROS_TIPO.search(titulo or ""))
        and not _RE_SEGUROS_INTERNO.search((texto or "")[:600])
    )


def _ementa_seguros(titulo: str, texto: str) -> str:
    """Ementa literal: o trecho entre o título e a autoridade que edita o ato. Vazio se não houver."""
    t = " ".join((texto or "").split())
    tit = " ".join((titulo or "").split())
    if t.lower().startswith(tit.lower()):
        t = t[len(tit):].strip()
    m = re.search(r"\b[OA] (?:SUPERINTENDENTE|SUPERINTEND[ÊE]NCIA|CONSELHO|PRESIDENTE)\b", t)
    ementa = t[: m.start()].strip() if m else ""
    return ementa if 15 <= len(ementa) <= 900 else ""


def executar_coleta_e_filtragem(datas: List[str] = None, secoes: List[str] = None) -> Dict[str, Any]:
    if datas is None:
        datas = _listar_datas_janela_dou(dias_corridos=30)
    if secoes is None:
        secoes = ["do1", "do3"]

    contagem_orgaos_filtro = Counter()
    contagem_tipos_filtro = Counter()
    atos_aprovados = []
    atos_descartados = []
    registros_reidi_enquadramento = []
    acordaos_antaq_avaliados = []

    total_atos_varridos = 0
    falhas_http_consecutivas = 0
    portal_http_indisponivel = False

    for d in datas:
        for s in secoes:
            res = baixar_ou_carregar_indice_dou(d, s)
            if not res.get("sucesso", False):
                continue
            fonte_dia = res.get("fonte", "")
            itens = res.get("itens", [])
            total_atos_varridos += len(itens)

            for it in itens:
                h = it.get("hierarchyStr", "")
                hl = it.get("hierarchyList", [])
                tipo = (it.get("artType") or "").strip()
                titulo = (it.get("title") or "").strip()
                content = (it.get("content") or "").strip()
                texto_busca = f"{titulo} {content}"

                eh_do_filtro = eh_orgao_filtro(h, hl)

                if eh_do_filtro:
                    orgao_1 = hl[0] if hl else (h.split("/")[0] if h else "Indefinido")
                    contagem_orgaos_filtro[orgao_1] += 1
                    contagem_tipos_filtro[tipo or "Não Informado"] += 1

                # Avaliação de acórdãos da ANTAQ com filtro estrito no objeto e Unidade Técnica
                if ("transportes aquavi" in h.lower() or "antaq" in h.lower()) and ("acórdão" in tipo.lower() or "acórdão" in titulo.lower() or "acordao" in titulo.lower()):
                    url_c = _obter_url_oficial_ato(it)
                    if _eh_item_xml_inlabs(it, fonte_dia):
                        status_h = 200 if _confirmar_ato_no_xml(it) else 0
                    elif portal_http_indisponivel:
                        status_h = 0
                    else:
                        status_h = testar_url_http_200(url_c, timeout=8)
                        if status_h != 200:
                            falhas_http_consecutivas += 1
                            if falhas_http_consecutivas >= 2:
                                portal_http_indisponivel = True
                        else:
                            falhas_http_consecutivas = 0
                    proc_a, rel_a = extrair_processo_relator(content)
                    l0_a = extrair_primeira_linha(content)

                    # Obtém texto completo para avaliação sem truncamento (direto do XML no INLABS, ou índice oficial)
                    txt_completo_a = obter_texto_completo_ato(url_c, content, item=it) if status_h == 200 else content
                    if not proc_a or not rel_a:
                        p2, r2 = extrair_processo_relator(txt_completo_a)
                        proc_a = proc_a or p2
                        rel_a = rel_a or r2

                    # Extrai Unidade Técnica oficial
                    m_ut = re.search(r"Unidade(?:s)?\s+T[eé]cnica(?:s)?:\s*([^\d\n\r;]+?)(?=\s*\d+\.|\s*Acórdão|\s*$|[;\.])", txt_completo_a, re.I)
                    ut_a = m_ut.group(1).strip() if m_ut else "ANTAQ"

                    # Extrai frase do objeto ("tratam de..." até "ACORDAM")
                    m_obj = re.search(r"tratam\s+d[eaoas]+\s+(.*?)(?=,\s*ACORDAM|\.\s*ACORDAM|\s*ACORDAM|$)", txt_completo_a, re.I)
                    obj_a = m_obj.group(1).strip() if m_obj else l0_a
                    obj_a = re.sub(r"[\.,]?\s*ACORDAM.*$", "", obj_a, flags=re.I).strip()

                    # Avaliação ESTRITA do filtro apenas sobre a frase do objeto
                    temas_antaq = []
                    for t_nome, rgx_a in REGEX_ANTAQ_TEMAS.items():
                        if rgx_a.search(obj_a):
                            temas_antaq.append(t_nome)

                    exclusoes_antaq = []
                    for e_nome, rgx_e in REGEX_ANTAQ_EXCLUSOES.items():
                        if rgx_e.search(obj_a):
                            exclusoes_antaq.append(e_nome)

                    passou_filtro = len(temas_antaq) > 0 and len(exclusoes_antaq) == 0

                    acordaos_antaq_avaliados.append({
                        "data": d,
                        "secao": s.upper(),
                        "numero": titulo,
                        "processo": proc_a,
                        "relator": rel_a,
                        "unidade_tecnica": ut_a,
                        "objeto": obj_a,
                        "temas": temas_antaq,
                        "exclusoes": exclusoes_antaq,
                        "passou_tematico": passou_filtro,
                        "primeira_linha_literal": l0_a,
                        "url": url_c,
                        "http_status": status_h,
                    })

                # Varredura dos temas específicos do Radar
                temas_casados = []
                for tema, rgx in REGEX_TEMAS.items():
                    if rgx.search(texto_busca) or (tema == "CMN" and rgx.search(h)):
                        temas_casados.append(tema)
                eh_seguros = _eh_normativo_seguros(h, tipo, titulo, content)
                if eh_seguros:
                    temas_casados.append("SUSEP/CNSP")

                if not temas_casados:
                    continue

                # Trava 1: Órgão fora do filtro
                if not eh_do_filtro:
                    atos_descartados.append({
                        "data": d,
                        "secao": s.upper(),
                        "titulo": titulo,
                        "tipo": tipo,
                        "orgao": h,
                        "temas": temas_casados,
                        "motivo": "Órgão fora do escopo setorial do filtro",
                    })
                    continue

                # Trava 2: Tipo de ato rotineiro / operacional
                tipo_lower = tipo.lower()
                tipo_valido = eh_seguros or any(tv in tipo_lower for tv in TIPOS_VALIDOS_TEMATICOS)
                if not tipo_valido or "comunicado" in tipo_lower:
                    atos_descartados.append({
                        "data": d,
                        "secao": s.upper(),
                        "titulo": titulo,
                        "tipo": tipo,
                        "orgao": h,
                        "temas": temas_casados,
                        "motivo": f"Tipo de ato operacional/rotineiro ({tipo}) não deliberativo/normativo",
                    })
                    continue

                # Trava 3: link oficial / urlTitle obrigatório
                url_title = (it.get("urlTitle") or "").strip()
                url_completa = _obter_url_oficial_ato(it)
                if not url_completa:
                    atos_descartados.append({
                        "data": d,
                        "secao": s.upper(),
                        "titulo": titulo,
                        "tipo": tipo,
                        "orgao": h,
                        "temas": temas_casados,
                        "motivo": "urlTitle/pdfPage ausente no índice do DOU",
                    })
                    continue

                # Trava 4: No INLABS, confirma presença do ato no XML do dia (sem testar pesquisa.in.gov.br por HTTP).
                # Na fonte antiga, testa HTTP 200 com degradação segura.
                if _eh_item_xml_inlabs(it, fonte_dia):
                    if not _confirmar_ato_no_xml(it):
                        atos_descartados.append({
                            "data": d,
                            "secao": s.upper(),
                            "titulo": titulo,
                            "tipo": tipo,
                            "orgao": h,
                            "temas": temas_casados,
                            "motivo": "Ato não confirmado no XML do dia (INLABS)",
                        })
                        continue
                    status_http = 200
                else:
                    if portal_http_indisponivel:
                        status_http = 0
                    else:
                        status_http = testar_url_http_200(url_completa, timeout=8)
                        if status_http != 200:
                            falhas_http_consecutivas += 1
                            if falhas_http_consecutivas >= 2:
                                portal_http_indisponivel = True
                        else:
                            falhas_http_consecutivas = 0

                    if status_http != 200 and not portal_http_indisponivel:
                        atos_descartados.append({
                            "data": d,
                            "secao": s.upper(),
                            "titulo": titulo,
                            "tipo": tipo,
                            "orgao": h,
                            "temas": temas_casados,
                            "motivo": f"Falha no teste HTTP do link na fonte (status {status_http})",
                        })
                        continue

                proc, rel = extrair_processo_relator(content)
                l0 = extrair_primeira_linha(content)
                txt_completo = obter_texto_completo_ato(url_completa, content, item=it) if status_http == 200 else content
                if not proc or not rel:
                    p2, r2 = extrair_processo_relator(txt_completo)
                    proc = proc or p2
                    rel = rel or r2
                objeto_literal = extrair_objeto_ementa_literal(txt_completo)

                # Avaliação estrita dos temas do Radar sobre a frase de objeto/ementa e título (nunca sobre corpo inteiro)
                texto_objeto_busca = f"{titulo} {objeto_literal}"
                temas_objeto = []
                for tema, rgx in REGEX_TEMAS.items():
                    if rgx.search(texto_objeto_busca) or (tema == "CMN" and rgx.search(h)):
                        temas_objeto.append(tema)
                if eh_seguros:
                    temas_objeto = ["SUSEP/CNSP"]
                    objeto_literal = _ementa_seguros(titulo, txt_completo) or objeto_literal

                if not temas_objeto:
                    atos_descartados.append({
                        "data": d,
                        "secao": s.upper(),
                        "titulo": titulo,
                        "tipo": tipo,
                        "orgao": h,
                        "temas": temas_casados,
                        "motivo": "Objeto/ementa literal do ato não possui aderência temática direta aos temas monitorados",
                    })
                    continue

                # Decisão 41 (28/11/2026): o Radar não grava mais em dados_reidi/ (base migrou para o projeto P-16).
                # O registro de enquadramento REIDI não é mais persistido localmente pelo coletor do Radar.

                atos_aprovados.append({
                    "data": d,
                    "secao": s.upper(),
                    "temas": temas_objeto,
                    "tipo": tipo,
                    "orgao": h,
                    "titulo": titulo,
                    "primeira_linha_literal": l0,
                    "objeto_literal": objeto_literal,
                    "processo": proc,
                    "relator": rel,
                    "url": url_completa,
                    "http_status": status_http,
                    "eh_reidi_rfb": "REIDI" in temas_objeto and "receita federal" in h.lower(),
                })
                time.sleep(0.05)

    vol_por_dia = Counter(x["data"] for x in atos_aprovados)

    return {
        "total_varridos": total_atos_varridos,
        "contagem_orgaos": contagem_orgaos_filtro,
        "contagem_tipos": contagem_tipos_filtro,
        "volume_por_dia": vol_por_dia,
        "atos_aprovados": atos_aprovados,
        "atos_descartados": atos_descartados,
        "registros_reidi": registros_reidi_enquadramento,
        "acordaos_antaq_avaliados": acordaos_antaq_avaliados,
    }


def _coletar_edicoes_extras_janela(janela_dias: int = 30, data_ref: Optional[datetime.date] = None) -> Dict[str, Any]:
    """
    A-120: atos das edições extras (DO1E) de todos os dias corridos da janela, inclusive fim de semana e feriado.
    Dia sem edição extra é normal; dia que não pôde ser lido vai para ULTIMAS_FALHAS_LEITURA_DOU.
    """
    ref = data_ref or datetime.date.today()
    aprovados: List[Dict[str, Any]] = []
    acordaos: List[Dict[str, Any]] = []
    lidas = 0
    sem_acesso = False
    for delta in range(janela_dias + 1):
        d = (ref - datetime.timedelta(days=delta)).strftime("%d-%m-%Y")
        if sem_acesso and not _cache_dou_valido(d, "do1e"):
            continue
        res = _obter_indice_secao_opcional_inlabs(d, "do1e")
        if res.get("pdfs_sem_xml"):
            print(f"   [Aviso DOU] {d}: edição extra só em PDF, não lida: {', '.join(res['pdfs_sem_xml'])}")
        if not res.get("sucesso"):
            if res.get("tipo_falha") != "edicao_ausente":
                print(f"   [Aviso DOU] {d} (DO1E): {res.get('erro')}")
                ULTIMAS_FALHAS_LEITURA_DOU.append({"data": d, "secao": "edição extra", "erro": "indisponível"})
                if res.get("falha_acesso") or res.get("credencial_ausente"):
                    print("   [Aviso DOU] Sem acesso ao INLABS: das demais edições extras, só as já guardadas.")
                    sem_acesso = True
            continue
        lidas += 1
        if res.get("leitura_desatualizada"):
            print(f"   [Aviso DOU] {d}: edição extra não atualizada; vale a leitura anterior.")
            ULTIMAS_FALHAS_LEITURA_DOU.append({"data": d, "secao": "edição extra", "erro": "leitura incompleta"})
            sem_acesso = sem_acesso or bool(res.get("falha_acesso"))
        if res.get("itens"):
            filtrado = executar_coleta_e_filtragem(datas=[d], secoes=["do1e"])
            aprovados.extend(filtrado.get("atos_aprovados", []))
            acordaos.extend(filtrado.get("acordaos_antaq_avaliados", []))
    print(f"   -> Edições extras do DOU lidas: {lidas}; atos aprovados: {len(aprovados)}.")
    return {"atos_aprovados": aprovados, "acordaos_antaq_avaliados": acordaos}


def obter_cards_dou_por_aba(usar_cache_se_disponivel: bool = True, janela_dias: int = 30) -> Dict[str, list]:
    """
    Decisões 40 e 41 (28/11/2026, A-067):
    Consolida e distribui os atos aprovados do DOU dos últimos `janela_dias` dias corridos (leitura diária)
    nas abas existentes do Radar, sem gravar em `dados_reidi/`:
    - participativo: Consultas e audiências públicas publicadas no DOU
    - estruturacao: Decretos PPI/PND e Acórdãos ANTAQ de modelagem/arrendamento
    - leiloes: Editais e avisos de licitação de infraestrutura no DO3
    - sfn: Resoluções CMN, atos FMM, fundos garantidores e debêntures incentivadas (sem CNPJ)
    """
    datas_janela = _listar_datas_janela_dou(dias_corridos=janela_dias)
    # Datas recentes elegíveis a nova tentativa online (hoje + até 3 dias úteis anteriores, regra A-060)
    datas_recentes_online = set(datas_janela[:4])

    atos_aprovados = []
    acordaos_antaq = []
    urls_atos_vistos = set()
    urls_acordaos_vistos = set()

    for data_d in datas_janela:
        arq_filt = PASTA_CACHE_DOU / f"filtrado_abas_{data_d}.json"
        dados_dia = None

        if usar_cache_se_disponivel and arq_filt.exists():
            try:
                dados_dia = json.loads(arq_filt.read_text(encoding="utf-8"))
                if dados_dia.get("versao_filtro") != VERSAO_FILTRO_ABAS and _cache_dou_valido(data_d, "do1"):
                    dados_dia = None  # critério mudou: refaz a partir do Diário guardado
            except Exception:
                dados_dia = None

        if dados_dia is None:
            # Verifica se o dia já tem cache DOU válido (do1 ou do3) ou se é recente para tentativa online
            tem_cache_do1 = _cache_dou_valido(data_d, "do1")
            tem_cache_do3 = _cache_dou_valido(data_d, "do3")
            if data_d in datas_recentes_online:
                secoes_dia = ["do1", "do3"]
            else:
                secoes_dia = [s for s, ok in (("do1", tem_cache_do1), ("do3", tem_cache_do3)) if ok]

            if not secoes_dia:
                continue

            dados_dia = executar_coleta_e_filtragem(datas=[data_d], secoes=secoes_dia)
            # Só persiste o cache filtrado do dia se pelo menos uma seção teve leitura bem-sucedida
            if any(_cache_dou_valido(data_d, s) for s in secoes_dia):
                try:
                    arq_filt.write_text(json.dumps({
                        "data": data_d,
                        "versao_filtro": VERSAO_FILTRO_ABAS,
                        "atos_aprovados": dados_dia.get("atos_aprovados", []),
                        "acordaos_antaq_avaliados": dados_dia.get("acordaos_antaq_avaliados", []),
                    }, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception:
                    pass

        for ato in dados_dia.get("atos_aprovados", []):
            u = f"{ato.get('data')}|{ato.get('titulo')}|{ato.get('url')}"
            if u not in urls_atos_vistos:
                urls_atos_vistos.add(u)
                atos_aprovados.append(ato)

        for ac in dados_dia.get("acordaos_antaq_avaliados", []):
            u = f"{ac.get('data')}|{ac.get('numero')}|{ac.get('url')}"
            if u not in urls_acordaos_vistos:
                urls_acordaos_vistos.add(u)
                acordaos_antaq.append(ac)

    # A-120: edições extras, sem repetir ato já visto na edição ordinária
    extras = _coletar_edicoes_extras_janela(janela_dias)
    def _chave_ato(a):
        tit = _normalizar_titulo_dedup(a.get("titulo"))
        # Título sem número ("Retificação", "Despacho") não identifica o ato: usa também o endereço
        return (tit, a.get("orgao"), "" if re.search(r"\d", tit) else a.get("url"))

    titulos_vistos = {_chave_ato(a) for a in atos_aprovados}
    for ato in extras["atos_aprovados"]:
        chave = _chave_ato(ato)
        if chave not in titulos_vistos:
            titulos_vistos.add(chave)
            atos_aprovados.append(ato)
    numeros_vistos = {_normalizar_titulo_dedup(a.get("numero")) for a in acordaos_antaq}
    for ac in extras["acordaos_antaq_avaliados"]:
        if _normalizar_titulo_dedup(ac.get("numero")) not in numeros_vistos:
            acordaos_antaq.append(ac)
    atos_aprovados.sort(key=lambda a: _parse_data_dou(a.get("data", "")) or datetime.date.min, reverse=True)

    cards_distribuidos = {
        "participativo": [],
        "estruturacao": [],
        "leiloes": [],
        "sfn": [],
    }

    # 1. Atos Temáticos do DOU
    for ato in atos_aprovados:
        temas = ato.get("temas", [])
        tipo = ato.get("tipo", "Ato Normativo")
        titulo = ato.get("titulo", "")
        orgao = ato.get("orgao", "")
        data_br = ato.get("data", "")
        url = ato.get("url", "")
        l0 = ato.get("primeira_linha_literal", "")
        obj_ato = ato.get("objeto_literal") or l0
        proc = ato.get("processo", "")
        rel = ato.get("relator", "")

        # Pula habilitações fiscais individuais da Receita Federal (ficam só no JSONL local e no card agregado)
        if ato.get("eh_reidi_rfb"):
            continue

        # A. Aba Estruturação (PPI, PND, EVTEA)
        if "PND" in temas or "PPI" in temas or "EVTEA" in temas:
            # Se for o Acórdão 640, pula pois já possui card de contingência dedicado
            if "640" in titulo:
                continue

            sigla_est = "PPI / Presidência da República" if ("PND" in temas or "PPI" in temas) else "ANTAQ"
            cards_distribuidos["estruturacao"].append({
                "id": f"DOU_{ato.get('secao', 'DO1')}_{_codigo_estavel(url)}",
                "origem": f"DOU • {ato.get('secao', 'DO1')}",
                "estruturador_sigla": sigla_est,
                "prioridade_escopo": "PRIORIDADE_A_DESTAQUE" if ("PPI" in temas or "PND" in temas) else "PRIORIDADE_A",
                "categoria_item": "ESTUDO_EVTEA" if "EVTEA" in temas else "CONTRATACAO",
                "modalidade": f"{tipo} • DOU {data_br}",
                "titulo": titulo,
                "titulo_executivo": f"{tipo}: {titulo}",
                "descricao_bruta": obj_ato,
                "escopo_sintetico": obj_ato,
                "analise_riscos_segurabilidade": f"Publicação oficial no DOU ({orgao}).",
                "ficha_documental_verificada": True,
                "url": url,
                "valor_estimado": None,
                "valor_formatado": "Diretriz Governamental",
                "data_publicacao_br": data_br,
                "data_publicacao_iso": f"2026-{data_br[3:5]}-{data_br[:2]}" if len(data_br) >= 10 else "",
                "data_fim_br": "Em Vigor",
                "data_fim_iso": "",
                "dias_restantes": None,
                "tem_matriz_risco": True,
                "documentos": [
                    {"rotulo": f"📜 Publicação no DOU ({tipo})", "url": url, "categoria": "DOU"}
                ],
            })

        # B. Aba SFN (CMN, FMM, Fundos Garantidores, Debêntures Incentivadas)
        elif "SUSEP/CNSP" in temas or "CMN" in temas or "FMM" in temas or "fundos garantidores" in temas or "debêntures" in temas:
            partes_orgao = [p.strip() for p in orgao.split("/") if p.strip()]
            nome_entidade = partes_orgao[0] if partes_orgao else orgao
            sigla_orgao = partes_orgao[1] if len(partes_orgao) > 1 else partes_orgao[0]
            if "SUSEP/CNSP" in temas:
                eh_cnsp = bool(re.search(r"\bCNSP\b", titulo, re.I))
                sigla_orgao = "CNSP" if eh_cnsp else "SUSEP"
                nome_entidade = "Conselho Nacional de Seguros Privados" if eh_cnsp else "Superintendência de Seguros Privados"
            elif "CMN" in temas:
                sigla_orgao = "CMN"
                nome_entidade = "Conselho Monetário Nacional"
            elif "FMM" in temas:
                sigla_orgao = "CDFMM"
                nome_entidade = "Ministério de Portos e Aeroportos / CDFMM"
            elif "fundos garantidores" in temas:
                sigla_orgao = "MF / STN"
                nome_entidade = "Ministério da Fazenda"
            elif "debêntures" in temas:
                sigla_orgao = "MCID"
                nome_entidade = "Ministério das Cidades"

            vert_sfn = "mercado_capitais" if ("debêntures" in temas or "CMN" in temas) else "seguros"

            texto_limpo = re.sub(r"\bGM-MPOR\b", "GM (Portos e Aeroportos)", obj_ato, flags=re.I)
            texto_limpo = re.sub(r"\bMPOR\b", "Portos e Aeroportos", texto_limpo, flags=re.I)
            titulo_limpo = re.sub(r"\bGM-MPOR\b", "GM", titulo, flags=re.I)
            titulo_limpo = re.sub(r"\bMPOR\b", "Portos e Aeroportos", titulo_limpo, flags=re.I)

            cards_distribuidos["sfn"].append({
                "id": f"DOU_SFN_{_codigo_estavel(url)}",
                "vertical": vert_sfn,
                "status_ciclo": "VIGENTE",
                "orgao_sigla": sigla_orgao,
                "entidade": sigla_orgao,
                "entidade_nome": nome_entidade,
                "modalidade_numero": f"{tipo} • {titulo_limpo}",
                "modalidade_exibicao": f"{tipo} • DOU {data_br}",
                "titulo": titulo_limpo,
                "data_inicio_br": data_br,
                "data_publicacao_br": data_br,
                "data_fim_br": "Vigente",
                "data_fim_iso": "",
                "dias_restantes": None,
                "termo_casado": ", ".join(temas),
                "ementa": texto_limpo,
                "objeto_normativo": texto_limpo,
                "resumo_ia": "",
                "resumo_executivo": texto_limpo,
                "pontos_atencao": "",
                "url": url,
                "url_principal": url,
                "documentos": [
                    {"rotulo": f"📜 Publicação Oficial no DOU ({tipo})", "url": url, "categoria": "DOU"}
                ],
            })

        # C. Aba Participativo (Consultas e Audiências Públicas no DOU)
        elif "consulta pública" in tipo.lower() or "audiência pública" in tipo.lower():
            cards_distribuidos["participativo"].append({
                "id": f"DOU_PART_{_codigo_estavel(url)}",
                "orgao_sigla": orgao.split("/")[0] if "/" in orgao else orgao[:15],
                "titulo": titulo,
                "objeto_normativo": l0,
                "data_publicacao_br": data_br,
                "data_fim_br": "Ver Edital",
                "dias_restantes": None,
                "url": url,
            })

    # 2. Card Agregado de Habilitações REIDI (sem CNPJ individual) na Aba SFN
    qtd_reidi = sum(1 for ato in atos_aprovados if ato.get("eh_reidi_rfb"))
    if qtd_reidi > 0:
        desc_reidi = (
            f"Foram identificados {qtd_reidi} Atos Declaratórios Executivos de habilitação e coabilitação "
            f"ao Regime Especial de Incentivos para o Desenvolvimento da Infraestrutura (REIDI) publicados no DO1 nos últimos {janela_dias} dias "
            "(sem exposição de CNPJ individual nesta página pública)."
        )
        cards_distribuidos["sfn"].append({
            "id": "DOU_SFN_PAINEL_REIDI_AGREGADO",
            "vertical": "mercado_capitais",
            "status_ciclo": "VIGENTE",
            "orgao_sigla": "RFB / REIDI",
            "entidade": "RFB / REIDI",
            "entidade_nome": "Receita Federal do Brasil",
            "modalidade_numero": f"Painel de Monitoramento Fiscal • {qtd_reidi} Habilitações",
            "modalidade_exibicao": "Painel de Monitoramento Fiscal • DOU DO1",
            "titulo": f"Painel Agregado: {qtd_reidi} Atos Declaratórios de Habilitação no REIDI (Receita Federal)",
            "data_inicio_br": "Edições Recentes",
            "data_publicacao_br": "Edições Recentes",
            "data_fim_br": "Ativo",
            "data_fim_iso": "",
            "dias_restantes": None,
            "termo_casado": "REIDI",
            "ementa": desc_reidi,
            "objeto_normativo": desc_reidi,
            "resumo_ia": f"Monitoramento contínuo das habilitações do REIDI publicadas pela Receita Federal ({qtd_reidi} atos nos últimos {janela_dias} dias, sem exposição de CNPJ individual).",
            "resumo_executivo": f"Monitoramento contínuo das habilitações do REIDI publicadas pela Receita Federal ({qtd_reidi} atos nos últimos {janela_dias} dias).",
            "pontos_atencao": "Incentivo fiscal a projetos setoriais de infraestrutura (suspensão de PIS/COFINS em bens e serviços).",
            "url": "https://www.in.gov.br",
            "url_principal": "https://www.in.gov.br",
            "documentos": [
                {"rotulo": "🌐 Portal da Imprensa Nacional (DOU)", "url": "https://www.in.gov.br", "categoria": "DOU"}
            ],
        })

    # 3. Acórdãos ANTAQ filtrados pelo objeto que entraram (o 640 já possui card dedicado Portaria 530)
    urls_est_ja = {(c.get("titulo"), c.get("url")) for c in cards_distribuidos["estruturacao"] if c.get("url")}
    for ac in acordaos_antaq:
        if ac.get("passou_tematico") and "640" not in ac.get("numero", ""):
            titulo_ac = ac.get("numero", "")
            url_ac = ac.get("url", "")
            chave_ac = (titulo_ac, url_ac)
            if url_ac and chave_ac in urls_est_ja:
                continue
            if url_ac:
                urls_est_ja.add(chave_ac)
            ut_ac = ac.get("unidade_tecnica") or "ANTAQ"
            obj_ac = ac.get("objeto") or ac.get("primeira_linha_literal", "")
            temas_ac = ac.get("temas", [])

            cat_item = "DELIBERACAO_TARIFARIA" if "tarifa" in temas_ac else "ESTUDO_EVTEA"
            badge_mod = f"Acórdão Tarifário • {ut_ac}" if "tarifa" in temas_ac else f"Acórdão ANTAQ • {ut_ac}"

            cards_distribuidos["estruturacao"].append({
                "id": f"DOU_ANTAQ_{_codigo_estavel(url_ac)}",
                "origem": "DOU • DO1",
                "estruturador_sigla": f"ANTAQ • {ut_ac}",
                "prioridade_escopo": "PRIORIDADE_A",
                "categoria_item": cat_item,
                "modalidade": badge_mod,
                "titulo": titulo_ac,
                "titulo_executivo": f"{titulo_ac} — {ut_ac}",
                "descricao_bruta": obj_ac,
                "escopo_sintetico": obj_ac,
                "analise_riscos_segurabilidade": f"Deliberação oficial da Diretoria Colegiada da ANTAQ com base em manifestação da {ut_ac}.",
                "ficha_documental_verificada": True,
                "url": url_ac,
                "valor_estimado": None,
                "valor_formatado": "Deliberação Regulatória",
                "data_publicacao_br": ac.get("data", ""),
                "data_publicacao_iso": "",
                "data_fim_br": "Deliberado",
                "data_fim_iso": "",
                "dias_restantes": None,
                "tem_matriz_risco": True,
                "documentos": [
                    {"rotulo": f"📜 {titulo_ac} (DOU Oficial)", "url": url_ac, "categoria": "DOU"}
                ],
            })

    # 4. Consultas Públicas e Prorrogações de Ministérios na Aba Participativo (#participativo)
    # Gerados automaticamente a partir da lista conferida em cache_dou/candidatos_consultas_sombra_acumulado.json
    hoje = datetime.date.today()
    arq_sombra = PASTA_CACHE_DOU / "candidatos_consultas_sombra_acumulado.json"
    if arq_sombra.exists():
        try:
            candidatos_min = json.loads(arq_sombra.read_text(encoding="utf-8"))
        except Exception:
            candidatos_min = []

        if isinstance(candidatos_min, list):
            for c in candidatos_min:
                data_ed = (c.get("data_edicao") or "").strip()
                data_pub = _parse_data_dou(data_ed)
                data_pub_br = data_pub.strftime("%d/%m/%Y") if data_pub else data_ed.replace("-", "/")
                data_pub_iso = data_pub.strftime("%Y-%m-%d") if data_pub else ""

                titulo_cand = (c.get("titulo") or "").strip()
                orgao_cand = (c.get("orgao") or "").strip()
                tipo_cand = (c.get("tipo") or "Consulta Pública").strip()
                num_cand = (c.get("numero_ato") or "").strip()
                obj_cand = (c.get("objeto_literal") or "").strip()
                frase_prazo = (c.get("frase_literal_prazo") or "Ver ato").strip()
                url_cand = (c.get("url") or "").strip()

                data_ato = _extrair_data_ato_do_titulo(titulo_cand)
                data_ato_br = data_ato.strftime("%d/%m/%Y") if data_ato else ""
                if data_ato_br and data_pub_br and data_ato_br != data_pub_br:
                    texto_pub_br = f"Ato de {data_ato_br}, publicado no DOU em {data_pub_br}"
                else:
                    texto_pub_br = data_pub_br

                data_fim, tipo_prazo = calcular_data_final_prazo_sombra(frase_prazo, data_ed)
                if tipo_prazo in ("escrita", "calculada") and data_fim is not None:
                    dias_rest = (data_fim - hoje).days
                    if dias_rest < -3:
                        continue
                    data_fim_br = data_fim.strftime("%d/%m/%Y")
                    data_fim_iso = data_fim.strftime("%Y-%m-%d")
                    dias_desde_pub = (hoje - data_pub).days if data_pub else 999
                    if dias_rest < 0:
                        st_ciclo = "ENCERRADO_RECENTE"
                    elif dias_desde_pub <= 2 and dias_rest > 7:
                        st_ciclo = "LANCADO_48H"
                    elif dias_rest <= 7:
                        st_ciclo = "PRAZO_URGENTE"
                    else:
                        st_ciclo = "ABERTO"
                    if tipo_prazo == "calculada":
                        texto_janela = f"{frase_prazo} (até {data_fim_br} — data calculada a partir do ato)"
                    else:
                        texto_janela = frase_prazo
                else:
                    if data_pub and (hoje - data_pub).days > 45:
                        continue
                    data_fim_br = ""
                    data_fim_iso = ""
                    dias_rest = None
                    st_ciclo = "PRAZO_NO_ATO"
                    texto_janela = frase_prazo

                partes_orgao = [p.strip() for p in orgao_cand.split("/") if p.strip()]
                entidade_principal = partes_orgao[0] if partes_orgao else orgao_cand
                entidade_sub = " / ".join(partes_orgao[1:]) if len(partes_orgao) > 1 else entidade_principal
                id_card = (
                    f"DOU_MIN_{re.sub(r'[^0-9A-Za-z]', '', num_cand)}_{data_ed.replace('-', '')}"
                    if num_cand else f"DOU_MIN_{_codigo_estavel(url_cand)}"
                )

                cards_distribuidos["participativo"].append({
                    "id": id_card,
                    "vertical": "infra",
                    "status_ciclo": st_ciclo,
                    "orgao_sigla": orgao_cand,
                    "entidade": entidade_principal,
                    "entidade_nome": entidade_sub,
                    "modalidade_numero": f"{tipo_cand} nº {num_cand}" if num_cand else titulo_cand,
                    "modalidade_exibicao": f"{tipo_cand} • DOU DO1",
                    "titulo": titulo_cand,
                    "data_inicio_br": "",
                    "texto_janela": texto_janela,
                    "data_publicacao_br": texto_pub_br,
                    "data_publicacao_iso": data_pub_iso,
                    "data_fim_br": data_fim_br,
                    "data_fim_iso": data_fim_iso,
                    "dias_restantes": dias_rest,
                    "objeto_normativo": obj_cand,
                    "pontos_atencao": "",
                    "resumo_ia": "",
                    "url": url_cand,
                    "url_principal": url_cand,
                    "documentos": [
                        {
                            "rotulo": f"📜 Publicação Oficial no DOU (Edição {data_pub_br})",
                            "url": url_cand,
                            "categoria": "DOU"
                        }
                    ],
                })

    return cards_distribuidos


_MESES_PT_NUM = {
    "janeiro": 1, "fevereiro": 2, "março": 3, "marco": 3,
    "abril": 4, "maio": 5, "junho": 6, "julho": 7,
    "agosto": 8, "setembro": 9, "outubro": 10,
    "novembro": 11, "dezembro": 12,
}


def _codigo_estavel(texto: str) -> int:
    """Mesmo link, mesmo código em toda execução (hash() do Python muda a cada rodada)."""
    return int(hashlib.sha1((texto or "").encode("utf-8")).hexdigest()[:10], 16) % 100000


def _parse_data_dou(data_str: str) -> Optional[datetime.date]:
    """Converte data em DD-MM-YYYY, DD/MM/YYYY ou YYYY-MM-DD para datetime.date."""
    if not data_str:
        return None
    s = data_str.strip()
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _extrair_data_ato_do_titulo(titulo: str) -> Optional[datetime.date]:
    """Extrai a data do ato a partir do título (ex.: 'PORTARIA Nº 456, DE 29 DE SETEMBRO DE 2026')."""
    if not titulo:
        return None
    m = re.search(r"\bde\s+(\d{1,2})\s+de\s+([a-zçA-ZÇ]+)\s+de\s+(\d{4})\b", titulo, re.I)
    if not m:
        return None
    mes = _MESES_PT_NUM.get(m.group(2).lower())
    if not mes:
        return None
    try:
        return datetime.date(int(m.group(3)), mes, int(m.group(1)))
    except ValueError:
        return None


def calcular_data_final_prazo_sombra(frase_prazo: str, data_publicacao_dou: str) -> Tuple[Optional[datetime.date], str]:
    """
    Calcula a data final e o tipo ('escrita', 'calculada', 'sem_data') a partir
    da frase literal do prazo e da data de publicação no DOU (Decisão 25).
    """
    if not frase_prazo or frase_prazo.strip().lower() == "ver ato":
        return None, "sem_data"

    # Prazo em dias seguido da data da audiência pública: a data da audiência não é o fim do prazo
    m_aud = re.search(r"audi[eê]ncia\s+p[uú]blica|reuni[aã]o\s+p[uú]blica", frase_prazo, re.I)
    if m_aud and re.search(r"\b\d+(?:\s*\([^\)]+\))?\s+dias\b", frase_prazo[:m_aud.start()], re.I):
        frase_prazo = frase_prazo[:m_aud.start()]

    # 1. Data escrita explícita (DD/MM/AAAA ou DD de <mês> de AAAA)
    m_barra = re.search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", frase_prazo)
    if m_barra:
        try:
            dt = datetime.date(int(m_barra.group(3)), int(m_barra.group(2)), int(m_barra.group(1)))
            return dt, "escrita"
        except ValueError:
            pass

    m_ext = re.search(r"\b(\d{1,2})\s+de\s+([a-zçA-ZÇ]+)\s+de\s+(\d{4})\b", frase_prazo, re.I)
    if m_ext:
        mes = _MESES_PT_NUM.get(m_ext.group(2).lower())
        if mes:
            try:
                dt = datetime.date(int(m_ext.group(3)), mes, int(m_ext.group(1)))
                return dt, "escrita"
            except ValueError:
                pass

    # 2. Exclusões que exigem 'sem_data' (dias úteis ou outro marco inicial)
    if re.search(r"dias?\s+[uú]te(?:is|l)|dia\s+[uú]til|subsequente", frase_prazo, re.I):
        return None, "sem_data"
    if re.search(r"a\s+partir\s+do\s+(?:primeiro|segundo|terceiro|quarto|quinto|sexto|s[eé]timo|oitavo|nono|d[eé]cimo|\d+[ºo°])", frase_prazo, re.I):
        return None, "sem_data"

    # 3. 'N dias' corridos contados da data de publicação no DOU
    m_dias = re.search(
        r"(?:prazo\s+(?:m[aá]ximo\s+)?de\s+(?:at[eé]\s+)?|per[ií]odo\s+de\s+(?:at[eé]\s+)?)(\d+)(?:\s*\([^\)]+\))?\s+dias\b",
        frase_prazo,
        re.I,
    )
    marco_pub = re.search(
        r"(?:a\s+contar\s+da\s+(?:data\s+de\s+)?publica[çc][aã]o|contados?\s+(?:da|a\s+partir\s+da)\s+(?:data\s+de\s+)?publica[çc][aã]o|ap[oó]s\s+a\s+(?:data\s+de\s+)?publica[çc][aã]o)",
        frase_prazo,
        re.I,
    )
    data_pub = _parse_data_dou(data_publicacao_dou)
    if m_dias and marco_pub and data_pub:
        n_dias = int(m_dias.group(1))
        dt_fim = data_pub + datetime.timedelta(days=n_dias)
        if dt_fim.weekday() == 5:  # Sábado -> segunda-feira seguinte
            dt_fim += datetime.timedelta(days=2)
        elif dt_fim.weekday() == 6:  # Domingo -> segunda-feira seguinte
            dt_fim += datetime.timedelta(days=1)
        return dt_fim, "calculada"

    return None, "sem_data"


def extrair_frase_literal_prazo_sombra(texto: str) -> str:
    """
    Extrai a frase literal de prazo conforme regras aprovadas:
    1. Padrão A: Data explícita na MESMA frase de 'contribuições', 'manifestações' ou 'consulta'.
    2. Padrão B: 'prazo de N dias...' sem data calculada (apenas a oração literal).
    3. Sem data na mesma frase de consulta/contribuição/manifestação: retorna 'Ver ato'.
    """
    # Protege abreviações comuns da redação legislativa antes de quebrar em sentenças
    t_prot = re.sub(r'\b(art|arts|n[ºo°]|inc|par|fls|p[aá]g)\.\s*', r'\1_PONTO_ ', texto, flags=re.I)
    frases = [re.sub(r'_PONTO_\s*', '. ', f).strip() for f in re.split(r'[\.\n;]', t_prot) if f.strip()]

    # 1. Padrão A: data explícita na MESMA frase de 'contribuições', 'manifestações' ou 'consulta'
    for f in frases:
        if re.search(r'(?:contribui[çc]|manifesta[çc]|consulta|recep[çc][aã]o)', f, re.I):
            m = re.search(r'(?:at[eé]\s+(?:o\s+dia\s+|a\s+data\s+de\s+)?(?:\d{1,2}(?:/\d{1,2}/\d{4}|\s+de\s+[a-zçA-ZÇ]+\s+de\s+\d{4})))', f, re.I)
            if m:
                return m.group(0).strip()

    # 2. Padrão B: 'prazo de N dias...', 'prazo máximo de N dias...', 'no prazo de até N dias...' ou 'período de N dias...' sem data calculada (apenas o texto literal)
    for f in frases:
        if re.search(r'(?:contribui[çc]|manifesta[çc]|consulta|recep[çc][aã]o)', f, re.I):
            m_dias = re.search(r'(?:(?:no\s+)?prazo\s+de\s+at[eé]|prazo\s+(?:m[aá]ximo\s+)?de|per[ií]odo\s+de)\s+\d+(?:\s*\([^\)]+\))?\s+dias[^\.\n;]*', f, re.I)
            if m_dias:
                trecho = m_dias.group(0).strip()
                trecho = re.sub(r',\s*a\s+todos\s+os\s+seguintes\s+e-?mails?.*$', '', trecho, flags=re.I).strip()
                trecho = re.sub(r',\s*(?:para|pelo|pelos|por|atrav[eé]s\s+d[eo]s?)\s+[^,\n;]*e-?mails?.*$', '', trecho, flags=re.I).strip()
                return trecho

    return "Ver ato"


def _retificacao_referencia_ppb_em_cache(orgao_lower: str, texto_ret: str) -> bool:
    """
    Verifica se uma retificação cita uma data de publicação do DOU presente no cache local
    cujo ato referenciado (mesmo órgão e mesmo número) trata de Processo Produtivo Básico / PPB.
    """
    if not texto_ret:
        return False
    datas_citadas = []
    for m in re.finditer(r"(\d{1,2})\s+de\s+([a-zçA-ZÇ]+)\s+de\s+(\d{4})", texto_ret, re.I):
        mes = _MESES_PT_NUM.get(m.group(2).lower())
        if mes:
            datas_citadas.append(f"{int(m.group(1)):02d}-{mes:02d}-{m.group(3)}")
    for m in re.finditer(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b", texto_ret):
        datas_citadas.append(f"{int(m.group(1)):02d}-{int(m.group(2)):02d}-{m.group(3)}")

    nums_citados = set(re.findall(r"\bn[ºo°]?\s*(\d+[\.\d]*)\b", texto_ret, re.I))
    if not datas_citadas or not nums_citados:
        return False

    for d_str in dict.fromkeys(datas_citadas):
        arq_cache = PASTA_CACHE_DOU / f"dou_{d_str}_do1.json"
        if not arq_cache.exists():
            continue
        try:
            dados = json.loads(arq_cache.read_text(encoding="utf-8"))
        except Exception:
            continue
        for it in dados.get("itens", []):
            if (it.get("hierarchyStr") or "").strip().lower() != orgao_lower:
                continue
            tit_it = (it.get("title") or "").strip()
            cont_it = (it.get("content") or "").strip()
            m_num = re.search(r"n[ºo°]?\s*(\d+[\.\d]*)", tit_it, re.I)
            if m_num and m_num.group(1) in nums_citados:
                if re.search(r"processo\s+produtivo\s+b[aá]sico|\bppb\b", f"{tit_it} {cont_it}", re.I):
                    return True
    return False


def executar_varredura_consultas_modo_sombra(datas: List[str] = None, gravar_acumulado: bool = True, reconstruir: bool = False) -> List[Dict[str, Any]]:
    """
    Varredura diária em Modo Sombra (hoje + até 3 dias úteis anteriores sem cache válido)
    de novas consultas e prorrogações publicadas por Ministérios e Secretarias no DOU (DO1).
    Gera apenas lista de candidatos para validação humana prévia. Não publica nada no painel.
    """
    ULTIMAS_FALHAS_LEITURA_DOU.clear()

    datas_extra: List[str] = []
    if datas is None:
        datas = listar_datas_pendentes_dou(secao="do1")
        hoje_ref = datetime.date.today()
        # A-120: edições extras de hoje e dos 4 dias corridos anteriores (cobre fim de semana)
        datas_extra = [(hoje_ref - datetime.timedelta(days=n)).strftime("%d-%m-%Y") for n in range(4, -1, -1)]
    else:
        datas = list(dict.fromkeys(datas))

    arq_json = PASTA_CACHE_DOU / "candidatos_consultas_sombra_acumulado.json"
    acumulados: List[Dict[str, Any]] = []
    if not reconstruir and arq_json.exists():
        try:
            dados_antigos = json.loads(arq_json.read_text(encoding="utf-8"))
            if isinstance(dados_antigos, list):
                acumulados = dados_antigos
        except Exception:
            acumulados = []

    regex_ministerios = re.compile(
        r"Ministério dos Transportes|Ministério de Portos e Aeroportos|Ministério das Cidades|"
        r"Ministério da Fazenda|Ministério de Minas e Energia|Ministério do Planejamento|"
        r"Ministério do Desenvolvimento, Indústria, Comércio e Serviços|"
        r"Secretaria Especial do Programa de Parcerias de Investimentos|SEPPI",
        re.I
    )

    candidatos = []
    retificacoes_existentes = []
    retificacoes_sem_candidato = []
    descartados_ppb = []

    for d, sec in [(x, "do1") for x in datas] + [(x, "do1e") for x in datas_extra]:
        res = baixar_ou_carregar_indice_dou(d, "do1") if sec == "do1" else _obter_indice_secao_opcional_inlabs(d, "do1e")
        if not res.get("sucesso") and sec == "do1e":
            continue  # falha da edição extra é registrada em _coletar_edicoes_extras_janela
        if not res.get("sucesso"):
            erro_msg = res.get("erro") or "Falha desconhecida ao ler o DOU"
            ULTIMAS_FALHAS_LEITURA_DOU.append({
                "data": d,
                "secao": "DO1",
                "erro": erro_msg,
            })
            print(f"   [Aviso DOU] Falha na leitura do DOU ({d}, DO1): {erro_msg}")
            continue
        fonte_dia = res.get("fonte", "")
        itens = res.get("itens", [])

        for it in itens:
            h = it.get("hierarchyStr", "")
            tipo = (it.get("artType") or "").strip()
            titulo = (it.get("title") or "").strip()
            content = (it.get("content") or "").strip()
            url_title = (it.get("urlTitle") or "").strip()

            # Ignora Portaria 530 (acompanhamento prévio dedicado)
            if "530" in titulo or "530" in content:
                continue

            # Escopo: Ministérios e Secretarias (exclui agências com pipeline próprio)
            if not regex_ministerios.search(h) or "Agência Nacional" in h:
                continue

            texto_busca = f"{titulo} {content}"

            # Regra de gatilho estrito de participação social:
            # 1. Deve conter expressamente: 'consulta pública', 'audiência pública', 'tomada de subsídios', 'recebimento de contribuições' ou 'participação social'.
            # 2. Atos com 'prorroga' ou 'prorrogação' SÓ entram se o texto também trouxer 'consulta pública', 'audiência pública' ou 'contribuições' (elimina prorrogações internas/administrativas como COFIEX 184, RFB 742 e CVM 246).
            # 3. 'Despacho' só entra com 'consulta pública' ou 'audiência pública' expressamente no texto.
            if "despacho" in tipo.lower() or "despacho" in titulo.lower():
                if not re.search(r"consulta\s+p[uú]blica|audi[eê]ncia\s+p[uú]blica", texto_busca, re.I):
                    continue
            else:
                if not re.search(r"consulta\s+p[uú]blica|audi[eê]ncia\s+p[uú]blica|tomada\s+de\s+subs[ií]dios|recebimento\s+de\s+contribui[çc]|participa[çc][aã]o\s+social", texto_busca, re.I):
                    continue

            # Filtro negativo: homologação de resultado já concluído, gestão interna, servidores, pregão de custeio
            if re.search(
                r"homologa[çc][aã]o\s+e\s+publica[çc][aã]o\s+do\s+resultado|resultado\s+definitivo|"
                r"remo[çc][aã]o\s+interna|processo\s+disciplinar|preg[aã]o\s+eletr[oô]nico",
                texto_busca, re.I
            ):
                continue

            # Descarta sem registro (nem no JSON, nem no log) atos de Processo Produtivo Básico / PPB
            num_match_pre = re.search(r"n[ºo°]?\s*(\d+[\.\d]*)", titulo, re.I)
            num_pre = num_match_pre.group(1) if num_match_pre else ""
            if re.search(r"processo\s+produtivo\s+b[aá]sico|\bppb\b", texto_busca, re.I):
                if num_pre:
                    descartados_ppb.append((h.strip().lower(), num_pre))
                continue

            url_completa = _obter_url_oficial_ato(it)
            if _eh_item_xml_inlabs(it, fonte_dia):
                status_http = 200 if _confirmar_ato_no_xml(it) else 0
            else:
                status_http = testar_url_http_200(url_completa) if url_completa else 0

            # Obtém texto completo para extração literal (direto do XML no INLABS)
            txt_completo = obter_texto_completo_ato(url_completa, content, item=it) if status_http == 200 else content

            # Confirma número do ato no texto aberto (só True se houver número e constar do texto)
            num_match = re.search(r"n[ºo°]?\s*(\d+[\.\d]*)", titulo, re.I)
            num_str = num_match.group(1) if num_match else ""
            contem_num = bool(num_str and (num_str in txt_completo))

            # Confirma também no texto completo se trata de Processo Produtivo Básico / PPB (descarta sem registro)
            if re.search(r"processo\s+produtivo\s+b[aá]sico|\bppb\b", txt_completo, re.I):
                if num_str:
                    descartados_ppb.append((h.strip().lower(), num_str))
                continue

            # Retificação de ato já listado não entra como candidato novo
            eh_retificacao = bool(
                re.search(r"\bretifica[çc][aã]o\b", f"{titulo} {url_title}", re.I)
                or re.match(r"^\s*retifica[çc][aã]o\b", txt_completo, re.I)
            )
            if eh_retificacao:
                # Se retifica ato descartado como PPB (no mesmo lote ou em cache de dia anterior), descarta silenciosamente (sem registro)
                if any(
                    org_ppb == h.strip().lower() and re.search(rf"\bn[ºo°]?\s*{re.escape(num_ppb)}\b", f"{titulo} {txt_completo}", re.I)
                    for org_ppb, num_ppb in descartados_ppb
                ) or _retificacao_referencia_ppb_em_cache(h.strip().lower(), f"{titulo} {txt_completo}"):
                    continue
                ato_referenciado = None
                for ex in (acumulados + candidatos):
                    ex_num = (ex.get("numero_ato") or "").strip()
                    if not ex_num:
                        continue
                    mesmo_orgao = (ex.get("orgao", "").strip().lower() == h.strip().lower())
                    if mesmo_orgao and re.search(rf"\bn[ºo°]?\s*{re.escape(ex_num)}\b", f"{titulo} {txt_completo}", re.I):
                        ato_referenciado = ex
                        break
                if ato_referenciado is not None:
                    msg_ret = f"({d}) {titulo} -> retificação de candidato existente ({ato_referenciado.get('titulo', '')}) | {url_completa}"
                    print(f"   [Modo Sombra] retificação de candidato existente: {msg_ret}")
                    retificacoes_existentes.append(msg_ret)
                    continue
                msg_ret_sem = f"retificação sem candidato na lista: {titulo} | {url_completa}"
                print(f"   [Modo Sombra] {msg_ret_sem}")
                retificacoes_sem_candidato.append(msg_ret_sem)
                continue

            # Objeto literal e frase de prazo
            objeto_lit = extrair_objeto_ementa_literal(txt_completo)
            prazo_lit = extrair_frase_literal_prazo_sombra(txt_completo)

            candidatos.append({
                "data_edicao": d,
                "orgao": h,
                "tipo": tipo,
                "numero_ato": num_str,
                "titulo": titulo,
                "objeto_literal": objeto_lit,
                "frase_literal_prazo": prazo_lit,
                "url": url_completa,
                "http_status": status_http,
                "confirmacao_numero_no_texto": contem_num,
                "status_validacao": "CANDIDATO_MODO_SOMBRA",
            })

    if not gravar_acumulado:
        return candidatos

    # Grava relatório acumulado de candidatos em JSON e log de texto para auditoria (sem sobrescrever arquivos de 06/11)
    chaves_novas = {
        (c.get("data_edicao", ""), c.get("url", ""), c.get("titulo", ""))
        for c in candidatos
    }
    acumulados = [
        c for c in acumulados
        if (c.get("data_edicao", ""), c.get("url", ""), c.get("titulo", "")) not in chaves_novas
    ]
    acumulados.extend(candidatos)
    arq_json.write_text(json.dumps(acumulados, ensure_ascii=False, indent=2), encoding="utf-8")

    arq_log = PASTA_CACHE_DOU / "log_consultas_sombra_acumulado.txt"
    with open(arq_log, "w", encoding="utf-8") as f:
        f.write("=== RELATÓRIO ACUMULADO DO COLETOR DE CONSULTAS EM MODO SOMBRA (NÃO PUBLICADO) ===\n")
        f.write(f"Última atualização: {datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
        f.write(f"Datas varridas nesta execução: {', '.join(datas)} | Novos/atualizados: {len(candidatos)}\n")
        f.write(f"Total de candidatos acumulados: {len(acumulados)}\n\n")
        if ULTIMAS_FALHAS_LEITURA_DOU:
            f.write("--- Falhas de leitura do DOU nesta execução ---\n")
            for falha in ULTIMAS_FALHAS_LEITURA_DOU:
                f.write(f"  * ({falha.get('data', '')} {falha.get('secao', 'DO1')}) {falha.get('erro', '')}\n")
            f.write("\n")
        if retificacoes_existentes:
            f.write("--- Retificações de candidatos existentes (não incluídas como novas) ---\n")
            for r in retificacoes_existentes:
                f.write(f"  * retificação de candidato existente: {r}\n")
            f.write("\n")
        if retificacoes_sem_candidato:
            f.write("--- Retificações sem candidato na lista (descartadas) ---\n")
            for r in retificacoes_sem_candidato:
                f.write(f"  * {r}\n")
            f.write("\n")
        for idx, c in enumerate(acumulados, 1):
            f.write(f"[{idx}] ({c.get('data_edicao', '')}) {c.get('titulo', '')}\n")
            f.write(f"    Data Edição: {c.get('data_edicao', '')}\n")
            f.write(f"    Órgão: {c.get('orgao', '')}\n")
            f.write(f"    Tipo: {c.get('tipo', '')} | Número: {c.get('numero_ato', '')}\n")
            f.write(f"    Objeto Literal: {c.get('objeto_literal', '')}\n")
            f.write(f"    Prazo Literal: {c.get('frase_literal_prazo', '')}\n")
            f.write(f"    URL (HTTP {c.get('http_status', '')}): {c.get('url', '')}\n")
            f.write(f"    Número confere no texto aberto: {c.get('confirmacao_numero_no_texto', '')}\n\n")

    return candidatos


# ==============================================================================
# A-055 / DECISÃO 54 / A-077 (DECISÃO 59) / A-100 (DECISÃO 119): LISTA FECHADA DE ATOS DO DIA NO DOU
# Aprovada por Marcos em 27/11/2026 (nº 35), 08/12/2026 (nº 54), 09/12/2026 (nº 59) e 16/12/2026 (nº 119).
# Editar somente aqui ao ajustar órgãos ou tipos de ato.
# ==============================================================================
LISTA_FECHADA_ATOS_DO_DIA = {
    "ANTT": {
        "orgao_exibicao": "ANTT",
        "hierarquia_contem": ["agência nacional de transportes terrestres"],
        "titulo_prefixos": ["deliberação antt nº", "deliberacao antt nº", "deliberação antt n°"],
        "tipos_permitidos": ["deliberação"],
        "exige_diretoria_colegiada": True,
        "excluir_hierarquia": ["surod", "supas", "suroc", "superintendência"],
        # A-077 (Decisão 59): decisões de superintendências só com termos estruturais
        "tipos_superintendencia_permitidos": ["decisão", "decisao"],
        "termos_superintendencia_regex": (
            r"\breequil[ií]brio\b|"
            r"(?<!sem direito a )(?<!sem direito à )recomposi[cç][aã]o\s+do\s+equil[ií]brio(?:\s+econ[oô]mico[- ]financeiro)?|"
            r"revis[aã]o\s+(?:quinquenal|ordin[aá]ria|extraordin[aá]ria)\b|"
            r"antecipa(?:[cç][aã]o|r)\s+(?:a\s+execu[cç][aã]o\s+)?(?:d[aeo]s?\s+)?(?:obras?|investimentos?)|"
            r"(?:celebr\w+|assin\w+|aprov\w+|autoriz\w+|formaliz\w+|subscrev\w+)\s+(?:o\s+|a\s+|d[eo]\s+)?(?:\d+[ºo°]?\s+)?termo\s+aditivo|"
            r"\bcaducidade\b|"
            r"\brelicita[cç][aã]o\b|"
            r"prorroga[cç][aã]o\s+antecipada"
        ),
    },
    "ANTAQ": {
        "orgao_exibicao": "ANTAQ",
        "hierarquia_contem": ["agência nacional de transportes aquaviários"],
        "excluir_hierarquia": [
            "fiscalização",
            "gerência regional",
            "unidade regional",
            "administração e finanças",
        ],
        "excluir_tipos": [],
        # A-100 (Decisão 119): acórdãos da ANTAQ entram nos Atos do dia quando o objeto casa filtro_acordaos_antaq.json
        # ou os termos extras abaixo, sem alterar o filtro do radar.
        "acordaos_usar_filtro_radar": True,
        "acordaos_inclusao_extra_regex": {
            "tup_tlo_wacc": (
                r"terminal\s+de\s+uso\s+privado|\btup\b|contrato\s+de\s+ades[aã]o|"
                r"termo\s+de\s+libera[cç][aã]o\s+de\s+opera[cç][aã]o|\btlo\b|"
                r"\bwacc\b|custo\s+m[eé]dio\s+ponderado\s+de\s+capital"
            ),
        },
        "acordaos_exclusao_extra_regex": {
            "erro_material_plural": r"erros?\s+materiai?s?",
            "processo_fiscalizacao": r"processos?\s+de\s+fiscaliza[cç][aã]o",
        },
        # A-077 Rodadas 2 e 3 (Decisão 66): excluir deliberações da SOG de autorização de EBN / Termo de Autorização sem termo portuário
        "excluir_sog_ebn_regex": (
            r"empresa\s+brasileira\s+de\s+navega[cç][aã]o|\bebn\b|"
            r"navega[cç][aã]o\s+de\s+apoio\s+(?:mar[ií]timo|portu[aá]rio)|"
            r"navega[cç][aã]o\s+(?:de\s+)?(?:cabotagem|longo\s+curso|interior)|"
            r"\btermo\s+de\s+autoriza[cç][aã]o\b"
        ),
        "proteger_sog_portuario_regex": (
            r"terminal\s+de\s+uso\s+privado|\btup\b|esta[cç][aã]o\s+de\s+transbordo|"
            r"instala[cç][aã]o\s+portu[aá]ria|arrendamento|porto\s+organizado"
        ),
        "regras_subunidade": [
            {
                "subunidade": "superintendência de outorgas",
                "tipos": ["deliberação", "termo de liberação de operação", "despacho"],
                "titulo_contem": ["deliberação-sog", "termo de liberação de operação", "despacho"],
            },
            {
                "subunidade": "diretoria colegiada",
                "tipos": ["deliberação", "deliberacao", "resolução", "resolucao"],
                "titulo_contem": ["deliberação", "deliberacao", "resolução", "resolucao"],
            },
        ],
    },
    "ANAC": {
        "orgao_exibicao": "ANAC",
        "hierarquia_contem": [
            "agência nacional de aviação civil",
            "agencia nacional de aviacao civil",
        ],
        "excluir_hierarquia": [
            "superintendência",
            "superintendencia",
            "gerência",
            "gerencia",
            "coordenadoria",
        ],
        "tipos_permitidos": ["resolução", "resolucao", "decisão", "decisao"],
        "termos_obrigatorios_regex": (
            r"\bconcess[aã]o\b|\bconcess[oõ]es\b|\baeroporto\w*\b|\btarif[aá]\w*\b|"
            r"\breequil[ií]brio\b|revis[aã]o\s+(?:extra)?ordin[aá]ria|\boutorga\w*\b|"
            r"\bprobioqav\b|\bsaf\b|combust[ií]vel\s+sustent[aá]vel|\bcorsia\b|"
            r"descarboniza[cç][aã]o|combust[ií]vel\s+do\s+futuro"
        ),
        # A-077 (Decisão 59): Portarias da Superintendência de Serviços Aéreos sobre aviação regional / LC 214/2025
        "subunidade_aviacao_regional": [
            "superintendência de serviços aéreos",
            "superintendencia de servicos aereos",
        ],
        "tipos_aviacao_regional": ["portaria"],
        "termos_aviacao_regional_regex": (
            r"rotas?\s+(?:a[eé]reas?\s+)?regiona(?:l|is)|"
            r"avia[cç][aã]o\s+regional|"
            r"lei\s+complementar\s+n[ºo°]?\s*214(?:[/,]|\s+de\b)|"
            r"\blc\s*n?[ºo°]?\s*214/2025\b|"
            r"reforma\s+tribut[aá]ria"
        ),
        # A-100 (Decisão 119): Portarias Regulatórias (DAVSEC / segurança da aviação civil) da SIA
        "subunidade_infra_aeroportuaria": [
            "superintendência de infraestrutura aeroportuária",
            "superintendencia de infraestrutura aeroportuaria",
        ],
        "tipos_infra_aeroportuaria": ["portaria"],
        "termos_infra_aeroportuaria_regex": (
            r"portaria\s+regulat[oó]ria|\bdavsec\b|"
            r"diretriz\s+de\s+seguran[cç]a\s+da\s+avia[cç][aã]o\s+civil|"
            r"inspe[cç][aã]o\s+de\s+seguran[cç]a|"
            r"seguran[cç]a\s+da\s+avia[cç][aã]o\s+civil\s+contra\s+atos\s+de\s+interfer[eê]ncia\s+il[ií]cita"
        ),
        "excluir_infra_aeroportuaria_regex": (
            r"aprovar\s+o\s+programa\s+de\s+seguran[cç]a\s+aeroportu[aá]ria|"
            r"inscri[cç][aã]o\s+de\s+aer[oó]dromo|altera[cç][aã]o\s+cadastral|"
            r"exclus[aã]o\s+de\s+aer[oó]dromo|certificado\s+operacional\s+de\s+aeroporto"
        ),
    },
    "ANP": {
        "orgao_exibicao": "ANP",
        "hierarquia_contem": [
            "agência nacional do petróleo",
            "agencia nacional do petroleo",
        ],
        "excluir_hierarquia": [
            "superintendência",
            "superintendencia",
            "coordenadoria",
            "centro de pesquisas",
        ],
        "tipos_permitidos": ["resolução", "resolucao"],
        "termos_obrigatorios_regex": (
            r"\bprobioqav\b|\bsaf\b|combust[ií]vel\s+sustent[aá]vel\s+de\s+avia[cç][aã]o|"
            r"combust[ií]vel\s+do\s+futuro|combust[ií]ve(?:l|is)\s+mar[ií]tim\w*|"
            r"\bbunker\b.*sustent[aá]vel|descarboniza[cç][aã]o"
        ),
    },
    "MPOR_MT": {
        "orgaos_mapa": [
            ("ministério de portos e aeroportos", "Ministério de Portos e Aeroportos"),
            ("ministério dos transportes", "Ministério dos Transportes"),
        ],
        "excluir_hierarquia": [
            "agência nacional",
            "senatran",
            "secretaria nacional de trânsito",
            "dnit",
            "departamento nacional de infraestrutura de transportes",
        ],
        "tipos_permitidos": ["portaria", "extrato", "termo"],
        "termos_obrigatorios_regex": (
            r"\bfundo\s+garantidor\b|\bfdirs\b|\bconcess[aã]o\b|\bconcess[oõ]es\b|"
            r"\barrendamento\b|\barrendamentos\b|\boutorga\b|\boutorgas\b|"
            r"\bppi\b|parcerias\s+de\s+investimentos|\bdeb[eê]ntures?\b|\breidi\b"
        ),
    },
    # A-112: Bloco informativo enxuto — portarias que aprovam projeto como prioritário para debêntures
    "DEBENTURES_OUTROS_MINISTERIOS": {
        "orgaos_mapa": [
            ("ministério das cidades", "Ministério das Cidades"),
            ("ministerio das cidades", "Ministério das Cidades"),
            ("ministério de minas e energia", "Ministério de Minas e Energia"),
            ("ministerio de minas e energia", "Ministério de Minas e Energia"),
            ("ministério das comunicações", "Ministério das Comunicações"),
            ("ministerio das comunicacoes", "Ministério das Comunicações"),
            (
                "ministério da integração e do desenvolvimento regional",
                "Ministério da Integração e do Desenvolvimento Regional",
            ),
            (
                "ministerio da integracao e do desenvolvimento regional",
                "Ministério da Integração e do Desenvolvimento Regional",
            ),
        ],
        "excluir_hierarquia": [
            "agência nacional",
            "agencia nacional",
        ],
        "tipos_permitidos": ["portaria"],
    },
    "PPI": {
        "orgao_exibicao": "Programa de Parcerias de Investimentos (PPI)",
        "hierarquia_conselho": ["programa de parcerias de investimentos", "cppi"],
        "hierarquia_decreto": ["atos do poder executivo", "presidência da república"],
        "regex_qualificacao_ppi": r"qualific\w*.*(?:ppi|parcerias\s+de\s+investimentos)|(?:ppi|parcerias\s+de\s+investimentos).*qualific\w*",
    },
    # A-100 (Decisão 119): Decretos numerados da Presidência da República sobre infraestrutura de transportes
    "PRESIDENCIA_DECRETOS": {
        "orgao_exibicao": "Presidência da República",
        "hierarquia_contem": ["atos do poder executivo", "presidência da república"],
        "titulo_regex": r"^decreto\s+n[ºo°]\s*\d",
        "excluir_inicio_ementa_regex": r"^\(publicado\s+no\s+dou",
        "termos_obrigatorios_regex": (
            r"\bportos?\s+(?:organizados?|p[uú]blicos?|mar[ií]timos?|fluviais?)\b|"
            r"\bsetor\s+portu[aá]ri\w*\b|\bportu[aá]ri[oa]s?\b|"
            r"\baeroport\w*\b|\baer[oó]drom\w*\b|\bavia[cç][aã]o\s+civil\b|\btransporte\s+a[eé]reo\b|"
            r"\bhidrovi\w*\b|\bferrovi\w*\b|\brodovi\w*\s+federa(?:l|is)\b|"
            r"\bconcess[aã]o\s+rodovi[aá]ria\b|\bmalha\s+(?:ferrovi[aá]ria|rodovi[aá]ria)\b"
        ),
    },
    # A-077 (Decisão 59): Seção 3 — extratos de acordos dos próprios ministérios (MT e MPOR)
    "MPOR_MT_SECAO3": {
        "orgaos_mapa": [
            ("ministério de portos e aeroportos", "Ministério de Portos e Aeroportos"),
            ("ministério dos transportes", "Ministério dos Transportes"),
        ],
        "excluir_hierarquia": [
            "agência nacional",
            "agencia nacional",
            "senatran",
            "secretaria nacional de trânsito",
            "secretaria nacional de transito",
            "dnit",
            "departamento nacional de infraestrutura de transportes",
            "infra s.a",
            "valec",
            "empresa de planejamento e logística",
            "empresa de planejamento e logistica",
            "infraero",
            "empresa brasileira de infraestrutura aeroportuária",
            "empresa brasileira de infraestrutura aeroportuaria",
            "nav brasil",
            "autoridade portuária de santos",
            "autoridade portuaria de santos",
            "santos port authority",
            "companhia docas",
            "portosrio",
            "codeba",
            "codesp",
            "codesa",
            "cdrj",
            "cdp",
            "cdc",
        ],
        "tipos_permitidos": ["extrato"],
        "excluir_titulo_ou_tipo_regex": (
            r"\b(?:contrato|licita[cç][aã]o|aviso|dispensa|inexigibilidade|"
            r"preg[aã]o|edital|ata\s+de\s+registro)\b"
        ),
        "termos_obrigatorios_regex": (
            r"acordo\s+de\s+coopera[cç][aã]o(?:\s+t[eé]cnica)?|"
            r"protocolo\s+de\s+inten[cç][oõ]es|"
            r"memorando\s+de\s+entendimento|"
            r"termo\s+de\s+execu[cç][aã]o\s+descentralizada"
        ),
    },
}

_REGEX_CNPJ_ATO = re.compile(r"\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b|\b\d{14}\b|\bCNPJ\b", re.I)
_REGEX_CPF_ATO = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b|\bCPF\b", re.I)
_REGEX_SEI_ATO = re.compile(r"\b\d{5}\.\d{6}/\d{4}-\d{2}\b|\bSEI\b", re.I)


def _extrair_objeto_acordao_antaq(texto_completo: str, content: str = "") -> Tuple[str, bool]:
    """
    Extrai a frase do objeto de um acórdão da ANTAQ ('tratam d[eaoas]+ ... ACORDAM'),
    com a mesma expressão do radar. Retorna (objeto, achou_tratam_de).
    Quando não encontra 'tratam de', usa a primeira linha (sem cabeçalho de processo/interessado/relator).
    """
    txt = re.sub(r"\s+", " ", (texto_completo or content or "").strip())
    m_obj = re.search(
        r"tratam\s+d[eaoas]+\s+(.*?)(?=,\s*ACORDAM|\.\s*ACORDAM|\s*ACORDAM|$)",
        txt,
        re.I,
    )
    if m_obj:
        obj = re.sub(r"[\.,]?\s*ACORDAM.*$", "", m_obj.group(1), flags=re.I).strip()
        if obj:
            return obj, True
    fb = extrair_primeira_linha(content or txt)
    # Remove cabeçalhos numerados (1. Processo / 2. Interessado / 3. Relator / 4. Unidade Técnica) para não vazar nome de pessoa física
    fb_limpo = re.sub(
        r"^.*?\b(?:5\.\s*Ac[oó]rd[aã]o\s*:|ACORDAM\b)",
        "",
        fb,
        flags=re.I,
    ).strip(" -–:.")
    if fb_limpo and len(fb_limpo) >= 12:
        return fb_limpo, False
    fb_sem_meta = re.sub(
        r"\b(?:1\.\s*Processo|2\.\s*Interessad[oa]s?|3\.\s*Relator[a]?|4\.\s*Unidade\s+T[eé]cnica)\s*:[^0-9]*?(?=\b[2-5]\.|$)",
        " ",
        fb,
        flags=re.I,
    )
    fb_sem_meta = re.sub(r"\s{2,}", " ", fb_sem_meta).strip(" -–:.")
    return fb_sem_meta, False


def _truncar_fim_palavra(texto: str, limite: int, sufixo: str = "...") -> str:
    """Trunca texto em limite de caracteres sem cortar no meio de palavra."""
    t = re.sub(r"\s+", " ", (texto or "").strip())
    if len(t) <= limite:
        return t
    corte = max(1, limite - len(sufixo))
    pedaco = t[:corte]
    if " " in pedaco and (corte < len(t) and not t[corte].isspace()):
        pedaco = pedaco.rsplit(" ", 1)[0]
    pedaco = pedaco.rstrip(" ,;:-–")
    return pedaco + sufixo


def _sanitizar_ementa_ato_dia(
    titulo: str,
    content: str,
    eh_acordao_antaq: bool = False,
) -> Tuple[str, bool]:
    """
    Extrai ementa/primeira linha literal removendo ou omitindo trechos com CNPJ, CPF ou número/menção SEI.
    Para acórdãos da ANTAQ (A-100 / Decisão 119), usa a frase do objeto sem processo/interessado/relator.
    Retorna (ementa_limpa, teve_dado_sensivel_removido).
    """
    txt = re.sub(r"\s+", " ", (content or "").strip())
    if titulo and txt.lower().startswith(titulo.lower()):
        txt = txt[len(titulo):].strip(" -–:.")

    ementa = ""
    if eh_acordao_antaq:
        obj_ac, _ = _extrair_objeto_acordao_antaq(txt, txt)
        if obj_ac and len(obj_ac.strip(" .")) >= 12:
            ementa = obj_ac
    else:
        # A-077 Rodada 2 / A-100 (VICE-PRESIDENTE): prioriza ementa explícita antes do preâmbulo ou o Art. 1º após delibera:/resolve:/decide:
        m_pre = re.search(
            r"\b(?:[OA]\s+(?:SUPERINTENDENTE|DIRETORIA|DIRETOR|MINISTR[OA]|SECRET[ÁA]RI[OA]|(?:VICE-)?PRESIDENTE)|"
            r"A\s+Diretoria\s+Colegiada)\b",
            txt,
            re.I,
        )
        if m_pre and m_pre.start() >= 15:
            cand_em = txt[:m_pre.start()].strip(" -–:.")
            if len(cand_em) >= 15 and not re.match(r"^(?:Processo|No\s+uso)\b", cand_em, re.I):
                ementa = cand_em

        if not ementa:
            m_disp = re.search(r"\b(?:delibera|resolve|decide)\s*:\s*(.+)", txt, re.I)
            if m_disp:
                resto = m_disp.group(1).strip()
                m_fim = re.search(r"(?:\.?\s*Art\.\s*2[ºo°]|\.?\s*Par[áa]grafo\s+[úu]nico)", resto, re.I)
                cand_art = resto[:m_fim.start()].strip() if m_fim else resto[:320].strip()
                if len(cand_art) >= 15:
                    ementa = cand_art

        if not ementa or len(ementa.strip(" .")) < 12:
            ementa = extrair_objeto_ementa_literal(txt) if txt else ""
        if not ementa or len(ementa.strip(" .")) < 12:
            ementa = extrair_primeira_linha(txt) if txt else ""

        # Se a extração trouxe o preâmbulo inteiro com número de processo/CNPJ, tenta pegar após 'resolve:' / 'delibera:'
        if _REGEX_CNPJ_ATO.search(ementa) or _REGEX_CPF_ATO.search(ementa) or _REGEX_SEI_ATO.search(ementa):
            m_art = re.search(r"\b(?:resolve|delibera|autoriza|aprova|torna\s+p[uú]blic\w+|concede)\s*:?\s*(.+)", txt, re.I)
            if m_art:
                cand = m_art.group(1).strip()
                if len(cand) >= 12 and not (_REGEX_CNPJ_ATO.search(cand) or _REGEX_CPF_ATO.search(cand) or _REGEX_SEI_ATO.search(cand)):
                    ementa = _truncar_fim_palavra(cand, 280, "...")

    teve_sensivel = bool(
        _REGEX_CNPJ_ATO.search(ementa) or _REGEX_CPF_ATO.search(ementa) or _REGEX_SEI_ATO.search(ementa)
    )
    if teve_sensivel:
        # Remove trechos sensíveis mantendo apenas texto literal seguro; se restar vazio, devolve ""
        limpo = re.sub(r",?\s*(?:inscrit[ao]\s+no\s+)?CNPJ(?:/MF)?\s*(?:sob\s+o\s+)?(?:n[ºo°]?)?\s*[0-9\./-]*", "", ementa, flags=re.I)
        limpo = re.sub(r",?\s*(?:inscrit[ao]\s+no\s+)?CPF(?:/MF)?\s*(?:sob\s+o\s+)?(?:n[ºo°]?)?\s*[0-9\.-]*", "", limpo, flags=re.I)
        limpo = _REGEX_CNPJ_ATO.sub("", limpo)
        limpo = _REGEX_CPF_ATO.sub("", limpo)
        limpo = re.sub(r",?\s*(?:Processo\s*(?:n[ºo°]?)?\s*)?\d{5}\.\d{6}/\d{4}-\d{2}\s*[,;.]?", " ", limpo, flags=re.I)
        limpo = re.sub(r"\(\s*SEI\b[^)]*\)", "", limpo, flags=re.I)
        limpo = re.sub(r"\bSEI\b[^,.;)]*", "", limpo, flags=re.I)
        # Limpa parênteses vazios ou órfãos após remoção de SEI/CNPJ/CPF (A-100)
        limpo = re.sub(r"\(\s*[,;:\.\-]*\s*\)", "", limpo)
        limpo = re.sub(r"\(\s*([,.;:])", r"\1", limpo)
        limpo = re.sub(r"\(\s*$", "", limpo)
        limpo = re.sub(r"\s+([,.;:])", r"\1", limpo)
        limpo = re.sub(r"\s{2,}", " ", limpo).strip(" ,;:-")
        # Verificação final estrita: nunca vaza CNPJ, CPF ou SEI
        if _REGEX_CNPJ_ATO.search(limpo) or _REGEX_CPF_ATO.search(limpo) or _REGEX_SEI_ATO.search(limpo):
            return "", True
        ementa = limpo

    if len(ementa.strip(" .")) < 12:
        return "", teve_sensivel
    if len(ementa) > 280:
        ementa = _truncar_fim_palavra(ementa, 280, "...")
    return ementa, teve_sensivel


def _extrair_nucleo_decisao_antt(titulo: str, texto: str) -> str:
    """
    Extrai o núcleo decisório de uma Decisão de superintendência da ANTT
    (título + ementa antes do preâmbulo + caput do Art. 1º), evitando falsos positivos
    em parágrafos acessórios padrão (ex.: CPEU/PIT 'ressalvada eventual prorrogação
    mediante termo aditivo' ou 'sem direito à recomposição do equilíbrio').
    """
    txt = re.sub(r"\s+", " ", (texto or "").strip())
    if titulo and txt.lower().startswith(titulo.lower()):
        txt = txt[len(titulo):].strip(" -–:.")
    m_pre = re.search(r"\b[OA]\s+SUPERINTENDENTE\b", txt, re.I)
    ementa = txt[:m_pre.start()].strip() if m_pre else ""
    caput = ""
    m_dec = re.search(r"\bdecide\s*:\s*(.+)", txt, re.I)
    if m_dec:
        resto = m_dec.group(1)
        m_fim = re.search(r"(?:§\s*1[ºo°]?|Art\.\s*2[ºo°]?|Par[áa]grafo\s+[úu]nico|ANEXO\b)", resto, re.I)
        caput = resto[:m_fim.start()].strip() if m_fim else resto[:600].strip()
    elif not ementa:
        caput = txt[:600]
    return f"{titulo} {ementa} {caput}".strip()


def _extrair_nucleo_decisao_sog_antaq(titulo: str, texto: str) -> str:
    """
    Extrai o núcleo decisório de uma Deliberação da Superintendência de Outorgas da ANTAQ
    (título + ementa antes do preâmbulo + caput do Art. 1º após delibera:/resolve:/decide:).
    """
    txt = re.sub(r"\s+", " ", (texto or "").strip())
    if titulo and txt.lower().startswith(titulo.lower()):
        txt = txt[len(titulo):].strip(" -–:.")
    m_pre = re.search(r"\b[OA]\s+SUPERINTENDENTE\b", txt, re.I)
    ementa = txt[:m_pre.start()].strip() if m_pre else ""
    caput = ""
    m_disp = re.search(r"\b(?:delibera|resolve|decide)\s*:\s*(.+)", txt, re.I)
    if m_disp:
        resto = m_disp.group(1)
        m_fim = re.search(r"(?:§\s*1[ºo°]?|Art\.\s*2[ºo°]?|Par[áa]grafo\s+[úu]nico|ANEXO\b)", resto, re.I)
        caput = resto[:m_fim.start()].strip() if m_fim else resto[:600].strip()
    elif not ementa:
        caput = txt[:600]
    return f"{titulo} {ementa} {caput}".strip()


def _calcular_datas_edicao_extra(
    data_ref: datetime.date,
    pastas_historico: Optional[List[Path]] = None,
    max_recuo_dias: int = 10,
) -> List[str]:
    """
    Retorna, em ordem cronológica (DD-MM-AAAA), as datas de DO1E a consultar:
    desde a data da última edição do clipping publicada antes de data_ref
    (cobrindo véspera e dias sem edição, como fim de semana ou feriado) até data_ref.
    """
    limite_min = data_ref - datetime.timedelta(days=max_recuo_dias)
    datas_hist: List[datetime.date] = []
    for pasta in (pastas_historico or []):
        try:
            p = Path(pasta)
            if not p.exists():
                continue
            for arq in p.glob("clipping_????-??-??.html"):
                m = re.match(r"clipping_(\d{4}-\d{2}-\d{2})\.html$", arq.name)
                if not m:
                    continue
                d = datetime.date.fromisoformat(m.group(1))
                if limite_min <= d < data_ref:
                    datas_hist.append(d)
        except Exception:
            continue

    if datas_hist:
        inicio = max(datas_hist)
    elif data_ref.weekday() == 0:
        # Segunda-feira sem histórico local: sexta, sábado, domingo e segunda
        inicio = data_ref - datetime.timedelta(days=3)
    else:
        # Dia útil comum: véspera e o próprio dia
        inicio = data_ref - datetime.timedelta(days=1)

    datas: List[str] = []
    cursor = inicio
    while cursor <= data_ref:
        datas.append(cursor.strftime("%d-%m-%Y"))
        cursor += datetime.timedelta(days=1)
    return datas


def _normalizar_titulo_dedup(titulo: str) -> str:
    """Normaliza título para deduplicação (sem acentos, minúsculas, apenas letras e números)."""
    s = (titulo or "").replace("°", "o").replace("º", "o").replace("ª", "a")
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", "", s.lower())


def _carregar_ids_atos_publicados(
    pastas_historico: Optional[List[Path]],
    data_ref: datetime.date,
    dias_recuo: int = 10,
    data_execucao: Optional[datetime.date] = None,
) -> Tuple[set, set]:
    """
    Lê edições anteriores do clipping e retorna:
      - ids_atos: conjunto de identificadores `data-ato-id` (urlTitle / INLABS id), de `d < data_ref`
      - chaves_fallback: conjunto de pares `(href, titulo_lower)` dentro de `#atos-do-dia` (de `d < data_ref`),
        e triplas `("__pdf_titulo__", data_dd_mm_aaaa, titulo_normalizado)` para atos com origem PDF
        (de `d <= data_ref` e `d < data_execucao`, nunca da edição do dia da execução).
    """
    import html as _html_lib

    if data_execucao is None:
        try:
            from zoneinfo import ZoneInfo
            data_execucao = datetime.datetime.now(ZoneInfo("America/Sao_Paulo")).date()
        except Exception:
            data_execucao = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-3))).date()

    ids_atos = set()
    chaves_fallback = set()
    limite_min = data_ref - datetime.timedelta(days=dias_recuo)

    for pasta in (pastas_historico or []):
        try:
            p = Path(pasta)
            if not p.exists():
                continue
            for arq in p.glob("clipping_????-??-??.html"):
                m = re.match(r"clipping_(\d{4}-\d{2}-\d{2})\.html$", arq.name)
                if not m:
                    continue
                d = datetime.date.fromisoformat(m.group(1))
                ler_chaves_gerais = limite_min <= d < data_ref
                ler_chave_pdf = limite_min <= d <= data_ref and d < data_execucao
                if not (ler_chaves_gerais or ler_chave_pdf):
                    continue
                conteudo = arq.read_text(encoding="utf-8", errors="replace")
                if ler_chaves_gerais:
                    for aid in re.findall(r'data-ato-id="([^"]+)"', conteudo):
                        if aid.strip():
                            ids_atos.add(_html_lib.unescape(aid.strip()))
                m_sec = re.search(r'<section\s+id="atos-do-dia".*?</section>', conteudo, re.S | re.I)
                if m_sec:
                    sec_html = m_sec.group(0)
                    if ler_chaves_gerais:
                        for href, tit in re.findall(
                            r'<a\s+class="news-link"\s+href="([^"]+)"[^>]*>(.*?)</a>',
                            sec_html,
                            re.S | re.I,
                        ):
                            lk_limpo = _html_lib.unescape(href.strip())
                            tit_limpo = re.sub(r"<[^>]+>", "", _html_lib.unescape(tit)).strip().lower()
                            if lk_limpo and tit_limpo:
                                chaves_fallback.add((lk_limpo, tit_limpo))
                    # Chave extra (A-113 r2/r2b): só para atos publicados com origem PDF (data-ato-id="pdf-..."),
                    # lendo d <= data_ref apenas quando d < data_execucao (nunca a edição do próprio dia da execução).
                    if ler_chave_pdf:
                        for aid_raw, href, tit in re.findall(
                            r'data-ato-id="([^"]+)"(?:(?!data-ato-id=).)*?<a\s+class="news-link"\s+href="([^"]+)"[^>]*>(.*?)</a>',
                            sec_html,
                            re.S | re.I,
                        ):
                            aid_limpo = _html_lib.unescape(aid_raw.strip())
                            if aid_limpo.lower().startswith("pdf-"):
                                lk_limpo = _html_lib.unescape(href.strip())
                                tit_txt = re.sub(r"<[^>]+>", "", _html_lib.unescape(tit)).strip()
                                tit_norm = _normalizar_titulo_dedup(tit_txt)
                                m_dt = re.search(r"data=(\d{2}/\d{2}/\d{4})", lk_limpo)
                                dt_pub = m_dt.group(1).replace("/", "-") if m_dt else d.strftime("%d-%m-%Y")
                                if tit_norm:
                                    chaves_fallback.add(("__pdf_titulo__", dt_pub, tit_norm))
        except Exception:
            continue

    return ids_atos, chaves_fallback


def _obter_indice_secao_opcional_inlabs(data_str: str, secao: str) -> Dict[str, Any]:
    """
    Lê uma seção adicional (DO1E ou DO3) exclusivamente via INLABS (ou cache válido),
    sem cair no leiturajornal e sem retentativas longas. Se não existir, retorna sucesso=False.
    """
    return baixar_ou_carregar_indice_dou(
        data_str,
        secao,
        max_tentativas=1,
        forcar_atualizacao=False,
        ordem_fontes_override=["inlabs"],
    )


def _montar_ato_dia(
    it: Dict[str, Any],
    orgao_escolhido: str,
    data_str: str,
    marca: str = "",
) -> Optional[Dict[str, Any]]:
    """Monta o dicionário padronizado de um ato aprovado, sanitizando CNPJ/CPF/SEI."""
    url_oficial = _obter_url_oficial_ato(it)
    if not url_oficial:
        return None
    titulo = (it.get("title") or "").strip()
    titulo_limpo = _REGEX_CNPJ_ATO.sub("", titulo)
    titulo_limpo = _REGEX_CPF_ATO.sub("", titulo_limpo)
    titulo_limpo = _REGEX_SEI_ATO.sub("", titulo_limpo)
    titulo_limpo = re.sub(r"\s{2,}", " ", titulo_limpo).strip()

    texto_para_ementa = it.get("texto_integral") or (it.get("content") or "")
    tipo_ato = (it.get("artType") or "").strip()
    eh_acordao_antaq = (
        orgao_escolhido == "ANTAQ"
        and (
            "acórdão" in tipo_ato.lower()
            or "acordao" in tipo_ato.lower()
            or "acórdão" in titulo_limpo.lower()
            or "acordao" in titulo_limpo.lower()
        )
    )
    ementa_limpa, teve_sensivel = _sanitizar_ementa_ato_dia(
        titulo_limpo,
        texto_para_ementa,
        eh_acordao_antaq=eh_acordao_antaq,
    )
    ato_dict = {
        "orgao": orgao_escolhido,
        "orgao_detalhe": (it.get("hierarchyStr") or "").strip(),
        "tipo": tipo_ato,
        "titulo": titulo_limpo,
        "ementa": ementa_limpa,
        "link": url_oficial,
        "data_publicacao": data_str.replace("-", "/"),
        "dado_sensivel_ocultado": teve_sensivel,
        "id_ato": (it.get("urlTitle") or "").strip(),
        "marca": marca,
    }
    if eh_acordao_antaq and ementa_limpa:
        ato_dict["resumo_email"] = _truncar_fim_palavra(ementa_limpa, 160, "…")
    return ato_dict


def _filtrar_itens_secao1_atos_do_dia(
    itens: List[Dict[str, Any]],
    data_str: str,
    marca: str = "",
    chaves_vistas: Optional[set] = None,
    ids_ja_publicados: Optional[set] = None,
    chaves_fallback_publicadas: Optional[set] = None,
) -> Tuple[List[Dict[str, Any]], Counter]:
    """Aplica LISTA_FECHADA_ATOS_DO_DIA (Seção 1 / DO1E) sobre uma lista de itens do DOU."""
    cfg_antt = LISTA_FECHADA_ATOS_DO_DIA["ANTT"]
    cfg_antaq = LISTA_FECHADA_ATOS_DO_DIA["ANTAQ"]
    cfg_anac = LISTA_FECHADA_ATOS_DO_DIA["ANAC"]
    cfg_anp = LISTA_FECHADA_ATOS_DO_DIA["ANP"]
    cfg_min = LISTA_FECHADA_ATOS_DO_DIA["MPOR_MT"]
    cfg_deb_outros = LISTA_FECHADA_ATOS_DO_DIA["DEBENTURES_OUTROS_MINISTERIOS"]
    cfg_ppi = LISTA_FECHADA_ATOS_DO_DIA["PPI"]
    cfg_dec = LISTA_FECHADA_ATOS_DO_DIA["PRESIDENCIA_DECRETOS"]

    rgx_antt_sup = re.compile(cfg_antt["termos_superintendencia_regex"], re.I)
    rgx_antaq_ebn = re.compile(cfg_antaq["excluir_sog_ebn_regex"], re.I)
    rgx_antaq_port = re.compile(cfg_antaq["proteger_sog_portuario_regex"], re.I)
    rgx_antaq_ac_inc_extra = {
        k: re.compile(v, re.I) for k, v in cfg_antaq.get("acordaos_inclusao_extra_regex", {}).items()
    }
    rgx_antaq_ac_exc_extra = {
        k: re.compile(v, re.I) for k, v in cfg_antaq.get("acordaos_exclusao_extra_regex", {}).items()
    }
    rgx_anac_termos = re.compile(cfg_anac["termos_obrigatorios_regex"], re.I)
    rgx_anac_reg = re.compile(cfg_anac["termos_aviacao_regional_regex"], re.I)
    rgx_anac_sia_termos = re.compile(cfg_anac["termos_infra_aeroportuaria_regex"], re.I)
    rgx_anac_sia_exc = re.compile(cfg_anac["excluir_infra_aeroportuaria_regex"], re.I)
    rgx_anp_termos = re.compile(cfg_anp["termos_obrigatorios_regex"], re.I)
    rgx_min_termos = re.compile(cfg_min["termos_obrigatorios_regex"], re.I)
    rgx_ppi_qual = re.compile(cfg_ppi["regex_qualificacao_ppi"], re.I)
    rgx_dec_tit = re.compile(cfg_dec["titulo_regex"], re.I)
    rgx_dec_ex_ini = re.compile(cfg_dec["excluir_inicio_ementa_regex"], re.I)
    rgx_dec_termos = re.compile(cfg_dec["termos_obrigatorios_regex"], re.I)
    rgx_dec_pre = re.compile(
        r"\bO\s+(?:VICE-)?PRESIDENTE\s+DA\s+REP[ÚU]BLICA\b|\bD\s*E\s*C\s*R\s*E\s*T\s*A\s*:",
        re.I,
    )

    atos: List[Dict[str, Any]] = []
    descartados = Counter()
    vistas = chaves_vistas if chaves_vistas is not None else set()
    ids_pub = ids_ja_publicados or set()
    fb_pub = chaves_fallback_publicadas or set()

    for it in itens:
        h = (it.get("hierarchyStr") or "").strip()
        hl = h.lower()
        tipo = (it.get("artType") or "").strip()
        tl = tipo.lower()
        titulo = (it.get("title") or "").strip()
        tit_l = titulo.lower()
        content = (it.get("content") or "").strip()
        texto_completo = (it.get("texto_integral") or content).strip()
        url_title = (it.get("urlTitle") or "").strip()

        orgao_escolhido = None
        motivo_fora = None
        orgao_rastreio = None
        ato_informativo = False
        empresa_informativa = ""

        # 1. ANTT (Diretoria Colegiada + A-077: Decisões de superintendências com termos estruturais)
        if any(k in hl for k in cfg_antt["hierarquia_contem"]):
            orgao_rastreio = "ANTT"
            eh_delib_antt = any(tit_l.startswith(pref) for pref in cfg_antt["titulo_prefixos"])
            eh_sub = any(ex in hl for ex in cfg_antt["excluir_hierarquia"])
            if eh_delib_antt and not eh_sub and any(tp in tl for tp in cfg_antt["tipos_permitidos"]):
                orgao_escolhido = cfg_antt["orgao_exibicao"]
            elif eh_sub and (
                any(tp in tl for tp in cfg_antt["tipos_superintendencia_permitidos"])
                or any(tit_l.startswith(f"{tp} ") for tp in cfg_antt["tipos_superintendencia_permitidos"])
            ):
                nucleo = _extrair_nucleo_decisao_antt(titulo, texto_completo)
                if rgx_antt_sup.search(nucleo):
                    orgao_escolhido = cfg_antt["orgao_exibicao"]
                else:
                    motivo_fora = "superintendencia_sem_termo_relevante"
            else:
                motivo_fora = "superintendencia_ou_outro_tipo"

        # 2. ANTAQ
        elif any(k in hl for k in cfg_antaq["hierarquia_contem"]):
            orgao_rastreio = "ANTAQ"
            eh_acordao_antaq = (
                "acórdão" in tl or "acordao" in tl or "acórdão" in tit_l or "acordao" in tit_l
            )
            if any(ex in hl for ex in cfg_antaq["excluir_hierarquia"]):
                motivo_fora = "unidade_regional_ou_fiscalizacao"
            elif eh_acordao_antaq and cfg_antaq.get("acordaos_usar_filtro_radar"):
                obj_ac, achou_tratam = _extrair_objeto_acordao_antaq(texto_completo, content)
                regra_exc = None
                for e_nome, rgx_e in REGEX_ANTAQ_EXCLUSOES.items():
                    if rgx_e.search(obj_ac):
                        regra_exc = e_nome
                        break
                if not regra_exc:
                    for e_nome, rgx_e in rgx_antaq_ac_exc_extra.items():
                        if rgx_e.search(obj_ac):
                            regra_exc = e_nome
                            break
                if regra_exc:
                    motivo_fora = f"acordao_excluido_{regra_exc}"
                else:
                    casou_inc = any(rgx_a.search(obj_ac) for rgx_a in REGEX_ANTAQ_TEMAS.values()) or any(
                        rgx_a.search(obj_ac) for rgx_a in rgx_antaq_ac_inc_extra.values()
                    )
                    if casou_inc:
                        orgao_escolhido = cfg_antaq["orgao_exibicao"]
                        if not achou_tratam:
                            descartados[(orgao_rastreio, "acordao_fallback_primeira_linha")] += 1
                    else:
                        motivo_fora = "acordao_sem_tema" if achou_tratam else "acordao_sem_frase_tratam_de"
            elif any(ex in tl or ex in tit_l for ex in cfg_antaq["excluir_tipos"]):
                motivo_fora = "acordao_tratado_no_radar"
            else:
                casou_antaq = False
                for regra in cfg_antaq["regras_subunidade"]:
                    sub_alvo = regra["subunidade"]
                    if sub_alvo in hl or (sub_alvo == "diretoria colegiada" and hl.endswith("transportes aquaviários")):
                        if any(tp in tl for tp in regra["tipos"]) or any(tc in tit_l for tc in regra["titulo_contem"]):
                            casou_antaq = True
                            break
                if casou_antaq:
                    eh_sog_delib = (
                        "superintendência de outorgas" in hl
                        and ("deliberação" in tl or "deliberacao" in tl or "deliberação-sog" in tit_l)
                    )
                    if eh_sog_delib:
                        nucleo_sog = _extrair_nucleo_decisao_sog_antaq(titulo, texto_completo)
                        if rgx_antaq_ebn.search(nucleo_sog) and not rgx_antaq_port.search(nucleo_sog):
                            motivo_fora = "sog_autorizacao_ebn"
                        else:
                            orgao_escolhido = cfg_antaq["orgao_exibicao"]
                    else:
                        orgao_escolhido = cfg_antaq["orgao_exibicao"]
                else:
                    motivo_fora = "outro_tipo_ou_subunidade"

        # 3. ANAC (Diretoria + A-077: SSA aviação regional + A-100: SIA Portarias Regulatórias / DAVSEC)
        elif any(k in hl for k in cfg_anac["hierarquia_contem"]):
            orgao_rastreio = "ANAC"
            eh_ssa = any(sub in hl for sub in cfg_anac["subunidade_aviacao_regional"])
            eh_sia = any(sub in hl for sub in cfg_anac.get("subunidade_infra_aeroportuaria", []))
            eh_portaria = (
                any(tp in tl for tp in cfg_anac["tipos_aviacao_regional"])
                or any(tit_l.startswith(tp) for tp in cfg_anac["tipos_aviacao_regional"])
            )
            if eh_ssa and eh_portaria:
                if rgx_anac_reg.search(f"{titulo} {texto_completo}"):
                    orgao_escolhido = cfg_anac["orgao_exibicao"]
                else:
                    motivo_fora = "superintendencia_sem_termo_regional"
            elif eh_sia and eh_portaria:
                if rgx_anac_sia_exc.search(texto_completo[:900]):
                    motivo_fora = "sia_excluida_rotina"
                elif rgx_anac_sia_termos.search(f"{titulo} {texto_completo[:900]}"):
                    orgao_escolhido = cfg_anac["orgao_exibicao"]
                else:
                    motivo_fora = "sia_sem_termo_regulatorio"
            elif any(ex in hl for ex in cfg_anac["excluir_hierarquia"]):
                motivo_fora = "superintendencia_ou_gerencia"
            elif not (
                any(tp in tl for tp in cfg_anac["tipos_permitidos"])
                or any(tp in tit_l for tp in cfg_anac["tipos_permitidos"])
            ):
                motivo_fora = "tipo_fora_da_lista"
            elif not rgx_anac_termos.search(f"{titulo} {content}"):
                motivo_fora = "sem_termo_da_lista"
            else:
                orgao_escolhido = cfg_anac["orgao_exibicao"]

        # 4. ANP (Diretoria — Resoluções de ProBioQAV/SAF/transição em transportes)
        elif any(k in hl for k in cfg_anp["hierarquia_contem"]):
            orgao_rastreio = "ANP"
            if any(ex in hl for ex in cfg_anp["excluir_hierarquia"]):
                motivo_fora = "superintendencia_ou_coordenadoria"
            elif not (
                any(tp in tl for tp in cfg_anp["tipos_permitidos"])
                or any(tp in tit_l for tp in cfg_anp["tipos_permitidos"])
            ):
                motivo_fora = "tipo_fora_da_lista"
            elif not rgx_anp_termos.search(f"{titulo} {content}"):
                motivo_fora = "sem_termo_da_lista"
            else:
                orgao_escolhido = cfg_anp["orgao_exibicao"]

        # 5. Ministério de Portos e Aeroportos e Ministério dos Transportes
        elif any(k in hl for k, _ in cfg_min["orgaos_mapa"]):
            nome_min = next(nome for k, nome in cfg_min["orgaos_mapa"] if k in hl)
            orgao_rastreio = nome_min
            if any(ex in hl for ex in cfg_min["excluir_hierarquia"]):
                motivo_fora = "orgao_vinculado_ou_senatran"
            elif not any(tp in tl for tp in cfg_min["tipos_permitidos"]):
                motivo_fora = "tipo_fora_da_lista"
            elif not rgx_min_termos.search(f"{titulo} {content}"):
                motivo_fora = "sem_termo_da_lista"
            else:
                orgao_escolhido = nome_min

        # 6. Programa de Parcerias de Investimentos (CPPI e Decreto de qualificação no PPI)
        elif any(k in hl for k in cfg_ppi["hierarquia_conselho"]):
            orgao_rastreio = cfg_ppi["orgao_exibicao"]
            if "resolução" in tl or "resolucao" in tl or "resolução" in tit_l:
                orgao_escolhido = cfg_ppi["orgao_exibicao"]
            else:
                motivo_fora = "ato_ppi_nao_resolucao"
        elif any(k in hl for k in cfg_ppi["hierarquia_decreto"]):
            if ("decreto" in tl or "decreto" in tit_l) and rgx_ppi_qual.search(f"{titulo} {content}"):
                orgao_rastreio = cfg_ppi["orgao_exibicao"]
                orgao_escolhido = cfg_ppi["orgao_exibicao"]
            elif "decreto" in tl or "decreto" in tit_l:
                orgao_rastreio = cfg_dec["orgao_exibicao"]
                if not rgx_dec_tit.search(titulo):
                    motivo_fora = "decreto_sem_numero"
                else:
                    resto_dec = (
                        texto_completo[len(titulo):].strip(" -–:.")
                        if texto_completo.lower().startswith(titulo.lower())
                        else texto_completo
                    )
                    if rgx_dec_ex_ini.search(resto_dec):
                        motivo_fora = "decreto_republicacao_anexo"
                    else:
                        m_pre_dec = rgx_dec_pre.search(resto_dec)
                        ementa_dec = (
                            resto_dec[:m_pre_dec.start()].strip()
                            if m_pre_dec
                            else resto_dec[:400].strip()
                        )
                        if rgx_dec_termos.search(f"{titulo} {ementa_dec}"):
                            orgao_escolhido = cfg_dec["orgao_exibicao"]
                        else:
                            motivo_fora = "decreto_sem_termo_infra"
            else:
                orgao_rastreio = cfg_dec["orgao_exibicao"]
                motivo_fora = "ato_presidencia_nao_decreto"

        # 7. A-112: Bloco informativo enxuto — portarias que aprovam projeto como prioritário (debêntures)
        elif any(k in hl for k, _ in cfg_deb_outros["orgaos_mapa"]):
            nome_min_deb = next(nome for k, nome in cfg_deb_outros["orgaos_mapa"] if k in hl)
            orgao_rastreio = nome_min_deb
            eh_portaria_deb = (
                any(tp in tl for tp in cfg_deb_outros["tipos_permitidos"])
                or any(tit_l.startswith(tp) for tp in cfg_deb_outros["tipos_permitidos"])
            )
            if any(ex in hl for ex in cfg_deb_outros["excluir_hierarquia"]):
                motivo_fora = "orgao_vinculado_outro_ministerio"
            elif not eh_portaria_deb:
                motivo_fora = "tipo_fora_da_lista_debentures"
            else:
                dados_reidi_deb = extrair_dados_reidi_enquadramento(it, texto_completo, data_str, "do1", "")
                if dados_reidi_deb.get("tipo") == "prioritário":
                    orgao_escolhido = nome_min_deb
                    ato_informativo = True
                    pj_raw = (dados_reidi_deb.get("pessoa_juridica") or "").strip()
                    if pj_raw:
                        pj_raw = _REGEX_CNPJ_ATO.sub("", pj_raw)
                        pj_raw = _REGEX_CPF_ATO.sub("", pj_raw)
                        pj_raw = _REGEX_SEI_ATO.sub("", pj_raw)
                        empresa_informativa = re.sub(r"\s{2,}", " ", pj_raw).strip(" ,;-")
                else:
                    motivo_fora = "nao_eh_projeto_prioritario"

        if not orgao_escolhido:
            if orgao_rastreio and motivo_fora:
                descartados[(orgao_rastreio, motivo_fora)] += 1
            continue

        url_oficial = _obter_url_oficial_ato(it)
        if not url_oficial:
            descartados[(orgao_escolhido, "sem_urlTitle")] += 1
            continue

        chave_dedup = url_title if url_title else f"{url_oficial}|{tit_l}"
        chave_pdf_tit = ("__pdf_titulo__", data_str, _normalizar_titulo_dedup(titulo))
        if (url_title and url_title in ids_pub) or ((url_oficial, tit_l) in fb_pub) or (chave_pdf_tit in fb_pub):
            descartados[(orgao_escolhido, "ja_publicado_edicao_anterior")] += 1
            continue
        if chave_dedup in vistas:
            continue
        vistas.add(chave_dedup)

        ato = _montar_ato_dia(it, orgao_escolhido, data_str, marca=marca)
        if ato is not None:
            if ato_informativo:
                ato["informativo"] = True
                ato["categoria_informativa"] = "debentures_outros_ministerios"
                if empresa_informativa:
                    ato["empresa"] = empresa_informativa
            atos.append(ato)

    return atos, descartados


def _filtrar_itens_secao3_atos_do_dia(
    itens: List[Dict[str, Any]],
    data_str: str,
    chaves_vistas: Optional[set] = None,
    ids_ja_publicados: Optional[set] = None,
    chaves_fallback_publicadas: Optional[set] = None,
) -> Tuple[List[Dict[str, Any]], Counter]:
    """Aplica LISTA_FECHADA_ATOS_DO_DIA['MPOR_MT_SECAO3'] sobre itens da Seção 3 (DO3)."""
    cfg_s3 = LISTA_FECHADA_ATOS_DO_DIA["MPOR_MT_SECAO3"]
    rgx_excluir = re.compile(cfg_s3["excluir_titulo_ou_tipo_regex"], re.I)
    rgx_termos = re.compile(cfg_s3["termos_obrigatorios_regex"], re.I)

    atos: List[Dict[str, Any]] = []
    descartados = Counter()
    vistas = chaves_vistas if chaves_vistas is not None else set()
    ids_pub = ids_ja_publicados or set()
    fb_pub = chaves_fallback_publicadas or set()

    for it in itens:
        h = (it.get("hierarchyStr") or "").strip()
        hl = h.lower()
        if not any(k in hl for k, _ in cfg_s3["orgaos_mapa"]):
            continue

        nome_min = next(nome for k, nome in cfg_s3["orgaos_mapa"] if k in hl)
        tipo = (it.get("artType") or "").strip()
        tl = tipo.lower()
        titulo = (it.get("title") or "").strip()
        tit_l = titulo.lower()
        texto_completo = (it.get("texto_integral") or it.get("content") or "").strip()
        url_title = (it.get("urlTitle") or "").strip()

        if any(ex in hl for ex in cfg_s3["excluir_hierarquia"]):
            descartados[(nome_min, "secao3_vinculada_ou_estatal")] += 1
            continue
        if not (any(tp in tl for tp in cfg_s3["tipos_permitidos"]) or tit_l.startswith("extrato")):
            descartados[(nome_min, "secao3_nao_extrato")] += 1
            continue
        if rgx_excluir.search(f"{tipo} {titulo}"):
            descartados[(nome_min, "secao3_contrato_licitacao_ou_aviso")] += 1
            continue
        if not rgx_termos.search(f"{titulo} {texto_completo}"):
            descartados[(nome_min, "secao3_sem_termo_acordo")] += 1
            continue

        url_oficial = _obter_url_oficial_ato(it)
        if not url_oficial:
            descartados[(nome_min, "sem_urlTitle")] += 1
            continue

        chave_dedup = url_title if url_title else f"{url_oficial}|{tit_l}"
        chave_pdf_tit = ("__pdf_titulo__", data_str, _normalizar_titulo_dedup(titulo))
        if (url_title and url_title in ids_pub) or ((url_oficial, tit_l) in fb_pub) or (chave_pdf_tit in fb_pub):
            descartados[(nome_min, "ja_publicado_edicao_anterior")] += 1
            continue
        if chave_dedup in vistas:
            continue
        vistas.add(chave_dedup)

        ato = _montar_ato_dia(it, nome_min, data_str, marca="(Seção 3)")
        if ato is not None:
            atos.append(ato)

    return atos, descartados


def coletar_atos_do_dia(
    data_str: Optional[str] = None,
    secao: str = "do1",
    aguardar_disponibilidade: bool = False,
    sleep_fn=None,
    incluir_edicao_extra: bool = False,
    incluir_secao3: bool = False,
    pastas_historico: Optional[List[Path]] = None,
    ids_ja_publicados: Optional[set] = None,
    datas_edicao_extra_override: Optional[List[str]] = None,
    on_tentativa_cb=None,
) -> Dict[str, Any]:
    """
    Coleta os atos do DOU para a data informada (padrão: hoje) seguindo estritamente
    LISTA_FECHADA_ATOS_DO_DIA (Decisões nº 35, 54 e 59 / A-077).
    Não passa pela IA e não expõe CNPJ, CPF ou número/menção SEI.
    Quando aguardar_disponibilidade=True (usado pelo clipping), tenta novamente conforme
    parametros_dou.json (padrão: até 3 novas tentativas, de 10 em 10 minutos).
    Com incluir_edicao_extra=True, lê também DO1E da véspera, dias sem edição e hoje.
    Com incluir_secao3=True, lê também DO3 do dia (acordos dos próprios ministérios).
    """
    if not data_str:
        data_str = datetime.date.today().strftime("%d-%m-%Y")

    sec_lower = (secao or "do1").strip().lower()
    data_ref = datetime.datetime.strptime(data_str, "%d-%m-%Y").date()

    ids_pub, fb_pub = _carregar_ids_atos_publicados(pastas_historico, data_ref)
    if ids_ja_publicados:
        ids_pub |= set(ids_ja_publicados)

    # Modo isolado para DO1E ou DO3 (usado em ensaios ou consultas diretas por seção)
    if sec_lower in ("do1e", "do3"):
        res_opc = _obter_indice_secao_opcional_inlabs(data_str, sec_lower)
        if not res_opc.get("sucesso"):
            if sec_lower == "do1e" and res_opc.get("tipo_falha") == "edicao_ausente":
                return {
                    "disponivel": True,
                    "edicao_extra_inexistente": True,
                    "data": data_str,
                    "data_br": data_str.replace("-", "/"),
                    "erro": None,
                    "aviso": None,
                    "fonte": res_opc.get("fonte") or "inlabs",
                    "tentativas": 1,
                    "atos": [],
                    "descartados_por_orgao_motivo": {},
                    "total_varridos": 0,
                }
            return {
                "disponivel": False,
                "data": data_str,
                "data_br": data_str.replace("-", "/"),
                "erro": res_opc.get("erro") or f"Seção {sec_lower.upper()} indisponível",
                "aviso": f"Diário Oficial ({sec_lower.upper()}) ainda não disponível",
                "credencial_ausente": bool(res_opc.get("credencial_ausente")),
                "fonte": res_opc.get("fonte"),
                "tentativas": 1,
                "atos": [],
                "descartados_por_orgao_motivo": {},
                "total_varridos": 0,
            }
        itens_opc = res_opc.get("itens") or []
        if sec_lower == "do3":
            atos_opc, desc_opc = _filtrar_itens_secao3_atos_do_dia(
                itens_opc, data_str, ids_ja_publicados=ids_pub, chaves_fallback_publicadas=fb_pub
            )
        else:
            marca_extra = f"(edição extra de {data_str[:2]}/{data_str[3:5]})"
            atos_opc, desc_opc = _filtrar_itens_secao1_atos_do_dia(
                itens_opc,
                data_str,
                marca=marca_extra,
                ids_ja_publicados=ids_pub,
                chaves_fallback_publicadas=fb_pub,
            )
        descartados_fmt = {f"{org} | {mot}": qtd for (org, mot), qtd in sorted(desc_opc.items())}
        return {
            "disponivel": True,
            "data": data_str,
            "data_br": data_str.replace("-", "/"),
            "erro": None,
            "aviso": None,
            "fonte": res_opc.get("fonte"),
            "tentativas": 1,
            "atos": atos_opc,
            "descartados_por_orgao_motivo": descartados_fmt,
            "total_varridos": len(itens_opc),
        }

    params = _carregar_parametros_dou()
    max_retentativas = int(params.get("clipping_retentativas", 1)) if aguardar_disponibilidade else 0
    intervalo_seg = int(params.get("clipping_intervalo_segundos", 300))
    dormir = sleep_fn or time.sleep

    res: Dict[str, Any] = {}
    tentativas_feitas = 0
    tempos_tentativas: List[Dict[str, Any]] = []
    for tentativa in range(max_retentativas + 1):
        tentativas_feitas = tentativa + 1
        t_tent_ini = time.monotonic()
        res = baixar_ou_carregar_indice_dou(
            data_str,
            sec_lower,
            forcar_atualizacao=(tentativa > 0),
            permitir_pdf=True,
        )
        med = res.get("_medicao_fontes") or {}
        item_tent: Dict[str, Any] = {
            "tentativa": tentativas_feitas,
            "de_cache": bool(med.get("de_cache", res.get("de_cache", False))),
            "inlabs_s": med.get("inlabs_s"),
            "inlabs_resultado": med.get("inlabs_resultado"),
            "leiturajornal_s": med.get("leiturajornal_s"),
            "leiturajornal_resultado": med.get("leiturajornal_resultado"),
            "pdf_s": med.get("pdf_s"),
            "pdf_resultado": med.get("pdf_resultado"),
            "tipo_falha": None if res.get("sucesso") else res.get("tipo_falha"),
            "pausa_s": 0.0,
            "resultado": "sucesso" if res.get("sucesso") else _resumir_erro_curto(res.get("erro") or "indisponivel"),
            "duracao_total_s": round(time.monotonic() - t_tent_ini, 3),
        }
        tempos_tentativas.append(item_tent)

        vai_pausar = (
            not res.get("sucesso")
            and not res.get("credencial_ausente")
            and not res.get("falha_acesso")
            and tentativa < max_retentativas
        )
        if vai_pausar:
            if on_tentativa_cb is not None:
                try:
                    on_tentativa_cb([dict(t) for t in tempos_tentativas])
                except Exception:
                    pass
            minutos = max(1, intervalo_seg // 60)
            print(
                f"   [DOU] Edição {data_str} ({sec_lower.upper()}) ainda não disponível "
                f"(tentativa {tentativa + 1}/{max_retentativas + 1}); aguardando {minutos} min...",
                flush=True,
            )
            t_pausa_ini = time.monotonic()
            dormir(intervalo_seg)
            item_tent["pausa_s"] = round(time.monotonic() - t_pausa_ini, 3)
            item_tent["duracao_total_s"] = round(time.monotonic() - t_tent_ini, 3)

        inlabs_fmt = (
            f"{item_tent['inlabs_s']:.2f}s ({item_tent['inlabs_resultado']})"
            if item_tent["inlabs_s"] is not None
            else ("cache" if item_tent["de_cache"] else "n/a")
        )
        lj_fmt = (
            f"{item_tent['leiturajornal_s']:.2f}s ({item_tent['leiturajornal_resultado']})"
            if item_tent["leiturajornal_s"] is not None
            else ("cache" if item_tent["de_cache"] else "n/a")
        )
        print(
            f"   [DOU tempo] tentativa {tentativas_feitas}/{max_retentativas + 1}: "
            f"INLABS={inlabs_fmt} | leiturajornal={lj_fmt} | pausa={item_tent['pausa_s']:.2f}s | "
            f"resultado={item_tent['resultado']}",
            flush=True,
        )
        if on_tentativa_cb is not None:
            try:
                on_tentativa_cb([dict(t) for t in tempos_tentativas])
            except Exception:
                pass

        if res.get("sucesso"):
            break
        if res.get("credencial_ausente") or res.get("falha_acesso"):
            break

    if not res.get("sucesso"):
        cred_ausente = bool(res.get("credencial_ausente"))
        falha_acesso = bool(res.get("falha_acesso"))
        if cred_ausente:
            aviso = "Diário Oficial indisponível (credencial do INLABS ausente)"
        elif falha_acesso:
            try:
                from zoneinfo import ZoneInfo
                hora_brt = datetime.datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%H:%M")
            except Exception:
                hora_brt = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-3))).strftime("%H:%M")
            aviso = f"Diário Oficial indisponível às {hora_brt}"
        else:
            aviso = "Diário Oficial ainda não disponível"
        return {
            "disponivel": False,
            "data": data_str,
            "data_br": data_str.replace("-", "/"),
            "erro": res.get("erro") or aviso,
            "aviso": aviso,
            "credencial_ausente": cred_ausente,
            "falha_acesso": falha_acesso,
            "tipo_falha": res.get("tipo_falha"),
            "fonte": res.get("fonte"),
            "tentativas": tentativas_feitas,
            "tempos_tentativas": tempos_tentativas,
            "atos": [],
            "descartados_por_orgao_motivo": {},
            "total_varridos": 0,
        }

    chaves_vistas = set()
    itens = res.get("itens") or []
    atos, descartados = _filtrar_itens_secao1_atos_do_dia(
        itens,
        data_str,
        marca="",
        chaves_vistas=chaves_vistas,
        ids_ja_publicados=ids_pub,
        chaves_fallback_publicadas=fb_pub,
    )
    total_varridos = len(itens)
    secoes_lidas = [f"DO1 {data_str}"]

    # A-120: seções que existem ou podem existir e não puderam ser lidas (nunca confundir com dia sem edição)
    secoes_nao_lidas: List[Dict[str, str]] = []

    # A-077 Regra 1: Edição extra (DO1E) da véspera, dias sem edição do clipping e hoje
    if incluir_edicao_extra:
        datas_extra = (
            list(datas_edicao_extra_override)
            if datas_edicao_extra_override is not None
            else _calcular_datas_edicao_extra(data_ref, pastas_historico)
        )
        for d_extra in datas_extra:
            res_ex = _obter_indice_secao_opcional_inlabs(d_extra, "do1e")
            if not res_ex.get("sucesso"):
                # Edição extra inexistente é situação normal: não gera erro nem aviso
                if res_ex.get("tipo_falha") != "edicao_ausente":
                    secoes_nao_lidas.append({"secao": "DO1E", "data": d_extra, "erro": str(res_ex.get("erro") or "")})
                    print(f"   [Aviso DOU] Edição extra de {d_extra} não lida: {res_ex.get('erro')}", flush=True)
                continue
            if res_ex.get("leitura_desatualizada"):
                secoes_nao_lidas.append({"secao": "DO1E", "data": d_extra, "erro": str(res_ex.get("erro_ultima_leitura") or "")})
            itens_ex = res_ex.get("itens") or []
            total_varridos += len(itens_ex)
            secoes_lidas.append(f"DO1E {d_extra}")
            marca_ex = f"(edição extra de {d_extra[:2]}/{d_extra[3:5]})"
            atos_ex, desc_ex = _filtrar_itens_secao1_atos_do_dia(
                itens_ex,
                d_extra,
                marca=marca_ex,
                chaves_vistas=chaves_vistas,
                ids_ja_publicados=ids_pub,
                chaves_fallback_publicadas=fb_pub,
            )
            atos.extend(atos_ex)
            descartados.update(desc_ex)

    # A-077 Regra 4: Seção 3 (DO3) do dia — extratos de acordos dos próprios ministérios
    if incluir_secao3:
        res_s3 = baixar_ou_carregar_indice_dou(
            data_str,
            "do3",
            max_tentativas=1,
            forcar_atualizacao=False,
            ordem_fontes_override=["inlabs", "pdf"],
            permitir_pdf=True,
        )
        if res_s3.get("sucesso"):
            itens_s3 = res_s3.get("itens") or []
            total_varridos += len(itens_s3)
            secoes_lidas.append(f"DO3 {data_str}")
            atos_s3, desc_s3 = _filtrar_itens_secao3_atos_do_dia(
                itens_s3,
                data_str,
                chaves_vistas=chaves_vistas,
                ids_ja_publicados=ids_pub,
                chaves_fallback_publicadas=fb_pub,
            )
            atos.extend(atos_s3)
            descartados.update(desc_s3)
        elif res_s3.get("tipo_falha") != "edicao_ausente":
            secoes_nao_lidas.append({"secao": "DO3", "data": data_str, "erro": str(res_s3.get("erro") or "")})
            print(f"   [Aviso DOU] Seção 3 de {data_str} não lida: {res_s3.get('erro')}", flush=True)

    partes_aviso = []
    if any(x["secao"] == "DO1E" for x in secoes_nao_lidas):
        partes_aviso.append("Edição extra")
    if any(x["secao"] == "DO3" for x in secoes_nao_lidas):
        partes_aviso.append("Seção 3")
    aviso_parcial = ""
    if partes_aviso:
        aviso_parcial = " e ".join(partes_aviso) + (" indisponíveis" if len(partes_aviso) > 1 else " indisponível")

    descartados_fmt = {f"{org} | {mot}": qtd for (org, mot), qtd in sorted(descartados.items())}
    return {
        "disponivel": True,
        "data": data_str,
        "data_br": data_str.replace("-", "/"),
        "erro": None,
        "aviso": None,
        "falha_acesso": False,
        "tipo_falha": None,
        "fonte": res.get("fonte"),
        "tentativas": tentativas_feitas,
        "tempos_tentativas": tempos_tentativas,
        "secoes_lidas": secoes_lidas,
        "secoes_nao_lidas": secoes_nao_lidas,
        "aviso_parcial": aviso_parcial,
        "atos": atos,
        "descartados_por_orgao_motivo": descartados_fmt,
        "total_varridos": total_varridos,
    }


# ==============================================================================
# A-117 (PARTE B): CONSULTAS, AUDIÊNCIAS E TOMADAS DE SUBSÍDIOS NA SEÇÃO 3 (DO3)
# + BUSCA RETROATIVA DO1/DO3
# ==============================================================================

_RE_DOU3_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

_RE_DOU3_GATILHO_PRINCIPAL = re.compile(
    r"consulta\s+p[uú]blica|audi[eê]ncia\s+p[uú]blica|tomada\s+de\s+subs[ií]dios|"
    r"consulta\s+e\s+audi[eê]ncia\s+p[uú]blicas?|audi[eê]ncia\s+e\s+consulta\s+p[uú]blicas?",
    re.I,
)
_RE_DOU3_EXCLUSAO_TEXTO = re.compile(
    r"consulta\s+ao\s+mercado|\brfi\b|request\s+for\s+information|\brfp\b|request\s+for\s+proposal|"
    r"pesquisa\s+de\s+pre[çc]os?|coleta\s+de\s+pre[çc]os?|preg[aã]o\s+eletr[oô]nico|\bpreg[aã]o\b|"
    r"loca[çc][aã]o\s+de\s+im[oó]ve(?:l|is)|prospec[çc][aã]o\s+de\s+im[oó]ve(?:l|is)|"
    r"aviso\s+de\s+licita[çc][aã]o|procedimento\s+de\s+licita[çc][aã]o|dispensa\s+de\s+licita[çc][aã]o|"
    r"inexigibilidade\s+de\s+licita[çc][aã]o|modalidade\s+de\s+licita[çc][aã]o",
    re.I,
)
_RE_DOU3_EXCLUSAO_TIPO_TITULO = re.compile(
    r"extrato\s+de\s+contrato|extrato\s+de\s+termo|aviso\s+de\s+licita[çc][aã]o|"
    r"aviso\s+de\s+altera[çc][aã]o|aviso\s+de\s+coleta\s+de\s+pre[çc]os|aviso\s+de\s+licen[çc]a|"
    r"resultado\s+de\s+julgamento|edital\s+de\s+intima[çc][aã]o|concurso\s+p[uú]blico|"
    r"processo\s+seletivo|ata\s+de\s+registro\s+de\s+pre[çc]os|preg[aã]o",
    re.I,
)
# Participação social sobre outorga (leilão, concessão, arrendamento, PPP...) cita "licitação" com
# frequência e NÃO é compra pública: só sai se for mesmo compra do órgão (decisão de Marcos, 29/12/2026).
_RE_DOU3_OUTORGA = re.compile(
    r"concess[aãoõ]|leil[aãoõ]|arrendamento|desestatiza|parceria\s+p[uú]blico-privada|\bppp\b|"
    r"outorga|permiss[aã]o|autoriza[çc][aã]o\s+portu[aá]ria",
    re.I,
)
_RE_DOU3_COMPRA_INEQUIVOCA = re.compile(
    r"consulta\s+ao\s+mercado|\brfi\b|request\s+for\s+information|\brfp\b|request\s+for\s+proposal|"
    r"pesquisa\s+de\s+pre[çc]os?|coleta\s+de\s+pre[çc]os?|\bpreg[aã]o\b|"
    r"loca[çc][aã]o\s+de\s+im[oó]ve(?:l|is)|prospec[çc][aã]o\s+de\s+im[oó]ve(?:l|is)",
    re.I,
)


def _eh_compra_publica_dou3(cabecalho: str, inicio: str) -> bool:
    """True só para compras do próprio órgão; participação social sobre outorga nunca é descartada por citar licitação."""
    bloco = f"{cabecalho} {inicio}"
    if _RE_DOU3_OUTORGA.search(bloco) and _RE_DOU3_GATILHO_PRINCIPAL.search(bloco):
        return bool(_RE_DOU3_COMPRA_INEQUIVOCA.search(bloco))
    return bool(_RE_DOU3_EXCLUSAO_TEXTO.search(bloco) or _RE_DOU3_EXCLUSAO_TIPO_TITULO.search(cabecalho))


JANELA_CONSULTAS_DOU3_DIAS = 120


def _listar_datas_consultas_dou3(hoje: datetime.date) -> List[str]:
    """Dias pendentes (rede) + dias já guardados na janela: o aviso fica no bloco até vencer, não só no dia."""
    datas = listar_datas_pendentes_dou(data_ref=hoje, secao="do3")
    for i in range(1, JANELA_CONSULTAS_DOU3_DIAS + 1):
        d_str = (hoje - datetime.timedelta(days=i)).strftime("%d-%m-%Y")
        if _cache_dou_valido(d_str, secao="do3"):
            datas.append(d_str)
    return list(dict.fromkeys(datas))


def _normalizar_texto_dou3(texto: str) -> str:
    s = unicodedata.normalize("NFKD", str(texto or ""))
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", s).strip().lower()


def _sanitizar_texto_dou3(texto: str) -> str:
    s = re.sub(r"\s+", " ", str(texto or "")).strip()
    s = _RE_DOU3_EMAIL.sub("", s)
    s = re.sub(r"\s{2,}", " ", s).strip()
    return s


def carregar_parametros_consultas_dou3(caminho_config: Optional[Path] = None) -> List[Dict[str, Any]]:
    """Carrega a lista de grupos de órgãos de parametros_consultas_dou3.json."""
    arq = Path(caminho_config) if caminho_config else ARQ_PARAMETROS_CONSULTAS_DOU3
    if not arq.exists():
        return []
    dados = json.loads(arq.read_text(encoding="utf-8"))
    grupos = dados.get("grupos") if isinstance(dados, dict) else []
    return [g for g in (grupos or []) if isinstance(g, dict)]


def _casar_orgao_em_lista_dou3(h_norm: str, lista_orgaos: List[str]) -> Optional[str]:
    for org in (lista_orgaos or []):
        o_norm = _normalizar_texto_dou3(org)
        if not o_norm:
            continue
        if len(o_norm) <= 6 and re.fullmatch(r"[a-z0-9.]+", o_norm):
            if re.search(rf"\b{re.escape(o_norm)}\b", h_norm):
                return org
        else:
            if o_norm in h_norm:
                return org
    return None


def _casar_grupo_orgao_dou3(hierarchy_str: str, grupos: List[Dict[str, Any]]) -> Tuple[Optional[str], Optional[str]]:
    """Casa exclusivamente pelo órgão em hierarchyStr, respeitando grupos ativos e exclusões de grupo."""
    h_norm = _normalizar_texto_dou3(hierarchy_str)
    if not h_norm:
        return None, None
    for g in grupos:
        if not g.get("ativo", False):
            continue
        excl = g.get("excluir_orgaos") or []
        if excl and _casar_orgao_em_lista_dou3(h_norm, excl):
            continue
        casado = _casar_orgao_em_lista_dou3(h_norm, g.get("orgaos") or [])
        if casado:
            return str(g.get("nome") or ""), casado
    return None, None


def _formatar_orgao_exibicao_dou3(hierarchy_str: str) -> str:
    partes = [p.strip() for p in str(hierarchy_str or "").split("/") if p.strip()]
    if not partes:
        return ""
    if len(partes) >= 2 and partes[0].lower().startswith("ministério"):
        return f"{partes[1]} ({partes[0]})"
    if len(partes) >= 2 and partes[0].lower().startswith("governo do estado"):
        return f"{partes[-1]} ({partes[1]})"
    if len(partes) >= 2:
        return f"{partes[0]} / {partes[1]}"
    return partes[0]


def _chave_orgao_dou3(hierarchy_str: str) -> str:
    h_norm = _normalizar_texto_dou3(hierarchy_str)
    mapa = [
        ("agencia nacional de transportes aquaviarios", "antaq"),
        ("agencia nacional de aviaca", "anac"),
        ("agencia nacional de transportes terrestres", "antt"),
        ("departamento nacional de infraestrutura de transportes", "dnit"),
        ("secretaria extraordinaria do mercado de carbono", "semc"),
        ("banco central do brasil", "bcb"),
        ("comissao de valores mobiliarios", "cvm"),
        ("superintendencia de seguros privados", "susep"),
        ("conselho nacional de seguros privados", "cnsp"),
        ("conselho monetario nacional", "cmn"),
        ("superintendencia nacional de previdencia complementar", "previc"),
        ("secretaria do tesouro nacional", "stn"),
        ("secretaria de reformas economicas", "sre"),
        ("agencia nacional de energia eletrica", "aneel"),
        ("agencia nacional do petroleo", "anp"),
        ("agencia nacional de mineracao", "anm"),
        ("administracao dos portos de paranagua", "appa"),
        ("infraero", "infraero"),
        ("infra s.a", "infra_sa"),
        ("ministerio de portos e aeroportos", "mpor"),
        ("ministerio dos transportes", "mt"),
        ("secretaria especial do programa de parcerias", "seppi"),
    ]
    for padrao, sigla in mapa:
        if padrao in h_norm:
            return sigla
    partes = [p.strip() for p in h_norm.split("/") if p.strip()]
    return partes[1] if len(partes) >= 2 else (partes[0] if partes else "")


def _normalizar_numero_ano_dou3(num_str: str) -> str:
    m = re.search(r"(?<![\d.])(\d{1,5})\s*/\s*(?:([A-Z]{2,10})\s*/\s*)?(\d{4})(?![\d-])", str(num_str or ""), re.I)
    if not m:
        return ""
    setor = f"{m.group(2).upper()}/" if m.group(2) else ""
    return f"{int(m.group(1))}/{setor}{m.group(3)}"


def _extrair_tipo_e_numero_consulta_dou3(art_type: str, titulo: str, inicio_texto: str) -> Tuple[str, str]:
    """Extrai o tipo de participação e número/ano normalizado do título ou início do texto."""
    bloco = f"{titulo}\n{inicio_texto[:900]}"
    padroes = [
        (
            "Tomada de Subsídios",
            r"tomada\s+de\s+subs[ií]dios(?:\s+[A-Z]{2,10})?\s*(?:n[ºo°\.]*)?\s*(\d{1,5}\s*/\s*(?:[A-Z]{2,10}\s*/\s*)?\d{4})",
        ),
        (
            "Consulta Pública",
            r"consulta(?:\s+e\s+audi[eê]ncia)?\s+p[uú]blicas?(?:\s+[A-Z0-9/-]{1,12})?\s*(?:n[ºo°\.]*)?\s*(\d{1,5}\s*/\s*\d{4})",
        ),
        (
            "Audiência Pública",
            r"audi[eê]ncia(?:\s+e\s+consulta)?\s+p[uú]blicas?(?:\s+[A-Z0-9/-]{1,12})?\s*(?:n[ºo°\.]*)?\s*(\d{1,5}\s*/\s*\d{4})",
        ),
    ]
    for tipo_nome, rx in padroes:
        m = re.search(rx, bloco, re.I)
        if m:
            return tipo_nome, _normalizar_numero_ano_dou3(m.group(1))

    # Fallback: identifica o tipo mesmo sem número/ano explícito
    bloco_low = _normalizar_texto_dou3(f"{art_type} {titulo} {inicio_texto[:350]}")
    num_fb = _normalizar_numero_ano_dou3(titulo) or _normalizar_numero_ano_dou3(inicio_texto[:300])
    if "tomada de subsidios" in bloco_low:
        return "Tomada de Subsídios", num_fb
    if "audiencia publica" in bloco_low and "consulta publica" not in bloco_low:
        return "Audiência Pública", num_fb
    if "consulta publica" in bloco_low or "consulta e audiencia" in bloco_low or "audiencia e consulta" in bloco_low:
        return "Consulta Pública", num_fb
    return (art_type or "Aviso").strip(), num_fb


def _identificar_seguimento_dou3(art_type: str, titulo: str, inicio_texto: str) -> Optional[str]:
    cab = _normalizar_texto_dou3(f"{art_type} {titulo}")
    ini = _normalizar_texto_dou3(inicio_texto[:120])
    if "retificacao" in cab or ini.startswith("retificacao") or ini.startswith("aviso de retificacao"):
        return "retificação"
    if "prorrogacao" in cab or ini.startswith("aviso de prorrogacao"):
        return "prorrogação"
    if "comunicado" in cab or ini.startswith("comunicado"):
        return "comunicado"
    if re.search(r"\bprorrogar\s+(?:ate|por|o\s+prazo)", _normalizar_texto_dou3(inicio_texto[:900])):
        return "prorrogação"
    return None


_NUM_EXTENSO_DIAS_DOU3 = {
    "dez": 10, "quinze": 15, "vinte": 20, "trinta": 30, "quarenta": 40, "quarenta e cinco": 45,
    "sessenta": 60, "setenta e cinco": 75, "noventa": 90, "cento e vinte": 120,
}


def _prazo_dias_da_publicacao_dou3(texto: str, data_edicao: str) -> Optional[datetime.date]:
    """Duração da CONSULTA em dias contados da publicação, com número em algarismo ou por extenso."""
    nums = "|".join(sorted(_NUM_EXTENSO_DIAS_DOU3, key=len, reverse=True))
    m = re.search(
        rf"(?:consulta\s+p[uú]blica|contribui[çc][oõ]es)[^.;]{{0,90}}?\b(?:per[ií]odo\s+de|dura[çc][aã]o\s+de|prazo\s+de|[ée]\s+de)\s+"
        rf"(\d{{1,3}}|{nums})(?:\s*\([^)]*\))?\s+dias\s*,?\s+(?:contados?|a\s+contar)\s+(?:a\s+partir\s+)?d[ae]\s+(?:data\s+d[ae]\s+)?(?:sua\s+)?publica",
        texto, re.I,
    )
    pub = _parse_data_dou(data_edicao)
    if not m or not pub:
        return None
    n = m.group(1).lower()
    fim = pub + datetime.timedelta(days=int(n) if n.isdigit() else _NUM_EXTENSO_DIAS_DOU3[n])
    return fim + datetime.timedelta(days={5: 2, 6: 1}.get(fim.weekday(), 0))


def _extrair_prazo_dou3(txt_completo: str, data_edicao: str) -> Tuple[str, Optional[datetime.date], str]:
    """Prazo de contribuição; data anterior à publicação é erro do ato ou de leitura e vira 'ver ato'."""
    txt, dt, tipo = _extrair_prazo_bruto_dou3(txt_completo, data_edicao)
    pub = _parse_data_dou(data_edicao)
    if dt and pub and dt < pub:
        return "ver ato", None, "sem_data"
    return txt, dt, tipo


def _extrair_prazo_bruto_dou3(txt_completo: str, data_edicao: str) -> Tuple[str, Optional[datetime.date], str]:
    """
    Extrai o prazo usando as regras existentes (extrair_frase_literal_prazo_sombra +
    calcular_data_final_prazo_sombra) e datas explícitas escritas em frases de encerramento/período.
    Nunca inventa data: se não escrita nem calculável pelas regras existentes, retorna ('ver ato', None, 'sem_data').
    """
    texto = re.sub(r"\s+", " ", str(txt_completo or ""))
    # A seção da audiência traz a data-limite de INSCRIÇÃO, que não é o prazo de contribuição
    texto = re.split(r"\bIII\s*[-–.]\s*DA\s+AUDI[EÊ]NCIA", texto)[0]
    if not re.search(r"leia-se", texto, re.I):
        dt_dias = _prazo_dias_da_publicacao_dou3(texto, data_edicao)
        if dt_dias:
            return dt_dias.strftime("%d/%m/%Y"), dt_dias, "calculada"
    m_de_para = re.search(
        r"prorroga[^.;]{0,120}?\bde\s+\d{1,2}[ºo]?\s+de\s+[a-zç]+\s+de\s+\d{4}\s+para\s+(\d{1,2}[ºo]?\s+de\s+[a-zç]+\s+de\s+\d{4})", texto, re.I,
    )
    if m_de_para:
        dt_fim, tipo_p = calcular_data_final_prazo_sombra(m_de_para.group(1), data_edicao)
        if dt_fim is not None:
            return dt_fim.strftime("%d/%m/%Y"), dt_fim, tipo_p
    frase = extrair_frase_literal_prazo_sombra(texto)
    if frase and frase.strip().lower() != "ver ato":
        dt_fim, tipo_p = calcular_data_final_prazo_sombra(frase, data_edicao)
        if dt_fim is not None:
            return dt_fim.strftime("%d/%m/%Y"), dt_fim, tipo_p

    # Datas explícitas escritas em formato de encerramento/período (ex.: retificação "encerrando-se em 5 de fevereiro de 2027" ou ANEEL "Período para envio: DD/MM/AAAA a DD/MM/AAAA")
    m_per = re.search(
        r"per[ií]odo\s+(?:para\s+envio|de\s+contribui[çc][oõ]es?|de\s+recebimento)?\s*:?\s*"
        r"(?:de\s+)?\d{1,2}/\d{1,2}/\d{4}\s+(?:a|at[eé])\s+(\d{1,2}/\d{1,2}/\d{4})",
        texto,
        re.I,
    )
    if m_per:
        dt_fim, tipo_p = calcular_data_final_prazo_sombra(m_per.group(1), data_edicao)
        if dt_fim is not None:
            return dt_fim.strftime("%d/%m/%Y"), dt_fim, tipo_p

    # Em retificações ("onde se lê ... leia-se ..."), prioriza a parte posterior a "leia-se:"
    trecho_busca = texto
    m_leia = re.search(r"leia-se\s*:(.*)$", texto, re.I | re.S)
    if m_leia:
        trecho_busca = m_leia.group(1)

    m_enc = re.search(
        r"(?:encerrando-se\s+em\s+|encerra-se\s+em\s+|at[eé]\s+(?:o\s+dia\s+|as\s+\d{1,2}h\d{0,2}\s+do\s+dia\s+)?)"
        r"(\d{1,2}/\d{1,2}/\d{4}|\d{1,2}\s+de\s+[a-zçA-ZÇ]+\s+de\s+\d{4})",
        trecho_busca,
        re.I,
    )
    if m_enc:
        dt_fim, tipo_p = calcular_data_final_prazo_sombra(m_enc.group(1), data_edicao)
        if dt_fim is not None:
            return dt_fim.strftime("%d/%m/%Y"), dt_fim, tipo_p

    return "ver ato", None, "sem_data"


def _extrair_objeto_literal_dou3(titulo: str, txt_completo: str) -> str:
    txt = _sanitizar_texto_dou3(txt_completo)
    if not txt:
        return ""
    # Remove prefixo repetido do título no início do conteúdo
    tit_clean = _sanitizar_texto_dou3(titulo)
    if tit_clean and txt.lower().startswith(tit_clean.lower()):
        txt = txt[len(tit_clean):].strip(" -–:.")
    # "Assunto: ..." / "Objeto: ..." declarados no ato têm prioridade
    m_dec = re.search(r"\b(?:Assunto|Objeto)\s*:\s*(.{20,}?)(?=\s*(?:I\s*[-–.]\s*DOS\s+OBJETIVOS|Modalidade\s*:|ACESSO\s*:)|$)", txt, re.I)
    if m_dec:
        trecho = m_dec.group(1).strip()
        return trecho[:320].rstrip() + ("..." if len(trecho) > 320 else "")
    # Pula o preâmbulo legal: o trecho exibido começa no verbo do ato (texto continua literal)
    m_ato = re.search(
        r"\b(?:Submeter?\s+[àa]\s+consulta|Prorrogar\s+|Fica\s+aberta?\s+|Tornar?\s+p[uú]blic[oa]\s+|[Cc]omunica\s+(?:que|a\s+abertura)\s+|Realizar\s+|torna\s+p[uú]blica\s+a\s+|est[áa]\s+analisando\s+a\s+proposta|convida\s+|informa\s+que\b|decidiu\s+pela\s+prorroga)",
        txt[:1500],
    )
    if m_ato:
        txt = txt[m_ato.start():]
    return txt[:320].rstrip() + ("..." if len(txt) > 320 else "")


def executar_varredura_consultas_dou3(
    datas: Optional[List[str]] = None,
    caminho_config: Optional[Path] = None,
    data_referencia: Optional[datetime.date] = None,
    aplicar_validade: bool = True,
    somente_cache: bool = False,
) -> Dict[str, Any]:
    """
    Lê avisos de consulta pública, audiência pública e tomada de subsídios na Seção 3 (DO3)
    para os grupos ativos de `parametros_consultas_dou3.json`.
    - No dia a dia (datas=None), segue a regra de 3 dias úteis para trás (listar_datas_pendentes_dou).
    - Retificação, prorrogação e comunicado sobre consulta já listada atualizam o item existente.
    - Sem item de origem, entram marcados como tal e podem agregar comunicados/retificações seguintes.
    """
    grupos = carregar_parametros_consultas_dou3(caminho_config)
    hoje = data_referencia or datetime.date.today()

    if datas is None:
        datas = _listar_datas_consultas_dou3(hoje)
    else:
        datas = list(dict.fromkeys(datas))

    # Ordena cronologicamente (mais antiga -> mais recente) para vincular retificações/prorrogações/comunicados
    datas.sort(key=lambda ds: _parse_data_dou(ds) or datetime.date(1900, 1, 1))

    itens_por_chave: Dict[Tuple[str, str, str], Dict[str, Any]] = {}
    itens_ordem: List[Dict[str, Any]] = []
    descartados: List[Dict[str, Any]] = []
    descartados_por_motivo: Counter = Counter()
    falhas: List[Dict[str, str]] = []
    cancelados: List[Dict[str, Any]] = []
    termos_excluir = [t for g in grupos for t in (g.get("excluir_termos") or [])]

    def _registrar_descarte(data_ed: str, h: str, art_type: str, titulo: str, url: str, motivo: str):
        descartados_por_motivo[motivo] += 1
        descartados.append({
            "data_edicao": data_ed,
            "orgao": h,
            "tipo": art_type,
            "titulo": titulo,
            "url": url,
            "motivo": motivo,
        })

    for d in datas:
        if somente_cache:
            arq_cache = PASTA_CACHE_DOU / f"dou_{d}_do3.json"
            if not arq_cache.exists():
                continue
            try:
                raw_c = json.loads(arq_cache.read_text(encoding="utf-8"))
                if isinstance(raw_c, list):
                    res = {"sucesso": True, "itens": raw_c, "fonte": "leiturajornal"}
                elif isinstance(raw_c, dict):
                    res = raw_c
                else:
                    continue
            except Exception as exc:
                falhas.append({"data": d, "secao": "DO3", "erro": str(exc)})
                continue
        else:
            res = baixar_ou_carregar_indice_dou(d, "do3")

        if not res.get("sucesso"):
            falhas.append({"data": d, "secao": "DO3", "erro": res.get("erro") or "Falha ao ler DO3"})
            continue

        data_pub = _parse_data_dou(d)
        data_pub_br = data_pub.strftime("%d/%m/%Y") if data_pub else d.replace("-", "/")
        data_pub_iso = data_pub.isoformat() if data_pub else ""

        for it in (res.get("itens") or []):
            h = (it.get("hierarchyStr") or "").strip()
            art_type = (it.get("artType") or "").strip()
            titulo = (it.get("title") or "").strip()
            content = (it.get("content") or "").strip()
            txt_completo = (it.get("texto_integral") or content).strip()
            url_oficial = _obter_url_oficial_ato(it)

            # Título genérico (AVISO, COMUNICADO, PRORROGAÇÃO...): a consulta só aparece depois do preâmbulo
            generico = not re.search(r"\d", titulo) and re.match(r"\s*(?:aviso|comunicado|retifica|prorroga)", titulo, re.I)
            inicio_texto = txt_completo[:900 if generico else 450]
            bloco_gatilho = f"{art_type} {titulo} {inicio_texto}"

            # Verifica primeiro se o item tem gatilho de participação social ou exclusão conhecida
            tem_gatilho = bool(_RE_DOU3_GATILHO_PRINCIPAL.search(bloco_gatilho))
            if not tem_gatilho:
                continue

            # Regra B.3: exclusões absolutas (RFI, RFP, consulta ao mercado, pesquisa de preços, licitação, pregão, locação de imóvel)
            if _eh_compra_publica_dou3(f"{art_type} {titulo}", txt_completo[:900]):
                _registrar_descarte(d, h, art_type, titulo, url_oficial, "exclusao_mercado_licitacao_imovel")
                continue

            # Só divulga respostas de consulta já encerrada: nada em aberto para o leitor
            if re.search(r"respostas\s+[àa]s\s+contribui[çc][oõ]es", txt_completo[:900], re.I):
                _registrar_descarte(d, h, art_type, titulo, url_oficial, "respostas_de_consulta_encerrada")
                continue

            # Regra B.2: casa exclusivamente pelo órgão (hierarchyStr) nos grupos ativos da configuração
            grupo_nome, _ = _casar_grupo_orgao_dou3(h, grupos)
            if not grupo_nome:
                _registrar_descarte(d, h, art_type, titulo, url_oficial, "orgao_fora_grupos_ativos")
                continue

            if not url_oficial:
                _registrar_descarte(d, h, art_type, titulo, "", "sem_url_oficial")
                continue

            tipo_cons, num_cons = _extrair_tipo_e_numero_consulta_dou3(art_type, titulo, inicio_texto)
            orgao_chave = _chave_orgao_dou3(h)
            chave_item = (orgao_chave, _normalizar_texto_dou3(tipo_cons), num_cons) if num_cons else None
            if any(_normalizar_texto_dou3(t) in _normalizar_texto_dou3(txt_completo[:900]) for t in termos_excluir):
                _registrar_descarte(d, h, art_type, titulo, url_oficial, "termo_excluido_na_configuracao")
                continue
            # Consulta cancelada, suspensa ou revogada sai da lista de abertas
            if re.search(r"cancelamento|suspens[aã]o|revoga[çc][aã]o", titulo, re.I):
                if chave_item:
                    antigo = itens_por_chave.pop(chave_item, None)
                    if antigo is not None:
                        itens_ordem = [i for i in itens_ordem if i is not antigo]
                    cancelados.append({"orgao_chave": orgao_chave, "tipo": tipo_cons, "numero": num_cons, "url": url_oficial, "titulo": titulo, "data": data_pub_br})
                _registrar_descarte(d, h, art_type, titulo, url_oficial, "consulta_cancelada")
                continue
            tipo_seguimento = _identificar_seguimento_dou3(art_type, titulo, inicio_texto)
            prazo_txt, data_fim_dt, tipo_prazo = _extrair_prazo_dou3(txt_completo, d)

            # Regra B.4: retificação, prorrogação e comunicado atualizam item existente sem criar outro
            if tipo_seguimento:
                ato_rel = {
                    "tipo": tipo_seguimento,
                    "titulo": _sanitizar_texto_dou3(titulo),
                    "data_edicao": data_pub_br,
                    "data_edicao_iso": data_pub_iso,
                    "url": url_oficial,
                }
                if chave_item and chave_item in itens_por_chave:
                    existente = itens_por_chave[chave_item]
                    urls_rel = {a.get("url") for a in existente.get("atos_relacionados", [])}
                    if url_oficial not in urls_rel:
                        existente.setdefault("atos_relacionados", []).append(ato_rel)
                    if tipo_seguimento in ("retificação", "prorrogação") and data_fim_dt is not None:
                        existente["prazo_texto"] = prazo_txt
                        existente["data_fim_iso"] = data_fim_dt.isoformat()
                        existente["data_fim_br"] = data_fim_dt.strftime("%d/%m/%Y")
                        existente["tipo_prazo"] = tipo_prazo
                    continue

                # Sem item de origem: entra marcado como tal e fica indexado pela consulta referenciada
                tipo_numero = f"{tipo_cons} nº {num_cons}" if num_cons else _sanitizar_texto_dou3(titulo)
                novo_item = {
                    "id": f"DO3_{orgao_chave}_{num_cons.replace('/', '_') or _codigo_estavel(url_oficial)}",
                    "grupo": grupo_nome,
                    "orgao": _formatar_orgao_exibicao_dou3(h),
                    "orgao_hierarquia": h,
                    "orgao_chave": orgao_chave,
                    "tipo": tipo_cons,
                    "numero": num_cons,
                    "tipo_numero": tipo_numero,
                    "titulo": _sanitizar_texto_dou3(titulo),
                    "objeto_literal": _extrair_objeto_literal_dou3(titulo, txt_completo),
                    "prazo_texto": prazo_txt,
                    "data_fim_iso": data_fim_dt.isoformat() if data_fim_dt else "",
                    "data_fim_br": data_fim_dt.strftime("%d/%m/%Y") if data_fim_dt else "",
                    "tipo_prazo": tipo_prazo,
                    "data_publicacao_br": data_pub_br,
                    "data_publicacao_iso": data_pub_iso,
                    "data_edicao": d,
                    "url": url_oficial,
                    "sem_item_origem": True,
                    "marcacao_origem": f"{tipo_seguimento.capitalize()} (sem aviso de origem no período)",
                    "atos_relacionados": [ato_rel],
                }
                if chave_item:
                    itens_por_chave[chave_item] = novo_item
                itens_ordem.append(novo_item)
                continue

            # Aviso principal (consulta, audiência ou tomada de subsídios)
            if chave_item and chave_item in itens_por_chave:
                existente = itens_por_chave[chave_item]
                # Se já existia via comunicado/retificação sem origem, promove com o aviso principal
                if existente.get("sem_item_origem"):
                    existente["sem_item_origem"] = False
                    existente["marcacao_origem"] = ""
                    existente["titulo"] = _sanitizar_texto_dou3(titulo)
                    existente["objeto_literal"] = _extrair_objeto_literal_dou3(titulo, txt_completo)
                    existente["url"] = url_oficial
                    existente["data_publicacao_br"] = data_pub_br
                    existente["data_publicacao_iso"] = data_pub_iso
                    if not existente.get("data_fim_iso") and data_fim_dt is not None:
                        existente["prazo_texto"] = prazo_txt
                        existente["data_fim_iso"] = data_fim_dt.isoformat()
                        existente["data_fim_br"] = data_fim_dt.strftime("%d/%m/%Y")
                        existente["tipo_prazo"] = tipo_prazo
                continue

            tipo_numero = f"{tipo_cons} nº {num_cons}" if num_cons else _sanitizar_texto_dou3(titulo)
            novo_item = {
                "id": f"DO3_{orgao_chave}_{num_cons.replace('/', '_') or _codigo_estavel(url_oficial)}",
                "grupo": grupo_nome,
                "orgao": _formatar_orgao_exibicao_dou3(h),
                "orgao_hierarquia": h,
                "orgao_chave": orgao_chave,
                "tipo": tipo_cons,
                "numero": num_cons,
                "tipo_numero": tipo_numero,
                "titulo": _sanitizar_texto_dou3(titulo),
                "objeto_literal": _extrair_objeto_literal_dou3(titulo, txt_completo),
                "prazo_texto": prazo_txt,
                "data_fim_iso": data_fim_dt.isoformat() if data_fim_dt else "",
                "data_fim_br": data_fim_dt.strftime("%d/%m/%Y") if data_fim_dt else "",
                "tipo_prazo": tipo_prazo,
                "data_publicacao_br": data_pub_br,
                "data_publicacao_iso": data_pub_iso,
                "data_edicao": d,
                "url": url_oficial,
                "sem_item_origem": False,
                "marcacao_origem": "",
                "atos_relacionados": [],
            }
            if chave_item:
                itens_por_chave[chave_item] = novo_item
            itens_ordem.append(novo_item)

    # Regra B.8: validade (prazo vencido há mais de 72 h sai; sem prazo, sai 45 dias após publicação)
    itens_finais = []
    for item in itens_ordem:
        if aplicar_validade:
            dfim_iso = item.get("data_fim_iso") or ""
            dpub_iso = item.get("data_publicacao_iso") or ""
            if dfim_iso:
                dfim_dt = _parse_data_dou(dfim_iso)
                if dfim_dt and (dfim_dt - hoje).days < -3:
                    _registrar_descarte(
                        item.get("data_edicao", ""),
                        item.get("orgao_hierarquia", ""),
                        item.get("tipo", ""),
                        item.get("titulo", ""),
                        item.get("url", ""),
                        "prazo_vencido_mais_72h",
                    )
                    continue
            elif dpub_iso:
                dpub_dt = _parse_data_dou(dpub_iso)
                if dpub_dt and (hoje - dpub_dt).days > 45:
                    _registrar_descarte(
                        item.get("data_edicao", ""),
                        item.get("orgao_hierarquia", ""),
                        item.get("tipo", ""),
                        item.get("titulo", ""),
                        item.get("url", ""),
                        "sem_prazo_mais_45_dias",
                    )
                    continue
        itens_finais.append(item)

    # Ordena mais recentes primeiro para exibição
    itens_finais.sort(key=lambda x: x.get("data_publicacao_iso") or "", reverse=True)

    return {
        "itens": itens_finais,
        "descartados": descartados,
        "descartados_por_motivo": dict(descartados_por_motivo),
        "falhas": falhas,
        "cancelados": cancelados,
        "datas_varridas": datas,
    }


def _normalizar_url_dou3_dedup(url: str) -> str:
    # Endereço por página do jornal é compartilhado por vários atos: não identifica a consulta
    if not url or "pesquisa.in.gov.br" in url:
        return ""
    return url.strip().split("#", 1)[0].rstrip("/").lower()


def _siglas_titulo_dou3(titulo: str) -> List[str]:
    return [s.replace("-", "") for s in re.findall(r"\(([A-Z][A-Z-]{3,})\)", str(titulo or ""))]


def aplicar_prorrogacoes_dou3_na_aba1(removidos: List[Dict[str, Any]], dossies: List[Dict[str, Any]], hoje: datetime.date) -> int:
    """Cartão da Aba 1 com prazo antigo recebe a data nova publicada na Seção 3 e o link do ato."""
    por_id = {str(d.get("id") or ""): d for d in (dossies or [])}
    n = 0
    for r in removidos:
        av, d = r["aviso"], por_id.get(str(r["cartao_aba1_id"]))
        atos = [a for a in (av.get("atos_relacionados") or []) if a.get("tipo") in ("prorrogação", "retificação")]
        nova, atual = _parse_data_dou(av.get("data_fim_iso") or ""), _parse_data_dou((d or {}).get("data_fim_iso") or "")
        if not d or not atos or not nova or not atual or nova <= atual:
            continue
        dias = (nova - hoje).days
        d["data_fim_iso"], d["data_fim_br"], d["dias_restantes"] = nova.isoformat(), nova.strftime("%d/%m/%Y"), dias
        d["status_ciclo"] = "ENCERRADO_RECENTE" if dias < 0 else ("PRAZO_URGENTE" if dias <= 7 else "ABERTO")
        ato = atos[-1]
        d.setdefault("documentos", []).append({
            "rotulo": f"📜 {ato['tipo'].capitalize()} no DOU de {ato['data_edicao']}", "url": ato["url"], "categoria": "SEI",
        })
        print(f"   -> Prazo do cartão #{d.get('id')} atualizado pelo DOU de {ato['data_edicao']}: {atual:%d/%m/%Y} -> {nova:%d/%m/%Y}")
        n += 1
    return n


def _chave_orgao_cartao_aba1(cartao: Dict[str, Any]) -> str:
    texto = " ".join([
        str(cartao.get("orgao_sigla") or ""),
        str(cartao.get("orgao_informado") or ""),
        str(cartao.get("titulo") or ""),
        str(cartao.get("url") or ""),
    ])
    t_norm = _normalizar_texto_dou3(texto)
    for sigla in ("antaq", "anac", "antt", "dnit", "susep", "cnsp", "cvm", "cmn", "previc", "aneel", "anp", "anm", "appa"):
        if re.search(rf"\b{sigla}\b", t_norm):
            return sigla
    if "mercado de carbono" in t_norm or "semc" in t_norm or "pb-mrv" in t_norm or "pbce" in t_norm:
        return "semc"
    if "banco central" in t_norm or re.search(r"\bbcb\b", t_norm):
        return "bcb"
    if "portos e aeroportos" in t_norm:
        return "mpor"
    if "ministerio dos transportes" in t_norm:
        return "mt"
    return ""


def deduplicar_avisos_dou3_contra_aba1(
    avisos_dou3: List[Dict[str, Any]],
    dossies_aba1: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Regra B.7: remove avisos da Seção 3 que já têm cartão na Aba 1,
    casando por (órgão, tipo, número/ano) ou pelo mesmo link oficial.
    Retorna (mantidos, removidos).
    """
    urls_aba1 = {}
    chaves_aba1 = {}
    for d in (dossies_aba1 or []):
        pid = str(d.get("id") or "")
        tit_d = str(d.get("titulo") or "")
        for u_c in [d.get("url", ""), d.get("url_principal", "")] + [
            doc.get("url", "") for doc in (d.get("documentos") or [])
        ]:
            u_n = _normalizar_url_dou3_dedup(u_c)
            if u_n and u_n not in urls_aba1:
                urls_aba1[u_n] = (pid, tit_d)

        org_d = _chave_orgao_cartao_aba1(d)
        tipo_d, num_d = _extrair_tipo_e_numero_consulta_dou3(
            str(d.get("modalidade_exibicao") or d.get("tipo_catalogo") or ""),
            tit_d,
            str(d.get("objeto_normativo") or ""),
        )
        if org_d and num_d:
            chave = (org_d, _normalizar_texto_dou3(tipo_d), num_d)
            if chave not in chaves_aba1:
                chaves_aba1[chave] = (pid, tit_d)

    mantidos = []
    removidos = []
    for av in (avisos_dou3 or []):
        urls_av = [_normalizar_url_dou3_dedup(av.get("url", ""))] + [
            _normalizar_url_dou3_dedup(a.get("url", "")) for a in (av.get("atos_relacionados") or [])
        ]
        hit_url = next((urls_aba1[u] for u in urls_av if u and u in urls_aba1), None)
        chave_av = (
            av.get("orgao_chave") or _chave_orgao_dou3(av.get("orgao_hierarquia") or ""),
            _normalizar_texto_dou3(av.get("tipo") or ""),
            av.get("numero") or "",
        )
        hit_chave = chaves_aba1.get(chave_av) if chave_av[0] and chave_av[2] else None
        if not hit_chave and av.get("data_fim_iso"):
            texto_av = str(av.get("objeto_literal") or "").replace("-", "")
            for d in (dossies_aba1 or []):
                if (d.get("data_fim_iso") or "")[:10] == av["data_fim_iso"] and any(
                    re.search(rf"\b{s}\b", texto_av) for s in _siglas_titulo_dou3(d.get("titulo"))
                ):
                    hit_chave = (str(d.get("id") or ""), str(d.get("titulo") or ""))
                    break

        if hit_url:
            removidos.append({
                "aviso": av,
                "criterio": "mesmo_link",
                "cartao_aba1_id": hit_url[0],
                "cartao_aba1_titulo": hit_url[1],
            })
        elif hit_chave:
            removidos.append({
                "aviso": av,
                "criterio": "orgao_tipo_numero_ano",
                "cartao_aba1_id": hit_chave[0],
                "cartao_aba1_titulo": hit_chave[1],
            })
        else:
            mantidos.append(av)

    return mantidos, removidos


def executar_busca_retroativa_dou(
    data_inicio: str = "14-12-2026",
    data_fim: Optional[datetime.date] = None,
    secoes: Tuple[str, ...] = ("do1", "do3"),
    leitor_fn=None,
) -> Dict[str, Any]:
    """
    Regra B.9: busca retroativa de DO1 e DO3 para os dias úteis faltantes a partir de `data_inicio`
    até `data_fim` (padrão: hoje). Dias já em cache válido são pulados; dia sem edição ou com falha
    é registrado e não interrompe o processo.
    """
    dt_ini = _parse_data_dou(data_inicio)
    if dt_ini is None:
        raise ValueError(f"Data inicial inválida: {data_inicio!r}")
    dt_fim = data_fim or datetime.date.today()

    datas_verificadas = []
    lidos_ok = []
    ja_em_cache = []
    sem_edicao = []
    falhas = []

    cursor = dt_ini
    while cursor <= dt_fim:
        if cursor.weekday() < 5:
            d_str = cursor.strftime("%d-%m-%Y")
            datas_verificadas.append(d_str)
            for secao in secoes:
                sec_l = secao.lower()
                if leitor_fn is None and _cache_dou_valido(d_str, secao=sec_l):
                    ja_em_cache.append({"data": d_str, "secao": sec_l.upper()})
                    continue
                try:
                    res = (
                        leitor_fn(d_str, sec_l)
                        if leitor_fn is not None
                        else baixar_ou_carregar_indice_dou(d_str, sec_l)
                    )
                except Exception as exc:
                    falhas.append({
                        "data": d_str,
                        "secao": sec_l.upper(),
                        "erro": str(exc)[:240],
                    })
                    continue

                if not isinstance(res, dict):
                    falhas.append({
                        "data": d_str,
                        "secao": sec_l.upper(),
                        "erro": "Resposta inválida do leitor DOU",
                    })
                    continue

                itens = res.get("itens") or []
                if res.get("sucesso") and len(itens) > 0:
                    lidos_ok.append({
                        "data": d_str,
                        "secao": sec_l.upper(),
                        "itens": len(itens),
                        "fonte": res.get("fonte") or "",
                    })
                elif (res.get("sucesso") and len(itens) == 0) or res.get("tipo_falha") == "edicao_ausente":
                    sem_edicao.append({
                        "data": d_str,
                        "secao": sec_l.upper(),
                        "detalhe": res.get("erro") or "Sem edição ordinária",
                    })
                else:
                    falhas.append({
                        "data": d_str,
                        "secao": sec_l.upper(),
                        "erro": str(res.get("erro") or "Falha desconhecida")[:240],
                    })
        cursor += datetime.timedelta(days=1)

    return {
        "data_inicio": dt_ini.strftime("%d-%m-%Y"),
        "data_fim": dt_fim.strftime("%d-%m-%Y"),
        "secoes": [s.upper() for s in secoes],
        "datas_verificadas": datas_verificadas,
        "lidos_ok": lidos_ok,
        "ja_em_cache": ja_em_cache,
        "sem_edicao": sem_edicao,
        "falhas": falhas,
    }


if __name__ == "__main__":
    res = executar_coleta_e_filtragem()
    cands_sombra = executar_varredura_consultas_modo_sombra()
    arq_out = PASTA_CACHE_DOU / "resultado_consolidado_fase1.json"
    arq_out.write_text(json.dumps({
        "total_varridos": res["total_varridos"],
        "contagem_orgaos": dict(res["contagem_orgaos"]),
        "contagem_tipos": dict(res["contagem_tipos"]),
        "volume_por_dia": dict(res["volume_por_dia"]),
        "atos_aprovados": res["atos_aprovados"],
        "atos_descartados": res["atos_descartados"],
        "registros_reidi": res["registros_reidi"],
        "acordaos_antaq_avaliados": res["acordaos_antaq_avaliados"],
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Execução concluída. Aprovados: {len(res['atos_aprovados'])} | REIDI gravados: {len(res['registros_reidi'])} | Acórdãos ANTAQ: {len(res['acordaos_antaq_avaliados'])}")
    print(f"Resultado salvo em: {arq_out}")
