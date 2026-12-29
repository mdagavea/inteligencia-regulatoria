"""Monitor legislativo diário (Câmara dos Deputados e Senado Federal) para o Clipping e Boletim.

Fontes oficiais (dados abertos, sem IA):
- Câmara dos Deputados: https://dadosabertos.camara.leg.br/api/v2
- Senado Federal: https://legis.senado.leg.br/dadosabertos

Regras: Decisões 51, 55, 56, 62, 63 e 68 (Pacote A-057).
Conteúdo baixado de APIs e documentos oficiais é tratado estritamente como dado.
"""

from __future__ import annotations

import datetime
import io
import json
import os
import re
import time
import unicodedata
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from pathlib import Path
from typing import Any

import requests

CAMARA_API = "https://dadosabertos.camara.leg.br/api/v2"
SENADO_API = "https://legis.senado.leg.br/dadosabertos"
HEADERS_API = {
    "User-Agent": "DECON-MPOR-Clipping/1.0 (+https://mdagavea.github.io/inteligencia-regulatoria/)",
    "Accept": "application/json",
}

PASTA_CLIPPING = Path(__file__).resolve().parent
CAMINHO_TERMOS_PADRAO = PASTA_CLIPPING / "termos_legislativo.json"
CAMINHO_BASE_PADRAO = PASTA_CLIPPING / "dados_legislativo" / "monitor_legislativo.json"
CAMINHO_SEMENTES_FIXAS_PADRAO = PASTA_CLIPPING / "dados_legislativo" / "sementes_fixas.json"

# A-115 (Decisão 154): orçamento de tempo por casa (120 s Câmara + 120 s Senado + 30 s enriquecimento <= 270 s < 300 s da A-106)
TIMEOUT_CHAMADA_PADRAO_S = 15.0
TENTATIVAS_CHAMADA_PADRAO = 2
PAUSA_RETRY_BASE_S = 1.0
ORCAMENTO_CASA_PADRAO_S = 120.0
ORCAMENTO_ENRIQUECIMENTO_PADRAO_S = 30.0


class OrcamentoCasaExcedido(TimeoutError):
    """Levantada quando uma casa legislativa estoura seu orçamento de tempo."""


def _verificar_prazo(prazo_monotonic: float | None, contexto: str = "casa") -> float | None:
    """Retorna o tempo restante até o prazo ou levanta OrcamentoCasaExcedido se esgotado."""
    if prazo_monotonic is None:
        return None
    restante = prazo_monotonic - time.monotonic()
    if restante <= 0:
        raise OrcamentoCasaExcedido(f"tempo-limite do orçamento de {contexto} excedido")
    return restante


def _hora_brt() -> str:
    """Retorna a hora atual de Brasília no formato HH:MM."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%H:%M")
    except Exception:
        return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-3))).strftime("%H:%M")


def aviso_indisponivel(nomes: "list[str]") -> str:
    """Aviso curto ao leitor (Marcos, 29/12/2026): 'Senado indisponível' ou 'Senado e STF indisponíveis'."""
    unicos = list(dict.fromkeys(n for n in nomes if n))
    if not unicos:
        return ""
    if len(unicos) == 1:
        return f"{unicos[0]} indisponível"
    return f"{', '.join(unicos[:-1])} e {unicos[-1]} indisponíveis"


def normalizar_texto(texto: str) -> str:
    s = unicodedata.normalize("NFD", str(texto or "").lower())
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return " ".join(s.split())


def truncar_ementa(ementa: str, limite: int = 240) -> str:
    limpa = " ".join(str(ementa or "").split())
    if len(limpa) <= limite:
        return limpa
    corte = limpa[: limite - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (corte or limpa[: limite - 1]) + "…"


def carregar_termos(caminho: Path | None = None) -> dict[str, Any]:
    arq = Path(caminho) if caminho else CAMINHO_TERMOS_PADRAO
    return json.loads(arq.read_text(encoding="utf-8"))


def _casa_exato(texto_norm: str, termo_norm: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(termo_norm) + r"(?![a-z0-9])", texto_norm) is not None


def _casa_prefixo(texto_norm: str, prefixo_norm: str) -> bool:
    return re.search(r"(?<![a-z0-9])" + re.escape(prefixo_norm), texto_norm) is not None


def classificar_temas(
    ementa: str,
    indexacao: str = "",
    texto_integral: str = "",
    config: dict[str, Any] | None = None,
    sigla: str = "",
) -> dict[str, Any]:
    """Avalia se a proposição casa com algum tema configurado (regras diretas + contextuais + exclusões)."""
    cfg = config or carregar_termos()
    texto_bruto = " ".join(p for p in (ementa, indexacao, texto_integral) if p)
    t_norm = normalizar_texto(texto_bruto)
    if not t_norm:
        return {"casou": False, "temas": [], "termos": [], "motivo_descarte": "texto_vazio"}

    for excl in cfg.get("exclusoes_globais") or []:
        e_norm = normalizar_texto(excl)
        if e_norm and _casa_exato(t_norm, e_norm):
            return {
                "casou": False,
                "temas": [],
                "termos": [],
                "motivo_descarte": f"exclusao_global:{excl}",
            }

    if re.search(r"\bdenomin(?:a|ar)\b.{0,180}\b(?:passarela|rodovia|rodoviari|trecho|trevo|travessia|ponte|viaduto|aeroporto|porto|contorno|ferrovia)\b", t_norm):
        return {
            "casou": False,
            "temas": [],
            "termos": [],
            "motivo_descarte": "exclusao_global:denominacao_infra",
        }

    # Decisão 74 (corte 2): fora alterações do Código de Trânsito sem relação com concessão, rodovia concedida ou pedágio
    regras_ctb = cfg.get("regras_ctb") or {}
    gatilhos_ctb = regras_ctb.get("gatilhos") or []
    excecoes_ctb = regras_ctb.get("excecoes_concessao") or []
    if any(_casa_exato(t_norm, normalizar_texto(g)) for g in gatilhos_ctb):
        if not any(_casa_exato(t_norm, normalizar_texto(ex)) for ex in excecoes_ctb):
            return {
                "casou": False,
                "temas": [],
                "termos": [],
                "motivo_descarte": "exclusao_decisao74:ctb_sem_concessao",
            }

    temas: list[str] = []
    termos: list[str] = []

    for tema, spec in (cfg.get("temas_diretos") or {}).items():
        achou = False
        for termo in spec.get("exatos") or []:
            tn = normalizar_texto(termo)
            if tn and _casa_exato(t_norm, tn):
                achou = True
                termos.append(termo)
        for pref in spec.get("prefixos") or []:
            pn = normalizar_texto(pref)
            if pn and _casa_prefixo(t_norm, pn):
                achou = True
                termos.append(pref + "*")
        if achou and tema not in temas:
            temas.append(tema)

    bloqueios_contextuais: list[str] = []
    for regra in cfg.get("regras_contextuais") or []:
        tema = regra["tema"]
        gatilhos_hit = [g for g in (regra.get("gatilhos") or []) if _casa_exato(t_norm, normalizar_texto(g))]
        if not gatilhos_hit:
            continue
        excls_hit = [e for e in (regra.get("exclusoes") or []) if _casa_exato(t_norm, normalizar_texto(e))]
        if excls_hit:
            bloqueios_contextuais.append(f"exclusao_{tema}:{excls_hit[0]}")
            continue
        ctx_hit = [c for c in (regra.get("contextos") or []) if _casa_exato(t_norm, normalizar_texto(c))]
        if ctx_hit:
            if tema not in temas:
                temas.append(tema)
            termos.append(f"{gatilhos_hit[0]}+{ctx_hit[0]}")
        else:
            bloqueios_contextuais.append(f"sem_contexto_{tema}:{gatilhos_hit[0]}")

    # Regra específica da Decisão 68: PEC/PLP de obrigações pecuniárias em PPP / precatórios / contingenciamento
    if sigla.upper() in ("PEC", "PLP") and "ppp_garantias" not in temas:
        tem_ppp = any(
            _casa_exato(t_norm, normalizar_texto(x))
            for x in ("parceria publico-privada", "parceria publico privada", "ppp", "11.079", "obrigacoes pecuniarias")
        )
        tem_garantia_orc = any(
            _casa_exato(t_norm, normalizar_texto(x))
            for x in ("precatorio", "precatorios", "contingenciamento", "nao contingenciavel", "despesa obrigatoria", "fpe", "fpm")
        )
        if tem_ppp and tem_garantia_orc:
            temas.append("ppp_garantias")
            termos.append("decisao68:pec_plp_ppp_garantia")

    if temas:
        return {
            "casou": True,
            "temas": temas,
            "termos": list(dict.fromkeys(termos)),
            "motivo_descarte": "",
        }

    motivo = bloqueios_contextuais[0] if bloqueios_contextuais else "sem_termo"
    return {"casou": False, "temas": [], "termos": [], "motivo_descarte": motivo}


def _verificar_exclusao_operacional(texto: str, cfg: dict[str, Any]) -> str | None:
    """A-102 r2 (Decisão 134, R8): descarta proposição operacional/consumo/penal, salvo proteção de núcleo."""
    bloco = cfg.get("exclusoes_operacionais") or {}
    termos = bloco.get("termos") or []
    if not termos:
        return None
    t_norm = normalizar_texto(texto)
    if not t_norm:
        return None
    for prot in bloco.get("protecao_nucleo") or []:
        pn = normalizar_texto(prot)
        if pn and _casa_exato(t_norm, pn):
            return None
    for termo in termos:
        tn = normalizar_texto(termo)
        if tn and _casa_exato(t_norm, tn):
            return termo
    return None


def _eh_ministerio_alvo(texto: str, cfg: dict[str, Any]) -> bool:
    tn = normalizar_texto(texto)
    return any(_casa_exato(tn, normalizar_texto(m)) for m in (cfg.get("ministerios_alvo") or []))


def _eh_agencia_alvo(texto: str, cfg: dict[str, Any]) -> bool:
    tn = normalizar_texto(texto)
    return any(_casa_exato(tn, normalizar_texto(a)) for a in (cfg.get("agencias_alvo") or []))


def _eh_pedido_fiscalizacao(texto: str, sigla: str, cfg: dict[str, Any]) -> bool:
    """Identifica exclusivamente PFC ou pedidos de fiscalização/auditoria dirigidos ao TCU (art. 71 CF / art. 90 RISF)."""
    sig = sigla.upper()
    if sig == "PFC":
        return True
    if sig == "RIC":
        return False
    tn = normalizar_texto(texto)
    # Requerimento de informação dirigido a ministro (não ao TCU) não é pedido de fiscalização ao TCU
    if re.search(r"\b(?:requer|solicita)\b.{0,80}\b(?:informacoes|informacao)\b.{0,80}\bministr[oa]\b", tn) or re.search(
        r"\b(?:requer|solicita)\s+ao\s+(?:senhor|excelentissimo|ministro|ministerio)\b", tn
    ):
        return False
    if any(_casa_exato(tn, normalizar_texto(p)) for p in (cfg.get("padroes_fiscalizacao") or [])):
        return True
    return False


def _eh_requerimento_informacao(texto: str, sigla: str) -> bool:
    if sigla.upper() == "RIC":
        return True
    tn = normalizar_texto(texto)
    return bool(
        re.search(r"\b(?:requer|solicita)\b.{0,60}\binformac(?:ao|oes)\b", tn)
        or "requerimento de informacao" in tn
    )


def _extrair_ministerio_da_ementa(ementa: str) -> str:
    """Extrai o nome do ministério citado na ementa de requerimento de informação."""
    txt = " ".join(str(ementa or "").split())
    m = re.search(
        r"Ministr[oa]\s+de\s+Estado\s+(?:d[aeo]s?\s+)?([A-ZÁÉÍÓÚÂÊÔÃÕÇ][^,;.\n]{3,90}?)(?:\s+(?:acerca|sobre|informacoes|informações|para|visando|referente|quanto)|[,;.]|$)",
        txt,
    )
    if m:
        nome = m.group(1).strip(" ,;:-")
        return f"Ministério de {nome}" if not nome.lower().startswith(("do ", "da ", "dos ", "das ")) else f"Ministério {nome}"
    m2 = re.search(
        r"Minist[eé]rio\s+(?:d[aeo]s?\s+)?([A-ZÁÉÍÓÚÂÊÔÃÕÇ][^,;.\n]{3,90}?)(?:\s+(?:acerca|sobre|informacoes|informações|para|visando|referente|quanto)|[,;.]|$)",
        txt,
    )
    if m2:
        return f"Ministério {m2.group(1).strip(' ,;:-')}"
    return "outro Ministério"


def _comissao_audiencia_permitida(orgao: str, ident: str, cfg: dict[str, Any], temas: list[str] | None = None) -> bool:
    """Decisões 74, 75 e 76: comissões-alvo padrão (incl. CMO), prefixos (CMMPV/CPMI), por tema (CMMC) ou socioambientais."""
    alvos = {c.upper() for c in (cfg.get("comissoes_alvo_audiencia") or ["CVT", "CDE", "CME", "CFT", "CI", "CAE"])}
    alvos_ctx = {c.upper() for c in (cfg.get("comissoes_alvo_audiencia_com_contexto") or [])}
    prefixos = tuple(c.upper() for c in (cfg.get("comissoes_alvo_prefixos") or []))
    por_tema = {k.upper(): set(v or []) for k, v in (cfg.get("comissoes_alvo_por_tema") or {}).items()}
    temas_set = set(temas or [])

    org_u = str(orgao or "").strip().upper()
    m = re.search(r"-\s*([A-Z0-9 /.-]{2,24})\s*$", str(ident or "").strip().upper())
    sigla_ident = m.group(1).strip() if m else ""
    candidatos = [s for s in (org_u, sigla_ident) if s]

    for sig in candidatos:
        if sig in alvos or (sig.startswith("CMO ") or sig.startswith("CMO-")):
            if "CMO" in alvos or sig in alvos:
                return True
    for sig in candidatos:
        if any(sig == p or sig.startswith(p + " ") or sig.startswith(p + "-") or sig.startswith(p + "/") or (p == "CPMI" and sig.startswith("CPMI")) for p in prefixos):
            return bool(temas_set)
    for sig in candidatos:
        if sig in por_tema:
            return bool(temas_set & por_tema[sig])
    for sig in candidatos:
        if sig in alvos_ctx:
            return "licenciamento_comunidades" in temas_set
    return False


def _eh_ctb(texto: str, cfg: dict[str, Any]) -> bool:
    tn = normalizar_texto(texto)
    gatilhos = (cfg.get("regras_ctb") or {}).get("gatilhos") or []
    return any(_casa_exato(tn, normalizar_texto(g)) for g in gatilhos)


def _eh_audiencia_publica(texto: str) -> bool:
    tn = normalizar_texto(texto)
    return "audiencia publica" in tn or "audiencias publicas" in tn


def _eh_convocacao_ou_convite_ministro(texto: str, cfg: dict[str, Any]) -> bool:
    tn = normalizar_texto(texto)
    if not _eh_ministerio_alvo(tn, cfg):
        return False
    return any(k in tn for k in ("convoc", "convite", "convidar", "comparecimento", "informac"))


def _criar_sessao() -> requests.Session:
    s = requests.Session()
    s.headers.update(HEADERS_API)
    return s


def _get_json(
    sess: requests.Session,
    url: str,
    params: dict[str, Any] | None = None,
    tentativas: int = TENTATIVAS_CHAMADA_PADRAO,
    timeout: float = TIMEOUT_CHAMADA_PADRAO_S,
    prazo_monotonic: float | None = None,
) -> Any:
    ultimo_erro: Exception | None = None
    for k in range(tentativas):
        restante = _verificar_prazo(prazo_monotonic, "consulta")
        timeout_efetivo = min(float(timeout), restante) if restante is not None else float(timeout)
        try:
            resp = sess.get(url, params=params, timeout=timeout_efetivo)
            if resp.status_code in (429, 500, 502, 503, 504):
                ultimo_erro = RuntimeError(f"HTTP {resp.status_code}")
                if k < tentativas - 1:
                    pausa = PAUSA_RETRY_BASE_S * (k + 1)
                    if prazo_monotonic is not None and (prazo_monotonic - time.monotonic()) <= pausa:
                        raise OrcamentoCasaExcedido("tempo-limite do orçamento de consulta excedido")
                    time.sleep(pausa)
                    continue
                resp.raise_for_status()
            resp.raise_for_status()
            return resp.json()
        except OrcamentoCasaExcedido:
            raise
        except Exception as e:
            ultimo_erro = e
            if k < tentativas - 1:
                pausa = PAUSA_RETRY_BASE_S * (k + 1)
                if prazo_monotonic is not None and (prazo_monotonic - time.monotonic()) <= pausa:
                    raise OrcamentoCasaExcedido("tempo-limite do orçamento de consulta excedido") from e
                time.sleep(pausa)
    raise RuntimeError(f"Falha ao consultar {url}: {ultimo_erro}")


def extrair_texto_documento(
    sess: requests.Session,
    url: str,
    timeout: float = TIMEOUT_CHAMADA_PADRAO_S,
    tentativas: int = TENTATIVAS_CHAMADA_PADRAO,
    prazo_monotonic: float | None = None,
) -> tuple[str, bool]:
    """Baixa documento oficial (PDF ou HTML) e extrai texto puro como dado (sem executar conteúdo)."""
    if not url:
        return "", False
    for k in range(tentativas):
        restante = _verificar_prazo(prazo_monotonic, "documento")
        timeout_efetivo = min(float(timeout), restante) if restante is not None else float(timeout)
        try:
            resp = sess.get(url, headers={"User-Agent": HEADERS_API["User-Agent"]}, timeout=timeout_efetivo)
            if resp.status_code in (429, 502, 503, 504):
                if k < tentativas - 1:
                    pausa = PAUSA_RETRY_BASE_S * (k + 1)
                    if prazo_monotonic is not None and (prazo_monotonic - time.monotonic()) <= pausa:
                        raise OrcamentoCasaExcedido("tempo-limite do orçamento de documento excedido")
                    time.sleep(pausa)
                continue
            if resp.status_code != 200 or not resp.content:
                return "", False
            ct = (resp.headers.get("Content-Type") or "").lower()
            raw = resp.content
            if "pdf" in ct or raw[:5] == b"%PDF-":
                try:
                    from pypdf import PdfReader
                    reader = PdfReader(io.BytesIO(raw))
                    txt = "\n".join((p.extract_text() or "") for p in reader.pages)
                    return " ".join(txt.split()), bool(txt.strip())
                except Exception:
                    try:
                        import pymupdf
                        doc = pymupdf.open(stream=raw, filetype="pdf")
                        txt = "\n".join(page.get_text("text") for page in doc)
                        return " ".join(txt.split()), bool(txt.strip())
                    except Exception:
                        return "", False
            if "html" in ct or b"<html" in raw[:512].lower():
                try:
                    from bs4 import BeautifulSoup
                    soup = BeautifulSoup(raw, "html.parser")
                    return " ".join(soup.get_text(" ").split()), True
                except Exception:
                    return "", False
            return " ".join(raw.decode("utf-8", errors="ignore").split()), True
        except OrcamentoCasaExcedido:
            raise
        except Exception:
            if k < tentativas - 1:
                pausa = PAUSA_RETRY_BASE_S * (k + 1)
                if prazo_monotonic is not None and (prazo_monotonic - time.monotonic()) <= pausa:
                    raise OrcamentoCasaExcedido("tempo-limite do orçamento de documento excedido")
                time.sleep(pausa)
    return "", False


def _classificar_evento_camara(desc_tram: str, despacho: str) -> tuple[str, str] | None:
    """Retorna (categoria, rotulo_evento) se a tramitação da Câmara for relevante, ou None se rotina."""
    dn = normalizar_texto(desc_tram)
    pn = normalizar_texto(despacho)
    comb = f"{dn} {pn}"

    # 1. Parecer apresentado (prioritário; extrai conclusão)
    if "parecer do" in dn or "parecer proferido" in dn or "parecer da comissao" in dn or (
        "parecer" in pn and ("pela aprovacao" in pn or "pela rejeicao" in pn or "substitutivo" in pn or "pela inadequacao" in pn or "pela constitucionalidade" in pn)
    ):
        if "recebimento" in dn and "apresentacao do prl" in pn:
            # A Câmara registra Recebimento - Relator(a) 1 min antes de Parecer do(a) Relator(a)
            return ("parecer_recebimento", "Parecer apresentado")
        conclusoes = []
        if "substitutivo" in pn:
            conclusoes.append("com substitutivo")
        if "pela aprovacao" in pn or "aprovado" in pn:
            conclusoes.append("pela aprovação")
        elif "pela rejeicao" in pn or "rejeitado" in pn:
            conclusoes.append("pela rejeição")
        elif "inadequacao" in pn or "incompatibilidade" in pn:
            conclusoes.append("pela inadequação financeira")
        elif "constitucionalidade" in pn:
            conclusoes.append("pela constitucionalidade")
        elif "inconstitucionalidade" in pn:
            conclusoes.append("pela inconstitucionalidade")
        sufixo = f" ({', '.join(conclusoes)})" if conclusoes else ""
        return ("parecer", f"Parecer do relator{sufixo}")

    # 2. Designação de relator
    if "designacao de relator" in dn or "designado relator" in pn or "designada relatora" in pn:
        return ("relator", "Designação de relator")

    # 3. Inclusão em pauta / Ordem do Dia
    if "pauta" in comb or "ordem do dia" in comb:
        if any(k in comb for k in ("incluida na pauta", "incluido na pauta", "inclusao na pauta", "inclusao na ordem do dia", "incluida na ordem do dia", "constante da pauta", "pauta da")):
            m_dt = re.search(r"(\d{2}/\d{2}/\d{4})", despacho or "")
            suf = f" (reunião em {m_dt.group(1)})" if m_dt else ""
            return ("pauta", f"Inclusão em pauta{suf}")

    # 4. Votação / Aprovação / Rejeição em comissão ou plenário
    if any(k in dn for k in ("aprovacao", "rejeicao", "votacao", "deliberacao", "apreciacao")) or any(
        k in pn for k in ("aprovado o parecer", "aprovada a", "aprovado o projeto", "aprovado o requerimento", "rejeitado o", "rejeitada a")
    ):
        if "encaminhamento" not in dn and "recebimento" not in dn and "publicacao" not in dn:
            if "rejeic" in comb or "rejeitad" in comb:
                return ("votacao", "Rejeição em deliberação")
            if "aprovac" in comb or "aprovad" in comb:
                return ("votacao", "Aprovação em deliberação")
            return ("votacao", "Votação / deliberação")

    return None


def _classificar_evento_senado(descricao: str) -> tuple[str, str] | None:
    """Retorna (categoria, rotulo_evento) se o informe legislativo do Senado for relevante, ou None se rotina."""
    dn = normalizar_texto(descricao)
    if not dn:
        return None

    # 1. Aviso / inclusão em pauta
    if any(k in dn for k in ("constante da pauta", "incluida na pauta", "incluido na pauta", "incluida na ordem do dia", "inclusao em pauta")):
        m_dt = re.search(r"(\d{2}/\d{2}/\d{4})", descricao or "")
        suf = f" (reunião em {m_dt.group(1)})" if m_dt else ""
        return ("pauta", f"Aviso de pauta{suf}")

    # 2. Aprovação / Rejeição / Votação
    if any(k in dn for k in ("aprova o ", "aprova a ", "aprovado o ", "aprovada a ", "aprovacao do ", "aprovacao da ", "rejeita o ", "rejeita a ", "rejeitado o ", "rejeitada a ")):
        if "rejeit" in dn:
            return ("votacao", "Rejeição em deliberação")
        return ("votacao", "Aprovação em deliberação")

    # 3. Designação de relator
    if "designado relator" in dn or "designada relatora" in dn or "distribuido ao senador" in dn or "distribuida ao senador" in dn or "distribuido a senadora" in dn:
        return ("relator", "Designação de relator")

    # 4. Parecer / Relatório apresentado
    if ("relatorio" in dn or "parecer" in dn) and any(
        k in dn for k in ("apresenta", "favoravel", "contrario", "pela aprovacao", "pela rejeicao", "substitutivo", "proferido")
    ):
        conclusao = ""
        if "substitutivo" in dn:
            conclusao = " (com substitutivo)"
        elif "favoravel" in dn or "pela aprovacao" in dn:
            conclusao = " (favorável)"
        elif "contrario" in dn or "pela rejeicao" in dn:
            conclusao = " (contrário)"
        return ("parecer", f"Parecer apresentado{conclusao}")

    return None


def _listar_camara_paginado(
    sess: requests.Session,
    params: dict[str, Any],
    max_paginas: int = 25,
    prazo_monotonic: float | None = None,
) -> list[dict[str, Any]]:
    saida: list[dict[str, Any]] = []
    for pag in range(1, max_paginas + 1):
        _verificar_prazo(prazo_monotonic, "Câmara")
        p = dict(params)
        p.setdefault("itens", 100)
        p["pagina"] = pag
        r = _get_json(sess, f"{CAMARA_API}/proposicoes", params=p, prazo_monotonic=prazo_monotonic)
        dados = r.get("dados") if isinstance(r, dict) else []
        if not isinstance(dados, list):
            raise RuntimeError("Resposta inesperada da API da Câmara (campo 'dados' ausente ou inválido)")
        saida.extend(dados)
        if len(dados) < int(p["itens"]):
            break
    return saida


def _coletar_camara(
    sess: requests.Session,
    data_inicio: str,
    data_fim: str,
    cfg: dict[str, Any],
    ids_semente: set[str],
    ids_acompanhamento: set[str],
    descartados: Counter,
    prazo_monotonic: float | None = None,
) -> dict[str, list[dict[str, Any]]]:
    novas: list[dict[str, Any]] = []
    tramitacao: list[dict[str, Any]] = []
    requerimentos: list[dict[str, Any]] = []
    tipos_novas = ",".join(cfg.get("tipos_novas_proposicoes") or ["PL", "PLP", "PEC", "MPV", "PDL"])
    tipos_req = ",".join(cfg.get("tipos_requerimentos_camara") or ["RIC", "REQ", "PFC"])

    # (a) Novas proposições apresentadas na janela
    lista_novas = _listar_camara_paginado(
        sess,
        {
            "siglaTipo": tipos_novas,
            "dataApresentacaoInicio": data_inicio,
            "dataApresentacaoFim": data_fim,
            "ordem": "ASC",
            "ordenarPor": "id",
        },
        prazo_monotonic=prazo_monotonic,
    )
    for p in lista_novas:
        _verificar_prazo(prazo_monotonic, "Câmara")
        ementa = " ".join(str(p.get("ementa") or "").split())
        sigla = str(p.get("siglaTipo") or "")
        pid = str(p["id"])
        termo_op = _verificar_exclusao_operacional(ementa, cfg)
        if termo_op:
            descartados[f"camara_novas:exclusao_operacional:{termo_op}"] += 1
            continue
        res = classificar_temas(ementa, config=cfg, sigla=sigla)
        # Se mencionou CTB na ementa sem concessão/pedágio, confere indexação oficial (ex.: PL 6117/2026)
        det_cache = None
        if not res["casou"] and res["motivo_descarte"] == "exclusao_decisao74:ctb_sem_concessao":
            try:
                det_cache = _get_json(sess, f"{CAMARA_API}/proposicoes/{pid}", prazo_monotonic=prazo_monotonic).get("dados") or {}
                kw = str(det_cache.get("keywords") or "")
                res = classificar_temas(ementa, indexacao=kw, config=cfg, sigla=sigla)
            except OrcamentoCasaExcedido:
                raise
            except Exception:
                pass
        if not res["casou"]:
            descartados[f"camara_novas:{res['motivo_descarte']}"] += 1
            continue
        # Busca data exata de apresentação no detalhe quando a janela tem >1 dia
        dt_ap = data_inicio
        if det_cache:
            dt_ap = str(det_cache.get("dataApresentacao") or data_inicio)[:10]
        elif data_inicio != data_fim:
            try:
                det = _get_json(sess, f"{CAMARA_API}/proposicoes/{pid}", prazo_monotonic=prazo_monotonic).get("dados") or {}
                dt_ap = str(det.get("dataApresentacao") or data_inicio)[:10]
            except OrcamentoCasaExcedido:
                raise
            except Exception:
                dt_ap = data_inicio
        novas.append({
            "bloco": "novas",
            "casa": "Câmara",
            "id": pid,
            "sigla": sigla,
            "numero": int(p.get("numero") or 0),
            "ano": int(p.get("ano") or 0),
            "identificacao": f"{sigla} {p.get('numero')}/{p.get('ano')}",
            "ementa": ementa,
            "evento": "Proposição apresentada",
            "data_evento": dt_ap,
            "orgao": "Plenário / Mesa",
            "temas": res["temas"],
            "termos_casados": res["termos"],
            "url": f"https://www.camara.leg.br/propostas-legislativas/{pid}",
        })

    # (c)/(d) Requerimentos (RIC, REQ, PFC) apresentados na janela
    lista_req = _listar_camara_paginado(
        sess,
        {
            "siglaTipo": tipos_req,
            "dataApresentacaoInicio": data_inicio,
            "dataApresentacaoFim": data_fim,
            "ordem": "ASC",
            "ordenarPor": "id",
        },
        prazo_monotonic=prazo_monotonic,
    )
    for p in lista_req:
        _verificar_prazo(prazo_monotonic, "Câmara")
        ementa = " ".join(str(p.get("ementa") or "").split())
        sigla = str(p.get("siglaTipo") or "")
        pid = str(p["id"])
        ident = f"{sigla} {p.get('numero')}/{p.get('ano')}"
        eh_fisc = _eh_pedido_fiscalizacao(ementa, sigla, cfg)
        eh_min = _eh_ministerio_alvo(ementa, cfg)
        eh_aud = _eh_audiencia_publica(ementa)
        eh_ric = _eh_requerimento_informacao(ementa, sigla)

        if not (eh_fisc or eh_min or eh_aud or eh_ric):
            descartados["camara_req:fora_escopo_req"] += 1
            continue

        texto_integral = ""
        texto_integral_lido = False
        keywords = ""
        dt_ap = data_inicio
        orgao_req = "Mesa Diretora"

        if eh_fisc or eh_aud or data_inicio != data_fim:
            try:
                det = _get_json(sess, f"{CAMARA_API}/proposicoes/{pid}", prazo_monotonic=prazo_monotonic).get("dados") or {}
                dt_ap = str(det.get("dataApresentacao") or data_inicio)[:10]
                keywords = str(det.get("keywords") or "")
                st = det.get("statusProposicao") or {}
                orgao_req = st.get("siglaOrgao") or orgao_req
                if eh_fisc and det.get("urlInteiroTeor"):
                    texto_integral, texto_integral_lido = extrair_texto_documento(
                        sess, det["urlInteiroTeor"], prazo_monotonic=prazo_monotonic
                    )
            except OrcamentoCasaExcedido:
                raise
            except Exception:
                pass

        res = classificar_temas(ementa, indexacao=keywords, texto_integral=texto_integral, config=cfg, sigla=sigla)

        if eh_fisc:
            if not res["casou"]:
                descartados[f"camara_fisc:{res['motivo_descarte']}"] += 1
                continue
            rotulo = "Proposta de Fiscalização e Controle (PFC)" if sigla == "PFC" else "Pedido de fiscalização ao TCU"
            temas_final = res["temas"]
        elif eh_min:
            if sigla == "RIC" or eh_ric:
                rotulo = "Requerimento de informação (MPor/MT)"
            elif _eh_convocacao_ou_convite_ministro(ementa, cfg):
                rotulo = "Convocação / convite (MPor/MT)"
            else:
                rotulo = "Requerimento dirigido ao MPor/MT"
            temas_final = res["temas"] or ["mpor_mt"]
        elif eh_aud:
            # Decisões 74 e 75: audiência pública só das comissões-alvo (ou socioambientais com tema+contexto)
            if not _comissao_audiencia_permitida(orgao_req, ident, cfg, temas=res["temas"]):
                descartados[f"camara_aud:comissao_fora_alvo:{orgao_req}"] += 1
                continue
            if not res["casou"]:
                descartados[f"camara_aud:{res['motivo_descarte']}"] += 1
                continue
            rotulo = "Requerimento de audiência pública"
            temas_final = res["temas"]
        else:
            # Requerimento de informação a outro ministério: só entra com tema e rótulo correto
            if not res["casou"]:
                descartados[f"camara_ric_outro_min:{res['motivo_descarte']}"] += 1
                continue
            nome_min = _extrair_ministerio_da_ementa(ementa)
            rotulo = f"Requerimento de informação ({nome_min})"
            temas_final = res["temas"]

        requerimentos.append({
            "bloco": "requerimentos",
            "casa": "Câmara",
            "id": pid,
            "sigla": sigla,
            "numero": int(p.get("numero") or 0),
            "ano": int(p.get("ano") or 0),
            "identificacao": ident,
            "ementa": ementa,
            "evento": rotulo,
            "data_evento": dt_ap,
            "orgao": orgao_req,
            "temas": temas_final,
            "termos_casados": res["termos"],
            "texto_integral_lido": texto_integral_lido,
            "url": f"https://www.camara.leg.br/propostas-legislativas/{pid}",
        })

    # (b) Tramitação na janela (proposições com movimentação entre data_inicio e data_fim)
    lista_mov = _listar_camara_paginado(
        sess,
        {
            "siglaTipo": tipos_novas + ",PFC",
            "dataInicio": data_inicio,
            "dataFim": data_fim,
            "ordem": "ASC",
            "ordenarPor": "id",
        },
        prazo_monotonic=prazo_monotonic,
    )
    candidatos_tram: list[tuple[dict[str, Any], list[str], list[str], bool]] = []
    for p in lista_mov:
        pid = str(p["id"])
        ementa = " ".join(str(p.get("ementa") or "").split())
        sigla = str(p.get("siglaTipo") or "")
        na_semente = pid in ids_semente
        na_lista = pid in ids_acompanhamento
        if sigla != "PFC":
            termo_op = _verificar_exclusao_operacional(ementa, cfg)
            if termo_op:
                descartados[f"camara_tram_tema:exclusao_operacional:{termo_op}"] += 1
                continue
        res = classificar_temas(ementa, config=cfg, sigla=sigla)
        # Item 3.5 + A-102 r2: exclusões valem para tramitação; exceção só para a semente conferida
        if na_semente:
            candidatos_tram.append((p, res["temas"] or ["lista_acompanhamento"], res["termos"], True))
        elif res["casou"] or sigla == "PFC":
            candidatos_tram.append((p, res["temas"], res["termos"], na_lista))
        elif na_lista and not res["motivo_descarte"].startswith((
            "exclusao_global:",
            "exclusao_decisao74:",
            "exclusao_operacional:",
            "exclusao_licenciamento_comunidades:",
            "exclusao_seguros:",
            "exclusao_saneamento_cidades:",
            # Decisao 137 (17/12/2026): 'sem_contexto_saneamento_cidades:' NAO bloqueia a lista de
            # acompanhamento, para nao perder o PLP 321/2026 (ementa oficial so de residuos solidos).
            "exclusao_ativos_virtuais_tokenizacao:",
            "sem_contexto_ativos_virtuais_tokenizacao:",
        )):
            candidatos_tram.append((p, ["lista_acompanhamento"], [], True))
        else:
            descartados[f"camara_tram_tema:{res['motivo_descarte']}"] += 1

    def _inspecionar_tram_camara(cand):
        p, temas_c, termos_c, na_lista = cand
        pid = str(p["id"])
        sigla = str(p.get("siglaTipo") or "")
        ementa = " ".join(str(p.get("ementa") or "").split())
        try:
            r = _get_json(
                sess,
                f"{CAMARA_API}/proposicoes/{pid}/tramitacoes",
                params={"dataInicio": data_inicio, "dataFim": data_fim},
                prazo_monotonic=prazo_monotonic,
            )
            trams = r.get("dados") if isinstance(r, dict) else []
        except OrcamentoCasaExcedido:
            raise
        except Exception:
            return [], Counter({"camara_tram_erro": 1})

        # Se for PFC sem tema na ementa, tenta texto integral
        if sigla == "PFC" and not temas_c:
            try:
                det = _get_json(sess, f"{CAMARA_API}/proposicoes/{pid}", prazo_monotonic=prazo_monotonic).get("dados") or {}
                txt_int, _ = extrair_texto_documento(sess, det.get("urlInteiroTeor") or "", prazo_monotonic=prazo_monotonic)
                res_int = classificar_temas(ementa, indexacao=str(det.get("keywords") or ""), texto_integral=txt_int, config=cfg, sigla=sigla)
                if not res_int["casou"]:
                    return [], Counter({"camara_pfc_tram:sem_tema": 1})
                temas_c = res_int["temas"]
                termos_c = res_int["termos"]
            except OrcamentoCasaExcedido:
                raise
            except Exception:
                return [], Counter({"camara_pfc_tram:erro": 1})

        loc_desc = Counter()
        por_chave: dict[tuple[str, str, str], dict[str, Any]] = {}
        for t in trams:
            dt_t = str(t.get("dataHora") or "")[:10]
            if not (data_inicio <= dt_t <= data_fim):
                continue
            ev = _classificar_evento_camara(str(t.get("descricaoTramitacao") or ""), str(t.get("despacho") or ""))
            if not ev:
                loc_desc["camara_tram:despacho_rotina"] += 1
                continue
            cat, rotulo = ev
            org = str(t.get("siglaOrgao") or "Plenário")
            cat_dedup = "parecer" if cat in ("parecer", "parecer_recebimento") else cat
            chave = (dt_t, org, cat_dedup)
            # Prefere 'parecer' (com conclusão) sobre 'parecer_recebimento'
            if chave in por_chave and cat == "parecer_recebimento":
                continue
            por_chave[chave] = {
                "bloco": "requerimentos" if sigla == "PFC" else "tramitacao",
                "casa": "Câmara",
                "id": pid,
                "sigla": sigla,
                "numero": int(p.get("numero") or 0),
                "ano": int(p.get("ano") or 0),
                "identificacao": f"{sigla} {p.get('numero')}/{p.get('ano')}",
                "ementa": ementa,
                "evento": rotulo,
                "despacho_resumo": truncar_ementa(str(t.get("despacho") or ""), 200),
                "data_evento": dt_t,
                "orgao": org,
                "temas": temas_c,
                "termos_casados": termos_c,
                "na_lista_acompanhamento": na_lista,
                "url": f"https://www.camara.leg.br/propostas-legislativas/{pid}",
            }
        return list(por_chave.values()), loc_desc

    ex = ThreadPoolExecutor(max_workers=6)
    futs = [ex.submit(_inspecionar_tram_camara, cand) for cand in candidatos_tram]
    estourou_prazo = False
    try:
        restante = _verificar_prazo(prazo_monotonic, "Câmara") if futs else None
        for fut in as_completed(futs, timeout=restante):
            itens_ev, c_desc = fut.result()
            descartados.update(c_desc)
            for it in itens_ev:
                if it["bloco"] == "requerimentos":
                    requerimentos.append(it)
                else:
                    tramitacao.append(it)
            _verificar_prazo(prazo_monotonic, "Câmara")
    except (FuturesTimeoutError, OrcamentoCasaExcedido) as e:
        estourou_prazo = True
        raise OrcamentoCasaExcedido("tempo-limite do orçamento de Câmara excedido") from e
    finally:
        ex.shutdown(wait=not estourou_prazo, cancel_futures=estourou_prazo)

    return {"novas": novas, "tramitacao": tramitacao, "requerimentos": requerimentos}


def _parse_identificacao_senado(ident: str, sigla_fallback: str = "") -> tuple[str, int, int]:
    m = re.match(r"^\s*([A-Z.]+)\s+(\d+)/(\d{4})", str(ident or "").strip())
    if m:
        return m.group(1), int(m.group(2)), int(m.group(3))
    return sigla_fallback, 0, 0


def _coletar_senado(
    sess: requests.Session,
    data_inicio: str,
    data_fim: str,
    cfg: dict[str, Any],
    ids_semente: set[str],
    ids_acompanhamento: set[str],
    descartados: Counter,
    prazo_monotonic: float | None = None,
) -> dict[str, list[dict[str, Any]]]:
    novas: list[dict[str, Any]] = []
    tramitacao: list[dict[str, Any]] = []
    requerimentos: list[dict[str, Any]] = []
    tipos_novas = set(cfg.get("tipos_novas_proposicoes") or ["PL", "PLP", "PEC", "MPV", "PDL"])
    tipos_req = set(cfg.get("tipos_requerimentos_senado") or ["REQ", "RQS"])

    # (a) Proposições e requerimentos novos apresentados na janela
    _verificar_prazo(prazo_monotonic, "Senado")
    lista_ap = _get_json(
        sess,
        f"{SENADO_API}/processo",
        params={"dataInicioApresentacao": data_inicio, "dataFimApresentacao": data_fim},
        prazo_monotonic=prazo_monotonic,
    )
    if not isinstance(lista_ap, list):
        raise RuntimeError("Resposta inesperada do Senado em /processo (dataInicioApresentacao)")

    req_novos_ids: set[str] = set()
    for p in lista_ap:
        ident = str(p.get("identificacao") or "")
        sigla, num, ano = _parse_identificacao_senado(ident)
        ementa = " ".join(str(p.get("ementa") or "").split())
        pid = str(p.get("id") or "")
        cod = str(p.get("codigoMateria") or "")
        dt_ap = str(p.get("dataApresentacao") or data_inicio)[:10]
        org_ap = str(p.get("enteIdentificador") or "Senado Federal")
        url_of = f"https://www25.senado.leg.br/web/atividade/materias/-/materia/{cod}" if cod else "https://www25.senado.leg.br/web/atividade/materias"

        if sigla in tipos_novas:
            termo_op = _verificar_exclusao_operacional(ementa, cfg)
            if termo_op:
                descartados[f"senado_novas:exclusao_operacional:{termo_op}"] += 1
                continue
            res = classificar_temas(ementa, config=cfg, sigla=sigla)
            if not res["casou"]:
                descartados[f"senado_novas:{res['motivo_descarte']}"] += 1
                continue
            novas.append({
                "bloco": "novas",
                "casa": "Senado",
                "id": pid,
                "codigo_materia": cod,
                "sigla": sigla,
                "numero": num,
                "ano": ano,
                "identificacao": ident,
                "ementa": ementa,
                "evento": "Proposição apresentada",
                "data_evento": dt_ap,
                "orgao": org_ap,
                "temas": res["temas"],
                "termos_casados": res["termos"],
                "url": url_of,
            })
        elif sigla in tipos_req:
            eh_fisc = _eh_pedido_fiscalizacao(ementa, sigla, cfg)
            eh_min = _eh_ministerio_alvo(ementa, cfg)
            eh_aud = _eh_audiencia_publica(ementa)
            eh_ric = _eh_requerimento_informacao(ementa, sigla)
            if not (eh_fisc or eh_min or eh_aud or eh_ric):
                descartados["senado_req_novo:fora_escopo_req"] += 1
                continue
            texto_integral = ""
            texto_integral_lido = False
            indexacao = ""
            if eh_fisc:
                try:
                    det = _get_json(sess, f"{SENADO_API}/processo/{pid}", prazo_monotonic=prazo_monotonic)
                    doc = det.get("documento") or {}
                    indexacao = str(doc.get("indexacao") or "")
                    if doc.get("url"):
                        texto_integral, texto_integral_lido = extrair_texto_documento(
                            sess, doc["url"], prazo_monotonic=prazo_monotonic
                        )
                except OrcamentoCasaExcedido:
                    raise
                except Exception:
                    pass
            res = classificar_temas(ementa, indexacao=indexacao, texto_integral=texto_integral, config=cfg, sigla=sigla)
            if eh_fisc:
                if not res["casou"]:
                    descartados[f"senado_fisc_novo:{res['motivo_descarte']}"] += 1
                    continue
                rotulo = "Pedido de fiscalização ao TCU"
                temas_f = res["temas"]
            elif eh_min:
                rotulo = "Requerimento de informação (MPor/MT)" if eh_ric else "Requerimento dirigido ao MPor/MT"
                temas_f = res["temas"] or ["mpor_mt"]
            elif eh_aud:
                if not _comissao_audiencia_permitida(org_ap, ident, cfg, temas=res["temas"]):
                    descartados[f"senado_aud_novo:comissao_fora_alvo:{org_ap}"] += 1
                    continue
                if not res["casou"]:
                    descartados[f"senado_aud_novo:{res['motivo_descarte']}"] += 1
                    continue
                rotulo = "Requerimento de audiência pública"
                temas_f = res["temas"]
            else:
                if not res["casou"]:
                    descartados[f"senado_rqs_outro_min:{res['motivo_descarte']}"] += 1
                    continue
                nome_min = _extrair_ministerio_da_ementa(ementa)
                rotulo = f"Requerimento de informação ({nome_min})"
                temas_f = res["temas"]
            req_novos_ids.add(pid)
            requerimentos.append({
                "bloco": "requerimentos",
                "casa": "Senado",
                "id": pid,
                "codigo_materia": cod,
                "sigla": sigla,
                "numero": num,
                "ano": ano,
                "identificacao": ident,
                "ementa": ementa,
                "evento": rotulo,
                "data_evento": dt_ap,
                "orgao": org_ap,
                "temas": temas_f,
                "termos_casados": res["termos"],
                "texto_integral_lido": texto_integral_lido,
                "url": url_of,
            })

    # (b)/(d)/(e) Tramitação, pauta e pedidos de fiscalização no Senado (consulta por sigla com numdias)
    hoje = datetime.date.today()
    dt_ini_obj = datetime.date.fromisoformat(data_inicio)
    numdias = max(2, min(15, (hoje - dt_ini_obj).days + 2))
    siglas_consulta = list(tipos_novas) + list(tipos_req)

    candidatos_sen: dict[str, dict[str, Any]] = {}
    for sigla_q in sorted(siglas_consulta):
        _verificar_prazo(prazo_monotonic, "Senado")
        lista_s = _get_json(
            sess,
            f"{SENADO_API}/processo",
            params={"numdias": numdias, "sigla": sigla_q},
            prazo_monotonic=prazo_monotonic,
        )
        if not isinstance(lista_s, list):
            continue
        for p in lista_s:
            pid = str(p.get("id") or "")
            if not pid or pid in candidatos_sen:
                continue
            ult = str(p.get("dataUltimaAtualizacao") or p.get("dataSituacaoAtual") or "")[:10]
            if ult and ult < data_inicio:
                continue
            ementa = " ".join(str(p.get("ementa") or "").split())
            na_semente = pid in ids_semente
            na_lista = pid in ids_acompanhamento
            eh_req = sigla_q in tipos_req
            if eh_req:
                if (
                    na_semente
                    or _eh_pedido_fiscalizacao(ementa, sigla_q, cfg)
                    or _eh_ministerio_alvo(ementa, cfg)
                    or _eh_audiencia_publica(ementa)
                    or _eh_requerimento_informacao(ementa, sigla_q)
                    or ("fiscaliz" in normalizar_texto(ementa) and "seguro" in normalizar_texto(ementa))
                ):
                    candidatos_sen[pid] = p
                else:
                    descartados["senado_req_mov:fora_escopo_req"] += 1
            else:
                termo_op = _verificar_exclusao_operacional(ementa, cfg)
                if termo_op:
                    descartados[f"senado_tram_tema:exclusao_operacional:{termo_op}"] += 1
                    continue
                res = classificar_temas(ementa, config=cfg, sigla=sigla_q)
                if na_semente or res["casou"]:
                    candidatos_sen[pid] = p
                elif na_lista and not res["motivo_descarte"].startswith(("exclusao_global:", "exclusao_decisao74:")):
                    candidatos_sen[pid] = p
                else:
                    descartados[f"senado_tram_tema:{res['motivo_descarte']}"] += 1

    def _inspecionar_processo_senado(p_resumo: dict[str, Any]):
        pid = str(p_resumo["id"])
        ident = str(p_resumo.get("identificacao") or "")
        sigla, num, ano = _parse_identificacao_senado(ident)
        na_semente = pid in ids_semente
        na_lista = pid in ids_acompanhamento
        try:
            det = _get_json(sess, f"{SENADO_API}/processo/{pid}", prazo_monotonic=prazo_monotonic)
        except OrcamentoCasaExcedido:
            raise
        except Exception:
            return [], Counter({"senado_detalhe_erro": 1})

        conteudo = det.get("conteudo") or {}
        doc = det.get("documento") or {}
        ementa = " ".join(str(conteudo.get("ementa") or p_resumo.get("ementa") or "").split())
        indexacao = str(doc.get("indexacao") or "")
        cod = str(det.get("codigoMateria") or p_resumo.get("codigoMateria") or "")
        url_of = f"https://www25.senado.leg.br/web/atividade/materias/-/materia/{cod}" if cod else "https://www25.senado.leg.br/web/atividade/materias"

        # Coleta informes legislativos relevantes na janela [data_inicio, data_fim]
        eventos_brutos: list[tuple[str, str, str, str, str]] = []
        loc_desc = Counter()
        for aut in det.get("autuacoes") or []:
            for inf in aut.get("informesLegislativos") or []:
                dt_inf = str(inf.get("data") or "")[:10]
                if not (data_inicio <= dt_inf <= data_fim):
                    continue
                desc_inf = str(inf.get("descricao") or "")
                ev = _classificar_evento_senado(desc_inf)
                if not ev:
                    loc_desc["senado_tram:despacho_rotina"] += 1
                    continue
                col = inf.get("colegiado") or {}
                org = col.get("sigla") or det.get("siglaEnteIdentificador") or "Senado"
                eventos_brutos.append((dt_inf, org, ev[0], ev[1], desc_inf))

        if not eventos_brutos:
            return [], loc_desc

        eh_req = sigla in tipos_req
        eh_fisc = _eh_pedido_fiscalizacao(f"{ementa} {indexacao}", sigla, cfg)
        eh_min = _eh_ministerio_alvo(f"{ementa} {indexacao}", cfg)
        eh_aud = _eh_audiencia_publica(f"{ementa} {indexacao}")
        eh_ric = _eh_requerimento_informacao(ementa, sigla)

        texto_integral = ""
        texto_integral_lido = False
        if eh_req and eh_fisc and doc.get("url"):
            texto_integral, texto_integral_lido = extrair_texto_documento(
                sess, doc["url"], prazo_monotonic=prazo_monotonic
            )

        res = classificar_temas(ementa, indexacao=indexacao, texto_integral=texto_integral, config=cfg, sigla=sigla)

        if eh_req:
            if eh_fisc:
                if not (res["casou"] or na_semente):
                    loc_desc[f"senado_fisc_mov:{res['motivo_descarte']}"] += 1
                    return [], loc_desc
                temas_f = res["temas"] or ["lista_acompanhamento"]
                sufixo_req = " (pedido ao TCU)"
            elif eh_min:
                temas_f = res["temas"] or ["mpor_mt"]
                sufixo_req = " (MPor/MT)"
            elif eh_aud:
                org_aud = eventos_brutos[0][1]
                if not _comissao_audiencia_permitida(org_aud, ident, cfg, temas=res["temas"]):
                    loc_desc[f"senado_aud_mov:comissao_fora_alvo:{org_aud}"] += 1
                    return [], loc_desc
                if not (res["casou"] or na_semente):
                    loc_desc[f"senado_aud_mov:{res['motivo_descarte']}"] += 1
                    return [], loc_desc
                temas_f = res["temas"] or ["lista_acompanhamento"]
                sufixo_req = " (audiência pública)"
            elif eh_ric:
                if not (res["casou"] or na_semente):
                    loc_desc[f"senado_rqs_outro_min:{res['motivo_descarte']}"] += 1
                    return [], loc_desc
                temas_f = res["temas"] or ["lista_acompanhamento"]
                nome_min = _extrair_ministerio_da_ementa(ementa)
                sufixo_req = f" — Requerimento de informação ({nome_min})"
            else:
                if not na_semente:
                    return [], loc_desc
                temas_f = ["lista_acompanhamento"]
                sufixo_req = ""
            bloco_dest = "requerimentos"
        else:
            termo_op = _verificar_exclusao_operacional(ementa, cfg)
            if termo_op:
                loc_desc[f"senado_tram_final:exclusao_operacional:{termo_op}"] += 1
                return [], loc_desc
            if not (res["casou"] or na_semente):
                loc_desc[f"senado_tram_final:{res['motivo_descarte']}"] += 1
                return [], loc_desc
            temas_f = res["temas"] or ["lista_acompanhamento"]
            bloco_dest = "tramitacao"
            sufixo_req = ""

        vistos: set[tuple[str, str, str]] = set()
        itens_out: list[dict[str, Any]] = []
        for dt_inf, org, cat, rotulo, desc_inf in eventos_brutos:
            ch = (dt_inf, org, cat)
            if ch in vistos:
                continue
            vistos.add(ch)
            ev_texto = f"{rotulo}{sufixo_req}" if (eh_req and sufixo_req) else rotulo
            itens_out.append({
                "bloco": bloco_dest,
                "casa": "Senado",
                "id": pid,
                "codigo_materia": cod,
                "sigla": sigla,
                "numero": num,
                "ano": ano,
                "identificacao": ident,
                "ementa": ementa,
                "evento": ev_texto,
                "despacho_resumo": truncar_ementa(desc_inf, 200),
                "data_evento": dt_inf,
                "orgao": org,
                "temas": temas_f,
                "termos_casados": res["termos"],
                "na_lista_acompanhamento": na_lista,
                "texto_integral_lido": texto_integral_lido,
                "url": url_of,
            })
        return itens_out, loc_desc

    ex = ThreadPoolExecutor(max_workers=6)
    futs = [ex.submit(_inspecionar_processo_senado, p_res) for p_res in candidatos_sen.values()]
    estourou_prazo = False
    try:
        restante = _verificar_prazo(prazo_monotonic, "Senado") if futs else None
        for fut in as_completed(futs, timeout=restante):
            itens_ev, c_desc = fut.result()
            descartados.update(c_desc)
            for it in itens_ev:
                if it["bloco"] == "requerimentos":
                    requerimentos.append(it)
                else:
                    tramitacao.append(it)
            _verificar_prazo(prazo_monotonic, "Senado")
    except (FuturesTimeoutError, OrcamentoCasaExcedido) as e:
        estourou_prazo = True
        raise OrcamentoCasaExcedido("tempo-limite do orçamento de Senado excedido") from e
    finally:
        ex.shutdown(wait=not estourou_prazo, cancel_futures=estourou_prazo)

    return {"novas": novas, "tramitacao": tramitacao, "requerimentos": requerimentos}


def carregar_sementes_fixas(caminho: Path | None = None) -> list[dict[str, Any]]:
    """Carrega a lista versionada de sementes fixas (Decisão 154 / A-115)."""
    arq = Path(caminho) if caminho else CAMINHO_SEMENTES_FIXAS_PADRAO
    if not arq.exists():
        return []
    try:
        dados = json.loads(arq.read_text(encoding="utf-8"))
    except Exception:
        return []
    if isinstance(dados, dict):
        itens = dados.get("sementes") or []
    elif isinstance(dados, list):
        itens = dados
    else:
        return []
    return [it for it in itens if isinstance(it, dict)]


def _incorporar_sementes_fixas(base: dict[str, Any], sementes: list[dict[str, Any]]) -> int:
    """Incorpora sementes fixas à lista_acompanhamento com origem_inclusao='decisao_marcos' e semente_conferida=True."""
    lista = base.setdefault("lista_acompanhamento", {})
    incorporadas = 0
    for s in sementes:
        casa = str(s.get("casa") or "").strip()
        pid = str(s.get("id") or "").strip()
        if not casa or not pid:
            continue
        chave = f"{casa}:{pid}"
        if chave not in lista:
            lista[chave] = {
                "casa": casa,
                "id": pid,
                "sigla": str(s.get("sigla") or ""),
                "numero": int(s.get("numero") or 0),
                "ano": int(s.get("ano") or 0),
                "identificacao": str(s.get("identificacao") or ""),
                "ementa": str(s.get("ementa") or ""),
                "data_apresentacao": str(s.get("data_apresentacao") or ""),
                "situacao_conferencia": str(s.get("decisao") or "semente_fixa"),
                "origem_inclusao": "decisao_marcos",
                "semente_conferida": True,
                "data_inclusao": str(s.get("data_inclusao") or ""),
                "ultima_coleta": "",
                "ultimo_evento_coletado": "",
                "ultima_verificacao": "",
                "url": str(s.get("url") or ""),
                "motivo_semente": str(s.get("motivo") or ""),
                "decisao": str(s.get("decisao") or ""),
            }
            incorporadas += 1
        else:
            lista[chave]["semente_conferida"] = True
            lista[chave]["origem_inclusao"] = "decisao_marcos"
            if s.get("motivo"):
                lista[chave].setdefault("motivo_semente", str(s.get("motivo")))
            if s.get("decisao"):
                lista[chave].setdefault("decisao", str(s.get("decisao")))
    return incorporadas


def carregar_base_legislativo(caminho: Path | None = None) -> dict[str, Any]:
    arq = Path(caminho) if caminho else CAMINHO_BASE_PADRAO
    if arq.exists():
        try:
            return json.loads(arq.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "versao_esquema": "1.0",
        "ultima_coleta": "",
        "fontes": {"camara": CAMARA_API, "senado": SENADO_API},
        "lista_acompanhamento": {},
        "eventos": [],
    }


def salvar_base_legislativo(base: dict[str, Any], caminho: Path | None = None) -> Path:
    arq = Path(caminho) if caminho else CAMINHO_BASE_PADRAO
    arq.parent.mkdir(parents=True, exist_ok=True)
    arq.write_text(json.dumps(base, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return arq


def _atualizar_base_com_coleta(base: dict[str, Any], resultado: dict[str, Any]) -> None:
    agora = resultado["data_coleta"]
    base["ultima_coleta"] = agora
    lista = base.setdefault("lista_acompanhamento", {})
    eventos = base.setdefault("eventos", [])
    chaves_existentes = {e.get("chave_evento") for e in eventos if isinstance(e, dict)}

    # A-115 (Decisão 154): grava ultima_verificacao apenas para projetos das casas consultadas com sucesso
    status_fontes = resultado.get("status_fontes") or {}
    casas_ok: set[str] = set()
    if (status_fontes.get("camara") or {}).get("ok"):
        casas_ok.add("Câmara")
    if (status_fontes.get("senado") or {}).get("ok"):
        casas_ok.add("Senado")

    for item in lista.values():
        if not isinstance(item, dict):
            continue
        if item.get("casa") in casas_ok:
            item["ultima_verificacao"] = agora
            if "ultimo_evento_coletado" not in item:
                item["ultimo_evento_coletado"] = item.get("ultima_coleta", "")

    for bloco in ("tramitacao", "novas", "requerimentos"):
        for it in resultado.get(bloco) or []:
            chave_prop = f"{it['casa']}:{it['id']}"
            if chave_prop not in lista:
                novo_item = {
                    "casa": it["casa"],
                    "id": str(it["id"]),
                    "sigla": it.get("sigla", ""),
                    "numero": it.get("numero", 0),
                    "ano": it.get("ano", 0),
                    "identificacao": it.get("identificacao", ""),
                    "ementa": it.get("ementa", ""),
                    "temas": it.get("temas") or [],
                    "origem_inclusao": f"coleta_{bloco}",
                    "data_inclusao": it.get("data_evento", ""),
                    "ultima_coleta": agora,
                    "ultimo_evento_coletado": agora,
                    "url": it.get("url", ""),
                }
                if it["casa"] in casas_ok:
                    novo_item["ultima_verificacao"] = agora
                lista[chave_prop] = novo_item
            else:
                lista[chave_prop]["ultima_coleta"] = agora
                lista[chave_prop]["ultimo_evento_coletado"] = agora
                if it["casa"] in casas_ok:
                    lista[chave_prop]["ultima_verificacao"] = agora

            chave_ev = f"{bloco}|{it['casa']}|{it['id']}|{it.get('data_evento')}|{it.get('orgao')}|{it.get('evento')}"
            if chave_ev not in chaves_existentes:
                chaves_existentes.add(chave_ev)
                eventos.append({
                    "chave_evento": chave_ev,
                    "bloco": bloco,
                    "casa": it["casa"],
                    "id": str(it["id"]),
                    "identificacao": it.get("identificacao", ""),
                    "sigla": it.get("sigla", ""),
                    "numero": it.get("numero", 0),
                    "ano": it.get("ano", 0),
                    "ementa": it.get("ementa", ""),
                    "evento": it.get("evento", ""),
                    "data_evento": it.get("data_evento", ""),
                    "orgao": it.get("orgao", ""),
                    "temas": it.get("temas") or [],
                    "url": it.get("url", ""),
                    "data_coleta": agora,
                })


def calcular_janela_padrao(data_ref: datetime.date | None = None) -> tuple[str, str]:
    """Na segunda-feira cobre sexta a domingo; nos demais dias cobre a véspera."""
    ref = data_ref or datetime.date.today()
    if ref.weekday() == 0:
        ini = ref - datetime.timedelta(days=3)
        fim = ref - datetime.timedelta(days=1)
    else:
        ini = ref - datetime.timedelta(days=1)
        fim = ref - datetime.timedelta(days=1)
    return ini.isoformat(), fim.isoformat()


def _formatar_janela_br(data_inicio: str, data_fim: str) -> str:
    d1 = datetime.date.fromisoformat(data_inicio).strftime("%d/%m/%Y")
    d2 = datetime.date.fromisoformat(data_fim).strftime("%d/%m/%Y")
    return d1 if d1 == d2 else f"{d1[:5]} a {d2}"


def _avaliar_fronteira_requerimento_decisao123(
    ementa: str,
    sigla: str,
    ev_n: str,
    eh_min: bool,
    eh_ag: bool,
    cfg: dict[str, Any],
) -> tuple[bool, str] | None:
    """
    A-102 r2 (Decisão 123): trata os dois casos de fronteira de requerimentos:
      1) Requerimento ao MT cujo assunto seja trânsito/veículos sai, salvo exceções de concessão/pedágio.
      2) Requerimento de informação a outro ministério sobre porto, aeroporto, terminal portuário ou hidrovia entra.
    Retorna (entra, categoria_fora) se a regra de fronteira se aplicar, ou None para seguir o fluxo padrão.
    """
    tn = normalizar_texto(ementa)

    # Caso 2: requerimento ao MT sobre trânsito/veículos (sem MPOR, sem agência-alvo, sem concessão/pedágio)
    if eh_min and not eh_ag:
        eh_mt = any(
            _casa_exato(tn, x)
            for x in ("ministerio dos transportes", "ministro dos transportes", "ministro de estado dos transportes")
        )
        eh_mpor = any(
            _casa_exato(tn, x)
            for x in (
                "portos e aeroportos",
                "ministro de estado de portos e aeroportos",
                "ministro de portos e aeroportos",
                "ministerio de portos e aeroportos",
            )
        )
        if eh_mt and not eh_mpor:
            excecoes_conc = (cfg.get("regras_ctb") or {}).get("excecoes_concessao") or []
            tem_conc = any(_casa_exato(tn, normalizar_texto(ex)) for ex in excecoes_conc)
            termos_tr = cfg.get("requerimentos_mt_transito") or []
            if not tem_conc and any(_casa_exato(tn, normalizar_texto(t)) for t in termos_tr):
                return False, "de trânsito/veículos ao MT"

    # Caso 1: requerimento de informação a outro ministério sobre porto, aeroporto, terminal portuário ou hidrovia
    if not eh_min and not eh_ag and (_eh_requerimento_informacao(ementa, sigla) or "requerimento de informacao" in ev_n):
        termos_setor = (
            "porto", "portos", "aeroporto", "aeroportos",
            "terminal portuario", "terminais portuarios",
            "hidrovia", "hidrovias",
        )
        if any(_casa_exato(tn, t) for t in termos_setor):
            if _casa_exato(tn, "porto seguro") and not any(
                _casa_exato(tn, t) for t in ("aeroporto", "aeroportos", "terminal portuario", "terminais portuarios", "hidrovia", "hidrovias", "porto organizado")
            ):
                return None
            return True, ""

    return None


def _classificar_requerimento_exibicao(item: dict[str, Any], cfg: dict[str, Any]) -> tuple[bool, str]:
    """
    A-102 (Decisões 121 e 123): define se um requerimento entra na exibição ou vira contagem.
    Entram:
      1) pedido de fiscalização/auditoria ao TCU ou PFC (já filtrados por tema na coleta);
      2) requerimento dirigido ao MPOR, ao MT (exceto trânsito/veículos sem concessão/pedágio) ou às agências do setor (ANTT, ANTAQ, ANAC),
         incluindo audiência pública que convide ministro ou dirigente desses órgãos;
      3) requerimento de informação a outro ministério sobre porto, aeroporto, terminal portuário ou hidrovia.
    Os demais saem da lista e viram contagem por categoria.
    """
    ementa = str(item.get("ementa") or "")
    sigla = str(item.get("sigla") or "")
    evento = str(item.get("evento") or "")
    ev_n = normalizar_texto(evento)

    eh_fisc = (
        _eh_pedido_fiscalizacao(ementa, sigla, cfg)
        or sigla.upper() == "PFC"
        or "pedido ao tcu" in ev_n
        or "fiscalizacao ao tcu" in ev_n
        or "proposta de fiscalizacao e controle" in ev_n
    )
    if eh_fisc:
        return True, ""

    eh_min = _eh_ministerio_alvo(ementa, cfg)
    eh_ag = _eh_agencia_alvo(ementa, cfg)

    fronteira = _avaliar_fronteira_requerimento_decisao123(ementa, sigla, ev_n, eh_min, eh_ag, cfg)
    if fronteira is not None:
        return fronteira

    if eh_min or eh_ag:
        return True, ""

    if _eh_audiencia_publica(ementa) or "audiencia publica" in ev_n:
        return False, "de audiência pública"
    if _eh_requerimento_informacao(ementa, sigla) or "requerimento de informacao" in ev_n:
        return False, "de informação a outros ministérios"
    return False, "outros requerimentos"


def _escolher_texto_oficial(
    ementa: str,
    ementa_detalhada: str = "",
    explicacao_ementa: str = "",
) -> tuple[str, str]:
    """
    Escolhe o texto oficial mais completo (sem IA):
      1) ementaDetalhada (Câmara), quando existir e não for apenas 'Altera a Lei nº ...' mais curta que a ementa;
      2) explicacaoEmenta (Senado), quando existir;
      3) ementa original.
    Retorna (texto_escolhido, fonte).
    """
    em = " ".join(str(ementa or "").split())
    det = " ".join(str(ementa_detalhada or "").split())
    exp = " ".join(str(explicacao_ementa or "").split())

    if det and det.lower() != em.lower():
        eh_so_altera_lei = bool(re.match(r"^altera\s+a\s+lei\s+n[ºo°]?\b", det, re.I)) and len(det) <= len(em)
        if not eh_so_altera_lei:
            return det, "ementaDetalhada"
    if exp and exp.lower() != em.lower():
        return exp, "explicacaoEmenta"
    return em, "ementa"


def _enriquecer_campos_oficiais_exibicao(
    sess: requests.Session | None,
    grupos: list[dict[str, Any]],
    pausa_seg: float = 1.0,
    cache_oficiais: dict[tuple[str, str], dict[str, Any]] | None = None,
    prazo_monotonic: float | None = None,
) -> dict[str, Any]:
    """
    Consulta os campos oficiais (Câmara: ementaDetalhada/keywords; Senado: conteudo.explicacaoEmenta)
    apenas para as proposições que entram em exibição, sem mutar tramitacao/novas/requerimentos.
    """
    stats = {"chamadas_camara": 0, "chamadas_senado": 0, "com_ementa_detalhada": 0, "com_explicacao_senado": 0, "erros": 0}
    cache_local: dict[tuple[str, str], dict[str, Any]] = dict(cache_oficiais or {})
    erros_consec = {"Câmara": 0, "Senado": 0}
    ultima_chamada = {"Câmara": 0.0, "Senado": 0.0}
    orcamento_esgotado = False

    for g in grupos:
        casa = str(g.get("casa") or "")
        pid = str(g.get("id") or "")
        chave = (casa, pid)
        em = str(g.get("ementa") or "")
        det_info = cache_local.get(chave)

        if det_info is None and not orcamento_esgotado and sess is not None and pid and erros_consec.get(casa, 0) < 3:
            if prazo_monotonic is not None and time.monotonic() >= prazo_monotonic:
                orcamento_esgotado = True
            else:
                agora = time.time()
                espera = pausa_seg - (agora - ultima_chamada.get(casa, 0.0))
                if ultima_chamada.get(casa, 0.0) > 0 and espera > 0:
                    if prazo_monotonic is not None and (prazo_monotonic - time.monotonic()) <= espera:
                        orcamento_esgotado = True
                    else:
                        time.sleep(espera)
            if not orcamento_esgotado:
                try:
                    if casa == "Câmara":
                        stats["chamadas_camara"] += 1
                        ultima_chamada["Câmara"] = time.time()
                        r = _get_json(
                            sess,
                            f"{CAMARA_API}/proposicoes/{pid}",
                            tentativas=TENTATIVAS_CHAMADA_PADRAO,
                            timeout=TIMEOUT_CHAMADA_PADRAO_S,
                            prazo_monotonic=prazo_monotonic,
                        )
                        dados = (r.get("dados") if isinstance(r, dict) else None) or {}
                        if str(dados.get("id") or "") == pid:
                            erros_consec["Câmara"] = 0
                            det_info = {
                                "ementaDetalhada": " ".join(str(dados.get("ementaDetalhada") or "").split()),
                                "keywords": " ".join(str(dados.get("keywords") or "").split()),
                                "explicacaoEmenta": "",
                            }
                            cache_local[chave] = det_info
                    elif casa == "Senado":
                        stats["chamadas_senado"] += 1
                        ultima_chamada["Senado"] = time.time()
                        dp = _get_json(
                            sess,
                            f"{SENADO_API}/processo/{pid}",
                            tentativas=TENTATIVAS_CHAMADA_PADRAO,
                            timeout=TIMEOUT_CHAMADA_PADRAO_S,
                            prazo_monotonic=prazo_monotonic,
                        )
                        if isinstance(dp, dict) and str(dp.get("id") or "") == pid:
                            erros_consec["Senado"] = 0
                            conteudo = dp.get("conteudo") or {}
                            doc = dp.get("documento") or {}
                            det_info = {
                                "ementaDetalhada": "",
                                "keywords": " ".join(str(doc.get("indexacao") or "").split()),
                                "explicacaoEmenta": " ".join(str(conteudo.get("explicacaoEmenta") or "").split()),
                            }
                            cache_local[chave] = det_info
                except OrcamentoCasaExcedido:
                    orcamento_esgotado = True
                except Exception:
                    stats["erros"] += 1
                    erros_consec[casa] = erros_consec.get(casa, 0) + 1

        em_det = (det_info or {}).get("ementaDetalhada") or ""
        exp_sen = (det_info or {}).get("explicacaoEmenta") or ""
        kw = (det_info or {}).get("keywords") or ""
        texto_of, fonte_of = _escolher_texto_oficial(em, em_det, exp_sen)

        if fonte_of == "ementaDetalhada":
            stats["com_ementa_detalhada"] += 1
        elif fonte_of == "explicacaoEmenta":
            stats["com_explicacao_senado"] += 1

        g["texto_oficial"] = texto_of
        g["fonte_texto_oficial"] = fonte_of
        if em_det:
            g["ementa_detalhada"] = em_det
        if exp_sen:
            g["explicacao_ementa"] = exp_sen
        if kw:
            g["keywords"] = kw

    return stats


def _agrupar_lista_por_proposicao(itens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Agrupa eventos da mesma proposição (casa + identificação) em uma única linha,
    mostrando o último passo do período e resumindo os anteriores em 'anteriores_resumo'.
    """
    por_chave: dict[tuple[str, str], list[dict[str, Any]]] = {}
    ordem_chaves: list[tuple[str, str]] = []
    for it in itens:
        chave = (str(it.get("casa") or ""), str(it.get("identificacao") or ""))
        if chave not in por_chave:
            por_chave[chave] = []
            ordem_chaves.append(chave)
        por_chave[chave].append(it)

    grupos: list[dict[str, Any]] = []
    for chave in ordem_chaves:
        evs = por_chave[chave]
        # Ordena do mais antigo para o mais recente; na mesma data, 'novas' (Proposição apresentada) vem antes de tramitação
        evs_ord = sorted(
            evs,
            key=lambda x: (
                str(x.get("data_evento") or ""),
                0 if x.get("bloco") == "novas" else 1,
                str(x.get("evento") or ""),
            ),
        )
        ultimo = evs_ord[-1]
        anteriores_partes: list[str] = []
        vistos_ant: set[str] = set()
        for ant in reversed(evs_ord[:-1]):
            ev_a = str(ant.get("evento") or "").strip()
            org_a = str(ant.get("orgao") or "").strip()
            rot = f"{ev_a} ({org_a})" if (org_a and org_a != ultimo.get("orgao")) else ev_a
            if rot and rot not in vistos_ant:
                vistos_ant.add(rot)
                anteriores_partes.append(rot)

        temas_unidos: list[str] = []
        for e in evs_ord:
            for t in e.get("temas") or []:
                if t not in temas_unidos:
                    temas_unidos.append(t)

        grupos.append({
            "casa": ultimo.get("casa", ""),
            "id": str(ultimo.get("id") or ""),
            "sigla": ultimo.get("sigla", ""),
            "numero": ultimo.get("numero", 0),
            "ano": ultimo.get("ano", 0),
            "identificacao": ultimo.get("identificacao", ""),
            "ementa": ultimo.get("ementa", ""),
            "texto_oficial": ultimo.get("ementa", ""),
            "fonte_texto_oficial": "ementa",
            "evento": ultimo.get("evento", ""),
            "data_evento": ultimo.get("data_evento", ""),
            "orgao": ultimo.get("orgao", ""),
            "anteriores_resumo": ", ".join(anteriores_partes),
            "eventos_agrupados": len(evs_ord),
            "bloco_origem": "novas" if all(e.get("bloco") == "novas" for e in evs_ord) else ultimo.get("bloco", "tramitacao"),
            "temas": temas_unidos,
            "url": ultimo.get("url", ""),
        })

    grupos.sort(
        key=lambda x: (str(x.get("data_evento") or ""), str(x.get("casa") or ""), str(x.get("identificacao") or "")),
        reverse=True,
    )
    return grupos


def agrupar_congresso_para_exibicao(
    tramitacao: list[dict[str, Any]],
    novas: list[dict[str, Any]],
    requerimentos: list[dict[str, Any]],
    cfg: dict[str, Any],
    sess: requests.Session | None = None,
    enriquecer_oficiais: bool = True,
    pausa_seg: float = 1.0,
    cache_oficiais: dict[tuple[str, str], dict[str, Any]] | None = None,
    prazo_monotonic: float | None = None,
) -> dict[str, Any]:
    """
    A-102: monta a visão agrupada e filtrada para exibição (painel e e-mail) sem alterar
    as listas brutas tramitacao, novas e requerimentos que alimentam a base do Boletim.
    """
    proposicoes = _agrupar_lista_por_proposicao(list(tramitacao) + list(novas))

    reqs_dentro_raw: list[dict[str, Any]] = []
    reqs_fora_itens: list[dict[str, Any]] = []
    contagem_fora: Counter = Counter()
    for it in requerimentos:
        entra, cat_fora = _classificar_requerimento_exibicao(it, cfg)
        if entra:
            reqs_dentro_raw.append(it)
        else:
            contagem_fora[cat_fora] += 1
            reqs_fora_itens.append({
                "casa": it.get("casa", ""),
                "id": str(it.get("id") or ""),
                "identificacao": it.get("identificacao", ""),
                "evento": it.get("evento", ""),
                "orgao": it.get("orgao", ""),
                "data_evento": it.get("data_evento", ""),
                "ementa": it.get("ementa", ""),
                "categoria_fora": cat_fora,
            })

    requerimentos_exibidos = _agrupar_lista_por_proposicao(reqs_dentro_raw)

    stats_oficiais = {"chamadas_camara": 0, "chamadas_senado": 0, "com_ementa_detalhada": 0, "com_explicacao_senado": 0, "erros": 0}
    if enriquecer_oficiais:
        stats_oficiais = _enriquecer_campos_oficiais_exibicao(
            sess,
            proposicoes + requerimentos_exibidos,
            pausa_seg=pausa_seg,
            cache_oficiais=cache_oficiais,
            prazo_monotonic=prazo_monotonic,
        )

    total_fora = sum(contagem_fora.values())
    partes_fora = [f"{qtd} {cat}" for cat, qtd in contagem_fora.most_common()]
    if total_fora == 1:
        texto_fora = f"Outro 1 requerimento fora do recorte: {', '.join(partes_fora)}."
    elif total_fora > 1:
        texto_fora = f"Outros {total_fora} requerimentos fora do recorte: {', '.join(partes_fora)}."
    else:
        texto_fora = ""

    requerimentos_fora_contagem = {
        "total": total_fora,
        "por_categoria": dict(contagem_fora),
        "texto_resumo": texto_fora,
    }

    repeticoes_eliminadas = (
        (len(tramitacao) + len(novas) - len(proposicoes))
        + (len(reqs_dentro_raw) - len(requerimentos_exibidos))
    )

    return {
        "proposicoes": proposicoes,
        "requerimentos_exibidos": requerimentos_exibidos,
        "requerimentos_fora_contagem": requerimentos_fora_contagem,
        "requerimentos_fora_itens": reqs_fora_itens,
        "repeticoes_eliminadas": repeticoes_eliminadas,
        "total_linhas_exibidas": len(proposicoes) + len(requerimentos_exibidos),
        "campos_oficiais_stats": stats_oficiais,
    }


def coletar_congresso_do_dia(
    data_ref: datetime.date | None = None,
    data_inicio: str | None = None,
    data_fim: str | None = None,
    caminho_termos: Path | None = None,
    caminho_base: Path | None = None,
    salvar_base: bool = True,
    caminho_sementes_fixas: Path | None = None,
    orcamento_casa_s: float = ORCAMENTO_CASA_PADRAO_S,
) -> dict[str, Any]:
    """Executa a coleta diária (ou de janela informada) na Câmara e no Senado e atualiza a base do Boletim."""
    if not data_inicio or not data_fim:
        di_pad, df_pad = calcular_janela_padrao(data_ref)
        data_inicio = data_inicio or di_pad
        data_fim = data_fim or df_pad

    cfg = carregar_termos(caminho_termos)
    base = carregar_base_legislativo(caminho_base)
    _incorporar_sementes_fixas(base, carregar_sementes_fixas(caminho_sementes_fixas))
    lista_acomp = base.get("lista_acompanhamento") or {}
    ids_cam = {str(v.get("id")) for v in lista_acomp.values() if v.get("casa") == "Câmara"}
    ids_sen = {str(v.get("id")) for v in lista_acomp.values() if v.get("casa") == "Senado"}
    ids_semente_cam = {
        str(v.get("id")) for v in lista_acomp.values()
        if v.get("casa") == "Câmara" and (v.get("semente_conferida") or v.get("origem_inclusao") == "boletim_nucleo" or str(v.get("origem_inclusao") or "").startswith("v0.2"))
    }
    ids_semente_sen = {
        str(v.get("id")) for v in lista_acomp.values()
        if v.get("casa") == "Senado" and (v.get("semente_conferida") or v.get("origem_inclusao") == "boletim_nucleo" or str(v.get("origem_inclusao") or "").startswith("v0.2"))
    }

    sess = _criar_sessao()
    descartados: Counter = Counter()
    status_fontes = {
        "camara": {"ok": True, "erro": "", "erro_tecnico": ""},
        "senado": {"ok": True, "erro": "", "erro_tecnico": ""},
    }
    res_cam = {"novas": [], "tramitacao": [], "requerimentos": []}
    res_sen = {"novas": [], "tramitacao": [], "requerimentos": []}

    prazo_cam = time.monotonic() + float(orcamento_casa_s) if orcamento_casa_s is not None else None
    try:
        res_cam = _coletar_camara(
            sess, data_inicio, data_fim, cfg, ids_semente_cam, ids_cam, descartados,
            prazo_monotonic=prazo_cam,
        )
    except OrcamentoCasaExcedido as e:
        # A-115: texto ao leitor aprovado por Marcos em 28/12/2026
        erro_tec = str(e)
        aviso_cam = f"Câmara indisponível (não respondeu em {float(orcamento_casa_s):g} s)"
        status_fontes["camara"] = {
            "ok": False,
            "erro": f"não respondeu em {float(orcamento_casa_s):g} s",
            "erro_tecnico": erro_tec,
            "aviso": aviso_cam,
        }
        print(f"   [LEGISLATIVO] Falha técnica Câmara: {erro_tec}", flush=True)
    except Exception as e:
        hora_brt = _hora_brt()
        erro_tec = str(e)
        aviso_cam = f"Câmara indisponível às {hora_brt}"
        status_fontes["camara"] = {
            "ok": False,
            "erro": f"indisponível às {hora_brt}",
            "erro_tecnico": erro_tec,
            "aviso": aviso_cam,
        }
        print(f"   [LEGISLATIVO] Falha técnica Câmara: {erro_tec}", flush=True)

    prazo_sen = time.monotonic() + float(orcamento_casa_s) if orcamento_casa_s is not None else None
    try:
        res_sen = _coletar_senado(
            sess, data_inicio, data_fim, cfg, ids_semente_sen, ids_sen, descartados,
            prazo_monotonic=prazo_sen,
        )
    except OrcamentoCasaExcedido as e:
        # A-115: texto ao leitor aprovado por Marcos em 28/12/2026
        erro_tec = str(e)
        aviso_sen = f"Senado indisponível (não respondeu em {float(orcamento_casa_s):g} s)"
        status_fontes["senado"] = {
            "ok": False,
            "erro": f"não respondeu em {float(orcamento_casa_s):g} s",
            "erro_tecnico": erro_tec,
            "aviso": aviso_sen,
        }
        print(f"   [LEGISLATIVO] Falha técnica Senado: {erro_tec}", flush=True)
    except Exception as e:
        hora_brt = _hora_brt()
        erro_tec = str(e)
        aviso_sen = f"Senado indisponível às {hora_brt}"
        status_fontes["senado"] = {
            "ok": False,
            "erro": f"indisponível às {hora_brt}",
            "erro_tecnico": erro_tec,
            "aviso": aviso_sen,
        }
        print(f"   [LEGISLATIVO] Falha técnica Senado: {erro_tec}", flush=True)

    tramitacao = sorted(
        res_cam["tramitacao"] + res_sen["tramitacao"],
        key=lambda x: (x.get("data_evento", ""), x.get("casa", ""), x.get("identificacao", "")),
        reverse=True,
    )
    novas = sorted(
        res_cam["novas"] + res_sen["novas"],
        key=lambda x: (x.get("data_evento", ""), x.get("casa", ""), x.get("identificacao", "")),
        reverse=True,
    )
    requerimentos = sorted(
        res_cam["requerimentos"] + res_sen["requerimentos"],
        key=lambda x: (x.get("data_evento", ""), x.get("casa", ""), x.get("identificacao", "")),
        reverse=True,
    )

    falhas = []
    if not status_fontes["camara"]["ok"]:
        falhas.append("Câmara")
    if not status_fontes["senado"]["ok"]:
        falhas.append("Senado")

    erros_tecnicos = {
        casa: info["erro_tecnico"]
        for casa, info in status_fontes.items()
        if info.get("erro_tecnico")
    }

    agora_iso = datetime.datetime.now().isoformat(timespec="seconds")
    prazo_enriq = time.monotonic() + float(ORCAMENTO_ENRIQUECIMENTO_PADRAO_S)
    exibicao = agrupar_congresso_para_exibicao(
        tramitacao,
        novas,
        requerimentos,
        cfg,
        sess=sess,
        enriquecer_oficiais=True,
        pausa_seg=1.0,
        prazo_monotonic=prazo_enriq,
    )
    resultado = {
        "disponivel": status_fontes["camara"]["ok"] or status_fontes["senado"]["ok"],
        "parcial": bool(falhas) and (status_fontes["camara"]["ok"] or status_fontes["senado"]["ok"]),
        "data_inicio": data_inicio,
        "data_fim": data_fim,
        "janela_br": _formatar_janela_br(data_inicio, data_fim),
        "data_coleta": agora_iso,
        "status_fontes": status_fontes,
        "aviso_falha": aviso_indisponivel(falhas),
        "erro_tecnico": erros_tecnicos,
        "tramitacao": tramitacao,
        "novas": novas,
        "requerimentos": requerimentos,
        "exibicao": exibicao,
        "requerimentos_fora_contagem": exibicao["requerimentos_fora_contagem"],
        "descartados_contagem": dict(descartados),
        "metricas": {
            "total_itens": len(tramitacao) + len(novas) + len(requerimentos),
            "tramitacao": len(tramitacao),
            "novas": len(novas),
            "requerimentos": len(requerimentos),
            "acompanhamento_camara": len(ids_cam),
            "acompanhamento_senado": len(ids_sen),
        },
    }

    em_github_actions = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    if salvar_base and resultado["disponivel"]:
        if em_github_actions:
            _atualizar_base_com_coleta(base, resultado)
            salvar_base_legislativo(base, caminho_base)
        else:
            print("   [LEGISLATIVO] Execução local (fora do GitHub Actions): base lida sem gravação (Decisão 73).")

    return resultado


if __name__ == "__main__":
    res = coletar_congresso_do_dia(salvar_base=False)
    print(json.dumps(res["metricas"], ensure_ascii=False, indent=2))
