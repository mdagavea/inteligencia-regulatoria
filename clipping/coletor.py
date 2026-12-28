import os
import re
import ssl
import json
import time
import threading
import socket
import imaplib
import email
import http.client
import unicodedata
from email.header import decode_header
from email.utils import parsedate_to_datetime
import urllib.parse
import urllib.request
import urllib.error
import urllib3
import requests
import feedparser
from bs4 import BeautifulSoup
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
load_dotenv()

# Decisão 151 (A-114): intervalo mínimo (s) entre o início de chamadas consecutivas ao Google Notícias (HTTP 429).
INTERVALO_MIN_GOOGLE_NEWS_S = 1.0

VIP_SITES_LIST = [
    "valor.globo.com",
    "oglobo.globo.com",
    "folha.uol.com.br",
    "estadao.com.br",
    "broadcast.com.br",
    "agenciainfra.com",
    "portalbenews.com.br",
    "jota.info",
    "cnseg.org.br",
    "reuters.com",
]

VIP_SITE_GROUPS = [
    " OR ".join(f"site:{s}" for s in VIP_SITES_LIST[i:i + 3])
    for i in range(0, len(VIP_SITES_LIST), 3)
]

VIP_SITES_QUERY = "(" + " OR ".join(f"site:{s}" for s in VIP_SITES_LIST) + ")"

GMAIL_ALLOWED_SENDERS = [
    "capitalreset",
    "jota.info",
    "cnseg",
    "noticiasseguro",
    "portalbenews",
    "benews",
    "mckinsey.com",
    "a16z",
    "substack.com",
    "jeffsu.org",
    "environmental-finance.com",
    "cfainstitute.org",
    "garp.com",
    "valor.globo.com",
    "estadao.com.br",
    "folha.uol.com.br",
    "oglobo.globo.com",
    # DESATIVADO (04/11/2026): boletim de assinante da Agencia iNFRA (infrajornalismo@/agenciainfra@agenciainfra.com) nao e fonte do clipping (conteudo pago).
    # "agenciainfra.com",
]


def clean_html(raw_html):
    if not raw_html:
        return ""
    text = BeautifulSoup(raw_html, "html.parser").get_text(" ", strip=True)
    # Remove sequências de caracteres invisíveis de espaçamento de e-mail (\u200c, \u034f, etc.)
    text = re.sub(r"[\u200b-\u200f\u202a-\u202e\u034f\ufeff]+", "", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text


SOCIAL_MEDIA_BLOCKLIST = (
    "instagram.com",
    "facebook.com",
    "tiktok.com",
    "x.com",
    "twitter.com",
    "threads.net",
    "pinterest.com",
)

PUBLI_FONTES_BLOCKLIST = (
    "estadão blue studio",
    "estadao blue studio",
    "estadão ri",
    "estadao ri",
)

PUBLI_TITULOS_BLOCKLIST = (
    "agência de comunicação -",
    "agencia de comunicacao -",
    "ouça a rádio",
    "ouca a radio",
    "📱 conectado",
)

FUSO_BRT = timezone(timedelta(hours=-3))
ULTIMOS_DESCARTADOS_ANTIGOS = []
ULTIMO_STATUS_FEEDS_DIRETOS = []
ULTIMO_DIAGNOSTICO_VIP = {}
ULTIMO_DIAGNOSTICO_ESTATAIS_DELEGADAS = []


def obter_descartados_antigos():
    """Retorna cópia das matérias descartadas por data antiga na última coleta."""
    return [dict(it) for it in ULTIMOS_DESCARTADOS_ANTIGOS]


def obter_status_feeds_diretos():
    """Retorna cópia do status de leitura de cada feed RSS direto na última coleta."""
    return [dict(it) for it in ULTIMO_STATUS_FEEDS_DIRETOS]


def obter_diagnostico_vip():
    """Retorna cópia da métrica de vagas com tema da busca VIP por vertical (A-062)."""
    return {k: dict(v) for k, v in ULTIMO_DIAGNOSTICO_VIP.items()}


def obter_diagnostico_estatais_delegadas():
    """Retorna cópia do diagnóstico por consulta das autoridades portuárias delegadas (A-098)."""
    return [dict(it) for it in ULTIMO_DIAGNOSTICO_ESTATAIS_DELEGADAS]


def _normalizar_texto_vip(s):
    return "".join(
        c for c in unicodedata.normalize("NFD", (s or "").lower())
        if unicodedata.category(c) != "Mn"
    )


def _extrair_termos_tema_query(tema_q):
    """Extrai os termos de tema diretamente da query VIP (sem lista escrita à mão)."""
    q = re.sub(r"\bsite:\S+", " ", tema_q or "", flags=re.I)
    termos = []
    for m in re.finditer(r'"([^"]+)"', q):
        t = _normalizar_texto_vip(m.group(1)).strip()
        if t:
            termos.append(t)
    q_sem_aspas = re.sub(r'"[^"]+"', " ", q)
    for tok in re.findall(r"[A-Za-zÀ-ÿ0-9\.]+", q_sem_aspas):
        if tok in ("OR", "AND"):
            continue
        t = _normalizar_texto_vip(tok).strip(".")
        if len(t) >= 3:
            termos.append(t)
    return list(dict.fromkeys(termos))


def _titulo_contem_termo_tema(titulo, termos):
    t_norm = " " + re.sub(r"[^a-z0-9\.]+", " ", _normalizar_texto_vip(titulo)) + " "
    for termo in termos:
        if " " in termo:
            if termo in t_norm:
                return True
        else:
            if f" {termo}" in t_norm:
                return True
    return False


def _buscar_vip_em_grupos(tema_q, when, max_results, margem_horas, vertical_tag, chave_metrica=None):
    """
    Executa a busca VIP em grupos de até 3 sites sem parênteses + tema (Desenho B, A-062),
    mantendo os 10 veículos prioritários, as mesmas palavras de tema e limite ampliado por vertical.
    """
    termos = _extrair_termos_tema_query(tema_q)
    max_por_grupo = min(max_results, 8)
    por_grupo = []
    for g_str in VIP_SITE_GROUPS:
        q_grupo = f"{g_str} {tema_q}"
        r = fetch_google_news(q_grupo, when=when, max_results=max_por_grupo, margem_horas=margem_horas, vertical_tag=vertical_tag)
        por_grupo.append(r)

    # Intercala resultados dos grupos priorizando matérias com termo do tema no título
    com_tema = []
    sem_tema = []
    vistos = set()
    for idx in range(max_por_grupo):
        for lista_g in por_grupo:
            if idx < len(lista_g):
                it = lista_g[idx]
                lk = it.get("link", "")
                if not lk or lk in vistos:
                    continue
                vistos.add(lk)
                if _titulo_contem_termo_tema(it.get("title", ""), termos):
                    com_tema.append(it)
                else:
                    sem_tema.append(it)

    selecionados = (com_tema + sem_tema)[:max_results]
    n_com_tema = sum(1 for it in selecionados if _titulo_contem_termo_tema(it.get("title", ""), termos))
    n_total = len(selecionados)
    chave_reg = chave_metrica or vertical_tag
    if chave_reg in ULTIMO_DIAGNOSTICO_VIP and chave_metrica and chave_metrica.startswith("estatais_"):
        ULTIMO_DIAGNOSTICO_VIP[chave_reg]["vip_vagas_com_tema"] += n_com_tema
        ULTIMO_DIAGNOSTICO_VIP[chave_reg]["vip_vagas_total"] += n_total
    else:
        ULTIMO_DIAGNOSTICO_VIP[chave_reg] = {
            "vip_vagas_com_tema": n_com_tema,
            "vip_vagas_total": n_total,
        }
    if n_com_tema == 0:
        print(f"   [Aviso] Busca VIP {chave_reg}: 0 de {n_total} vagas com tema")
    return selecionados


def parsear_data_publicacao(published_str):
    """
    Converte a string 'published' de feeds RSS/Atom para datetime UTC timezone-aware.
    Retorna None se a data estiver ausente ou ilegível.
    """
    if not published_str or not isinstance(published_str, str):
        return None
    s = published_str.strip()
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        pass
    m_br = re.search(r"\b(\d{2})/(\d{2})/(\d{4})\b", s)
    if m_br:
        try:
            dt = datetime(int(m_br.group(3)), int(m_br.group(2)), int(m_br.group(1)), tzinfo=FUSO_BRT)
            return dt.astimezone(timezone.utc)
        except Exception:
            pass
    return None


def calcular_margem_horas(when="24h", agora_utc=None):
    """
    Decisão nº 32: margem de corte de matérias antigas.
    96h na segunda-feira (ou janela 72h); 48h nos demais dias.
    """
    ref_utc = agora_utc or datetime.now(timezone.utc)
    ref_brt = ref_utc.astimezone(FUSO_BRT)
    if str(when or "").strip().lower() == "72h" or ref_brt.weekday() == 0:
        return 96
    return 48


def formatar_data_curta_ia(published_str):
    """Formata a data de publicação em formato curto (DD/MM) em BRT, ou 'sem data' se ilegível."""
    dt_utc = parsear_data_publicacao(published_str)
    if dt_utc is None:
        return "sem data"
    return dt_utc.astimezone(FUSO_BRT).strftime("%d/%m")


_LOCK_GOOGLE_NEWS = threading.Lock()
_ULTIMA_CHAMADA_GOOGLE_NEWS_TS = None

_METRICAS_GOOGLE_NEWS = {
    "chamadas": 0,
    "falhas": 0,
    "erros_amostra": [],
    "tempo_total_s": 0.0,
    "espera_total_s": 0.0,
    "mais_lenta": None,
}


def resetar_metricas_google_news():
    """Zera os contadores de tempo e falhas das chamadas a fetch_google_news."""
    _METRICAS_GOOGLE_NEWS["chamadas"] = 0
    _METRICAS_GOOGLE_NEWS["falhas"] = 0
    _METRICAS_GOOGLE_NEWS["erros_amostra"] = []
    _METRICAS_GOOGLE_NEWS["tempo_total_s"] = 0.0
    _METRICAS_GOOGLE_NEWS["espera_total_s"] = 0.0
    _METRICAS_GOOGLE_NEWS["mais_lenta"] = None


def obter_metricas_google_news():
    """Retorna cópia resumida das métricas de tempo e falhas das chamadas a fetch_google_news."""
    ml = _METRICAS_GOOGLE_NEWS["mais_lenta"]
    return {
        "chamadas": int(_METRICAS_GOOGLE_NEWS["chamadas"]),
        "falhas": int(_METRICAS_GOOGLE_NEWS["falhas"]),
        "erros_amostra": [dict(e) for e in _METRICAS_GOOGLE_NEWS["erros_amostra"]],
        "tempo_total_s": round(float(_METRICAS_GOOGLE_NEWS["tempo_total_s"]), 3),
        "espera_total_s": round(float(_METRICAS_GOOGLE_NEWS["espera_total_s"]), 3),
        "mais_lenta": dict(ml) if ml else None,
    }


ULTIMA_FALHA_GOOGLE_NEWS = None


def fetch_google_news(query, when="24h", max_results=6, margem_horas=None, vertical_tag="", idioma="pt"):
    """Coleta notícias no Google News RSS com filtros de tempo, descarte de matérias antigas e bloqueio de redes sociais."""
    global ULTIMA_FALHA_GOOGLE_NEWS, _ULTIMA_CHAMADA_GOOGLE_NEWS_TS
    ULTIMA_FALHA_GOOGLE_NEWS = None
    t0_gn = time.monotonic()
    try:
        encoded = urllib.parse.quote(f"{query} when:{when}")
        if str(idioma or "pt").lower() == "en":
            url = f"https://news.google.com/rss/search?q={encoded}&hl=en-US&gl=US&ceid=US:en"
        else:
            url = f"https://news.google.com/rss/search?q={encoded}&hl=pt-BR&gl=BR&ceid=BR:pt-419"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
            "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        }
        with _LOCK_GOOGLE_NEWS:
            agora_gn = time.monotonic()
            if _ULTIMA_CHAMADA_GOOGLE_NEWS_TS is not None:
                restante_gn = INTERVALO_MIN_GOOGLE_NEWS_S - (agora_gn - _ULTIMA_CHAMADA_GOOGLE_NEWS_TS)
                if restante_gn > 0:
                    time.sleep(restante_gn)
                    agora_depois_gn = time.monotonic()
                    _METRICAS_GOOGLE_NEWS["espera_total_s"] += max(0.0, agora_depois_gn - agora_gn)
                    agora_gn = agora_depois_gn
            _ULTIMA_CHAMADA_GOOGLE_NEWS_TS = agora_gn
        try:
            resp = requests.get(url, headers=headers, timeout=15)
            if resp.status_code >= 400:
                erro_gn = f"HTTP {resp.status_code}"
                ULTIMA_FALHA_GOOGLE_NEWS = erro_gn
                _METRICAS_GOOGLE_NEWS["falhas"] += 1
                if len(_METRICAS_GOOGLE_NEWS["erros_amostra"]) < 10:
                    _METRICAS_GOOGLE_NEWS["erros_amostra"].append(
                        {"consulta": str(query)[:120], "erro": erro_gn}
                    )
                print(f"   [Aviso] Google Notícias HTTP {resp.status_code} na consulta: {str(query)[:80]}")
                return []
            feed = feedparser.parse(resp.content)
        except Exception as e:
            erro_gn = f"{type(e).__name__}: {str(e)[:120]}"
            ULTIMA_FALHA_GOOGLE_NEWS = erro_gn
            _METRICAS_GOOGLE_NEWS["falhas"] += 1
            if len(_METRICAS_GOOGLE_NEWS["erros_amostra"]) < 10:
                _METRICAS_GOOGLE_NEWS["erros_amostra"].append(
                    {"consulta": str(query)[:120], "erro": erro_gn}
                )
            print(f"   [Aviso] Google Notícias falhou ({type(e).__name__}) na consulta: {str(query)[:80]}")
            return []
        agora_utc = datetime.now(timezone.utc)
        margem = margem_horas if margem_horas is not None else calcular_margem_horas(when=when, agora_utc=agora_utc)
        limite_dt = agora_utc - timedelta(hours=margem)
        links_antigos_vistos = {it.get("link", "") for it in ULTIMOS_DESCARTADOS_ANTIGOS}

        items = []
        for entry in feed.entries:
            source_obj = entry.get("source", {})
            source = source_obj.get("title", "")
            source_href = (source_obj.get("href") or "").lower().strip()
            title = entry.get("title", "")
            if not source and " - " in title:
                source = title.split(" - ")[-1]

            # Filtra redes sociais ou origens sem HTTPS válido (sem perder vaga no lote)
            if source_href and not source_href.startswith("https://"):
                continue
            if any(dom in source_href for dom in SOCIAL_MEDIA_BLOCKLIST):
                continue
            if source.strip().lower() in ("instagram", "facebook", "tiktok", "threads"):
                continue
            # Filtra publieditoriais, informes de RI e chamadas de rádio/newsletter sem perder vaga no lote
            src_low = source.strip().lower()
            tit_low = title.strip().lower()
            if any(b in src_low for b in PUBLI_FONTES_BLOCKLIST):
                continue
            if any(tit_low.startswith(b) or b in tit_low for b in PUBLI_TITULOS_BLOCKLIST):
                continue

            link = entry.get("link", "").strip()
            if not link.startswith("https://news.google.com/"):
                continue

            published_raw = entry.get("published", "")
            dt_pub = parsear_data_publicacao(published_raw)
            if dt_pub is not None and dt_pub < limite_dt:
                if link not in links_antigos_vistos:
                    links_antigos_vistos.add(link)
                    ULTIMOS_DESCARTADOS_ANTIGOS.append({
                        "title": title,
                        "link": link,
                        "published": published_raw,
                        "data_publicacao": dt_pub.astimezone(FUSO_BRT).strftime("%Y-%m-%d"),
                        "source": source or "Fonte Web",
                        "vertical_original": vertical_tag,
                        "motivo": "materia_antiga",
                    })
                continue

            items.append({
                "title": title,
                "link": link,
                "published": published_raw,
                "data_publicacao": dt_pub.astimezone(FUSO_BRT).strftime("%Y-%m-%d") if dt_pub else None,
                "data_ilegivel": dt_pub is None,
                "source": source or "Fonte Web",
                "summary": clean_html(entry.get("summary", "")),
                "idioma": str(idioma or "pt").lower(),
                "eh_pista": False,
            })
            if len(items) >= max_results:
                break
        return items
    finally:
        dur_gn = time.monotonic() - t0_gn
        _METRICAS_GOOGLE_NEWS["chamadas"] += 1
        _METRICAS_GOOGLE_NEWS["tempo_total_s"] += dur_gn
        ml = _METRICAS_GOOGLE_NEWS["mais_lenta"]
        if ml is None or dur_gn > ml["duracao_s"]:
            _METRICAS_GOOGLE_NEWS["mais_lenta"] = {
                "consulta": str(query)[:160],
                "duracao_s": round(dur_gn, 3),
            }


_INDICADORES_BLOQUEIO_RSS = (
    "just a moment",
    "attention required",
    "cf-browser-verification",
    "verify you are human",
    "access denied",
    "bot protection",
)

_TERMOS_TEMA_RECONECTA = (
    "porto", "portos", "portuar", "terminal", "aeroporto", "aeroportuar",
    "hidrovia", "dragagem", "eclusa", "canal do panama", "canal de suez",
    "mar vermelho", "ferrovia", "ferroviar", "rodovia", "rodoviar", "tunel",
    "ponte", "megaprojeto", "corredor bioceanic", "chancay", "frete maritim",
    "navegacao", "logistica", "concessao", "ppp", "infraestrutura",
)

_SINAIS_INTERNACIONAL_RECONECTA = (
    "china", "chines", "eua", "estados unidos", "europa", "europeu", "europeia",
    "peru", "chancay", "chile", "argentina", "paraguai", "uruguai", "bolivia",
    "panama", "suez", "mar vermelho", "portugal", "espanha", "alemanha",
    "reino unido", "roterda", "rotterdam", "singapura", "india", "japao",
    "exterior", "internacional", "global", "mundial", "mundo", "bioceanic",
    "america do sul", "america latina", "dalian", "yantai",
)


def _passa_filtro_tema_reconecta(titulo: str, resumo: str) -> bool:
    """Filtro leve de tema internacional para o Reconecta News (fonte de pista), barrando comex geral sem infraestrutura."""
    txt = _normalizar_texto_vip(f"{titulo} {resumo}")
    if any(t in txt for t in ("carne de aves", "carne bovina", "gripe aviaria", "ibama", "inmetro", "selos digitais")):
        if not any(f in txt for f in ("porto", "terminal", "aeroporto", "hidrovia", "ferrovia", "rodovia", "tunel", "dragagem")):
            return False
    tem_tema = any(re.search(rf"\b{re.escape(t)}", txt) for t in _TERMOS_TEMA_RECONECTA)
    tem_inter = any(re.search(rf"\b{re.escape(s)}", txt) for s in _SINAIS_INTERNACIONAL_RECONECTA)
    return tem_tema and tem_inter


def _baixar_feed_direto_bytes(url: str, verify_ssl: bool = True, timeout: int = 12):
    """Baixa bytes de um feed RSS via requests, com fallback para urllib (certificados do SO no Windows) em erro SSL."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    }
    try:
        r = requests.get(url, headers=headers, verify=verify_ssl, timeout=timeout)
        return r.status_code, r.content, r.headers.get("Content-Type", ""), None
    except requests.exceptions.SSLError:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return getattr(resp, "status", 200), resp.read(), resp.headers.get("Content-Type", ""), None
        except urllib.error.HTTPError as he:
            return he.code, b"", "", f"HTTP {he.code}"
        except Exception as e2:
            return None, b"", "", f"{type(e2).__name__}: {str(e2)[:140]}"
    except Exception as e:
        return None, b"", "", f"{type(e).__name__}: {str(e)[:140]}"


def fetch_direct_rss_feeds(max_per_feed=10, apenas_vertical=None, excluir_verticais=None, margem_horas=None, limpar_status=True):
    """Lê feeds RSS diretos de veículos estratégicos (nacionais e internacionais) — Degrau 1."""
    direct_feeds = [
        {
            "source": "Agência iNFRA",
            "url": "https://www.agenciainfra.com/blog/feed/",
            "vertical": "infra",
            "verify_ssl": False,
            "max": 15,
            "idioma": "pt",
            "eh_pista": False,
        },
        {
            "source": "BE News",
            "url": "https://portalbenews.com.br/feed/",
            "vertical": "infra",
            "verify_ssl": True,
            "max": 12,
            "idioma": "pt",
            "eh_pista": False,
        },
        {
            "source": "Abdib",
            "url": "https://www.abdib.org.br/feed/",
            "vertical": "infra",
            "verify_ssl": True,
            "max": 10,
            "idioma": "pt",
            "eh_pista": False,
        },
        {
            "source": "Capital Reset",
            "url": "https://capitalreset.uol.com.br/feed/",
            "vertical": "carbono",
            "verify_ssl": False,  # Contorna erro de cadeia SSL intermediária do servidor UOL
            "max": max_per_feed,
            "idioma": "pt",
            "eh_pista": False,
        },
        {
            "source": "JOTA",
            "url": "https://www.jota.info/feed",
            "vertical": "infra",
            "verify_ssl": True,
            "max": 10,
            "idioma": "pt",
            "eh_pista": False,
        },
        {
            "source": "a16z News",
            "url": "https://www.a16z.news/feed",
            "vertical": "tech",
            "verify_ssl": True,
            "max": 6,
            "idioma": "en",
            "eh_pista": False,
        },
        # Vertical "internacional" — Decisões 79 e 81 (A-086): 4 originais especializados EN + Reconecta (pista, última prioridade)
        {
            "source": "The Loadstar",
            "url": "https://theloadstar.com/feed/",
            "vertical": "internacional",
            "verify_ssl": True,
            "max": 6,
            "idioma": "en",
            "eh_pista": False,
        },
        {
            "source": "gCaptain",
            "url": "https://gcaptain.com/feed/",
            "vertical": "internacional",
            "verify_ssl": True,
            "max": 6,
            "idioma": "en",
            "eh_pista": False,
        },
        {
            "source": "Splash247",
            "url": "https://splash247.com/feed/",
            "vertical": "internacional",
            "verify_ssl": True,
            "max": 5,
            "idioma": "en",
            "eh_pista": False,
        },
        {
            "source": "Global Construction Review",
            "url": "https://www.globalconstructionreview.com/feed/",
            "vertical": "internacional",
            "verify_ssl": True,
            "max": 4,
            "idioma": "en",
            "eh_pista": False,
        },
        {
            "source": "Reconecta News",
            "url": "https://reconectanews.com.br/feed/",
            "vertical": "internacional",
            "verify_ssl": True,
            "max": 3,
            "idioma": "pt",
            "eh_pista": True,
        },
    ]

    if limpar_status:
        ULTIMO_STATUS_FEEDS_DIRETOS.clear()
    excluir_set = set(excluir_verticais or ())
    limite_dt = (datetime.now(timezone.utc) - timedelta(hours=margem_horas)) if margem_horas is not None else None
    results = []
    for cfg in direct_feeds:
        if apenas_vertical and cfg["vertical"] != apenas_vertical:
            continue
        if cfg["vertical"] in excluir_set:
            continue
        status_http, raw_bytes, ctype, erro_str = _baixar_feed_direto_bytes(
            cfg["url"], verify_ssl=cfg["verify_ssl"], timeout=12
        )
        if erro_str or status_http != 200:
            if status_http is not None and status_http != 200:
                print(f"   [Aviso] Feed direto {cfg['source']}: HTTP {status_http}")
            else:
                print(f"   [Aviso] Falha ao ler feed direto {cfg['source']}: {erro_str}")
            ULTIMO_STATUS_FEEDS_DIRETOS.append({
                "fonte": cfg["source"],
                "status_http": status_http,
                "erro": erro_str,
                "itens_lidos": 0,
            })
            continue

        amostra_low = raw_bytes[:5000].decode("utf-8", errors="ignore").lower()
        if any(ind in amostra_low for ind in _INDICADORES_BLOQUEIO_RSS) or (
            "text/html" in (ctype or "").lower()
            and "<rss" not in amostra_low
            and "<feed" not in amostra_low
            and "<rdf" not in amostra_low
        ):
            print(f"   [Aviso] Feed direto {cfg['source']}: bloqueio ou HTML inesperado")
            ULTIMO_STATUS_FEEDS_DIRETOS.append({
                "fonte": cfg["source"],
                "status_http": status_http,
                "erro": "bloqueio_ou_html_nao_rss",
                "itens_lidos": 0,
            })
            continue

        feed = feedparser.parse(raw_bytes)
        lidos = 0
        for entry in feed.entries:
            title = (entry.get("title") or "").strip()
            link = (entry.get("link") or "").strip()
            pub_raw = entry.get("published", entry.get("updated", ""))
            summary = clean_html(entry.get("summary", entry.get("description", "")))[:450]
            if not title or not link:
                continue
            dt_pub = parsear_data_publicacao(pub_raw)
            if limite_dt is not None and dt_pub is not None and dt_pub < limite_dt:
                continue
            if cfg.get("eh_pista") and not _passa_filtro_tema_reconecta(title, summary):
                continue
            results.append({
                "title": title,
                "link": link,
                "published": pub_raw,
                "data_publicacao": dt_pub.astimezone(FUSO_BRT).strftime("%Y-%m-%d") if dt_pub else None,
                "data_ilegivel": dt_pub is None,
                "source": cfg["source"],
                "summary": summary,
                "vertical_original": cfg["vertical"],
                "idioma": cfg.get("idioma", "pt"),
                "eh_pista": bool(cfg.get("eh_pista", False)),
            })
            lidos += 1
            if lidos >= cfg["max"]:
                break
        if lidos == 0:
            print(f"   [Aviso] Feed direto {cfg['source']}: HTTP 200 com 0 itens aproveitados")
        ULTIMO_STATUS_FEEDS_DIRETOS.append({
            "fonte": cfg["source"],
            "status_http": 200,
            "erro": None,
            "itens_lidos": lidos,
        })
    return results


INTERNACIONAL_GNEWS_EN_QUERIES = [
    ("gnews_en_ports", '("port concession" OR "container terminal" OR "port authority" OR "port expansion") (investment OR contract OR tender OR PPP OR operator)', 5),
    ("gnews_en_airports", '("airport concession" OR "airport PPP" OR "airport privatization" OR "airport expansion") (investment OR bid OR contract OR tender)', 5),
    ("gnews_en_waterways", '("inland waterway" OR "dredging contract" OR "Panama Canal" OR "Suez Canal") (shipping OR lock OR investment OR capacity)', 5),
    ("gnews_en_routes", '("Red Sea shipping" OR "maritime freight" OR "Chancay port" OR "bioceanic corridor" OR "global supply chain") (port OR logistics OR shipping)', 5),
    ("gnews_en_rail_infra", '("rail megaproject" OR "high-speed rail" OR "infrastructure PPP" OR "toll road concession") (billion OR financing OR contract OR tender)', 5),
]

INTERNACIONAL_GNEWS_PT_QUERIES = [
    ("gnews_pt_portos", '("porto" OR "terminal portuário" OR "terminal de contêineres") (concessão OR investimento OR expansão OR leilão) (China OR Europa OR Peru OR Chile OR EUA OR Panamá OR Roterdã OR Chancay OR exterior)', 4),
    ("gnews_pt_aeroportos", '("aeroporto internacional" OR aeroportos) (concessão OR PPP OR leilão OR privatização OR expansão) (exterior OR Europa OR Ásia OR EUA OR "América Latina" OR Portugal OR Chile OR Peru)', 4),
    ("gnews_pt_hidrovias", '(hidrovia OR "via navegável" OR dragagem OR eclusa) ("Canal do Panamá" OR "Canal de Suez" OR Paraguai OR Paraná OR Reno OR exterior OR internacional OR Europa)', 4),
    ("gnews_pt_rotas_latam", '("Canal do Panamá" OR "Mar Vermelho" OR "corredor bioceânico" OR "Porto de Chancay" OR "frete marítimo") (logística OR navios OR carga OR porto OR infraestrutura)', 4),
    ("gnews_pt_megaprojetos", '(ferrovia OR túnel OR ponte OR rodovia OR megaprojeto) (concessão OR PPP OR investimento OR bilhão OR bilhões) (China OR Europa OR EUA OR Índia OR "América do Sul" OR exterior)', 4),
]


def fetch_internacional_news(when="24h", margem_horas=None, limpar_status=False):
    """
    Coleta notícias da vertical 'internacional' (Infraestrutura Internacional — Decisões 79 e 81, A-086),
    em ordem de prioridade:
      1) 4 feeds RSS diretos especializados em inglês (The Loadstar, gCaptain, Splash247, Global Construction Review);
      2) 5 buscas Google News EN (max 5 cada) e 5 buscas Google News PT (max 4 cada);
      3) Reconecta News como pista (última prioridade, max 3 após filtro de tema).
    """
    margem = margem_horas if margem_horas is not None else calcular_margem_horas(when=when)
    itens_rss = fetch_direct_rss_feeds(
        apenas_vertical="internacional",
        margem_horas=margem,
        limpar_status=limpar_status,
    )
    originais_rss = [it for it in itens_rss if not it.get("eh_pista")]
    pistas_rss = [it for it in itens_rss if it.get("eh_pista")]

    itens_gnews = []
    for _, q_en, lim_en in INTERNACIONAL_GNEWS_EN_QUERIES:
        try:
            r_en = fetch_google_news(q_en, when=when, max_results=lim_en, margem_horas=margem, vertical_tag="internacional", idioma="en")
            itens_gnews.extend(r_en)
        except Exception as e:
            print(f"   [Aviso] Busca Google News EN internacional falhou: {type(e).__name__}: {str(e)[:100]}")

    for _, q_pt, lim_pt in INTERNACIONAL_GNEWS_PT_QUERIES:
        try:
            r_pt = fetch_google_news(q_pt, when=when, max_results=lim_pt, margem_horas=margem, vertical_tag="internacional", idioma="pt")
            itens_gnews.extend(r_pt)
        except Exception as e:
            print(f"   [Aviso] Busca Google News PT internacional falhou: {type(e).__name__}: {str(e)[:100]}")

    # Ordem de prioridade: 1) originais especializados EN -> 2) Google News EN/PT -> 3) pistas (Reconecta)
    combinados = []
    vistos = set()
    for it in originais_rss + itens_gnews + pistas_rss:
        lk = (it.get("link") or "").strip()
        if lk and lk in vistos:
            continue
        if lk:
            vistos.add(lk)
        it["vertical_original"] = "internacional"
        combinados.append(it)
    return combinados


_NS_EXCLUSOES_RESUMOS = (
    "a semana no noticias do seguro",
    "boletim noticias do seguro",
)

_NS_TERMOS_CONSUMO_EXCLUIR = (
    "seguro auto", "seguro de carro", "seguro automotivo", "seguro veicular",
    "seguro residencial", "seguro casa", "seguro de vida", "seguro viagem",
    "seguro fianca", "fianca locaticia", "seguro celular", "seguro pet",
    "seguro bicicleta", "seguro bike", "seguro rural", "seguro agricola",
    "seguro prestamista", "golpe", "golpes", "fraude do pix", "phishing",
    "dicas para contratar", "como escolher", "como contratar", "mitos e verdades",
    "black friday", "ferias", "carnaval", "natal", "reveillon",
    "plano de saude", "seguro saude individual", "odontologico",
    "previdencia privada", "vgbl", "pgbl", "capitalizacao",
)

_NS_TERMOS_PRIORIDADE = (
    "grandes riscos", "seguro garantia", "seguro-garantia", "performance bond",
    "resseguro", "ressegurador", "resseguradora", "resseguradoras",
    "infraestrutura", "concessao", "concessoes", "obra publica", "obras publicas",
    "engenharia", "riscos de engenharia", "responsabilidade civil geral",
    "transporte de cargas", "seguro transporte", "seguro de transporte", "transporte", "transportador",
    "transportadores", "carga", "cargas", "rodovia", "rodovias", "ferrovia", "logistica",
    "maritimo", "portuario", "aeroportuario",
    "energia", "oleo e gas", "petroleo",
    "risco climatico", "riscos climaticos", "eventos climaticos", "eventos extremos",
    "mudancas climaticas", "catastrofe", "catastrofico", "seguro parametrico",
    "seguro social contra catastrofes", "desastres naturais", "enchentes", "clima",
    "susep", "cnsp", "lei 15.040", "15.040", "marco legal dos seguros",
    "marco legal de seguros", "regulacao", "regulatorio", "norma", "resolucao",
    "reforma tributaria", "ibs", "cbs", "solvencia", "open insurance",
    "stj", "stf", "congresso", "senado", "camara dos deputados",
    "letra de risco de seguro", "letras de risco de seguro", "lrs", "ils",
    "mercado segurador", "setor segurador", "setor de seguros",
    "fusoes e aquisicoes", "m&a", "sinistralidade", "arrecadacao do setor",
    "pib", "cibernetico", "risco cibernetico", "riscos ciberneticos", "cyber",
    "d&o", "credito corporativo", "seguro de credito", "garantia judicial",
)


# Conjuntura geral sem ligação com seguros (ajuste do Claude, 11/12/2026, A-089): sai se o título não falar de seguro
_NS_TERMOS_CONJUNTURA_EXCLUIR = (
    "juros", "inflacao", "inflacionaria", "inflacionarias", "cambio", "dolar", "favorecem o real",
    "pacote fiscal", "ministro", "selic", "credito rotativo", "cartoes", "endividamento",
    "crime organizado", "custo brasil", "desaceleracao da economia",
)


def _ns_bate_termo(termo: str, txt_norm: str) -> bool:
    t = _normalizar_texto_vip(termo).strip()
    if not t:
        return False
    if len(t) <= 4 and " " not in t:
        return bool(re.search(rf"\b{re.escape(t)}\b", txt_norm))
    return t in txt_norm


def _classificar_item_noticias_do_seguro(titulo: str, resumo: str, editoria: str = ""):
    """Pré-filtro da vertical 'seguros' para o portal Notícias do Seguro (CNseg — Decisão 84)."""
    tit_n = _normalizar_texto_vip(titulo)
    tit_sem_aspas = re.sub(r"['\"‘’“”`´]", "", tit_n)
    txt_n = _normalizar_texto_vip(f"{titulo} {resumo} {editoria}")

    for exc in _NS_EXCLUSOES_RESUMOS:
        if exc in tit_sem_aspas:
            return False, 0

    hits_prio = [t for t in _NS_TERMOS_PRIORIDADE if _ns_bate_termo(t, txt_n)]
    hits_cons = [t for t in _NS_TERMOS_CONSUMO_EXCLUIR if _ns_bate_termo(t, txt_n)]
    hits_titulo = [t for t in _NS_TERMOS_PRIORIDADE if _ns_bate_termo(t, tit_n)]
    cons_titulo = [t for t in _NS_TERMOS_CONSUMO_EXCLUIR if _ns_bate_termo(t, tit_n)]

    if cons_titulo and not any(
        k in tit_n for k in ("susep", "cnsp", "15.040", "marco legal", "grandes riscos", "resseguro", "seguro garantia", "letra de risco", "reforma tributaria")
    ):
        return False, 0
    if hits_cons and not hits_titulo:
        return False, 0
    if any(_ns_bate_termo(t, tit_n) for t in _NS_TERMOS_CONJUNTURA_EXCLUIR) and not re.search(r"\bsegur|\bresseg|\bsolvencia", tit_n):
        return False, 0
    if not hits_prio:
        return False, 0

    score = len(hits_prio) + 2 * len(hits_titulo)
    if any(k in txt_n for k in ("grandes riscos", "seguro garantia", "seguro-garantia", "resseguro", "susep", "cnsp", "15.040", "marco legal", "letra de risco", "parametrico", "infraestrutura")):
        score += 3
    return True, score


def _baixar_pagina_noticias_do_seguro(url: str, timeout: int = 15):
    """Baixa página do portal Notícias do Seguro sempre com verificação SSL ativa (nunca verify=False)."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "pt-BR,pt;q=0.9",
    }
    try:
        r = requests.get(url, headers=headers, verify=True, timeout=timeout)
        return r.status_code, r.text, None
    except requests.exceptions.SSLError:
        # Fallback usando o repositório de certificados do SO (verificação SSL ativa)
        try:
            ctx = ssl.create_default_context()
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                status = getattr(resp, "status", 200)
                try:
                    raw = resp.read()
                except http.client.IncompleteRead as ir:
                    raw = ir.partial
                return status, raw.decode("utf-8", errors="replace"), None
        except urllib.error.HTTPError as he:
            return he.code, "", f"HTTP {he.code}"
        except Exception as e2:
            return None, "", f"{type(e2).__name__}: {str(e2)[:140]}"
    except Exception as e:
        return None, "", f"{type(e).__name__}: {str(e)[:140]}"


def fetch_noticias_do_seguro(margem_horas=None, max_itens=3, max_paginas=3, max_por_dia=None, limpar_status=False):
    """
    Coleta matérias do portal Notícias do Seguro (CNseg) via __NEXT_DATA__ (?pagina=N),
    aplicando o pré-filtro temático da vertical 'seguros' e o limite diário (Decisão 84, A-089).
    Nunca desliga verificação SSL; qualquer falha gera aviso no log e 0 itens sem derrubar a coleta.
    """
    if limpar_status:
        ULTIMO_STATUS_FEEDS_DIRETOS.clear()

    base_url = "https://noticiasdoseguro.org.br"
    margem = margem_horas if margem_horas is not None else calcular_margem_horas()
    agora_utc = datetime.now(timezone.utc)
    limite_dt = agora_utc - timedelta(hours=margem)
    limite_data_iso = limite_dt.astimezone(FUSO_BRT).strftime("%Y-%m-%d")

    candidatos = []
    slugs_vistos = set()
    ultimo_status = None
    ultimo_erro = None
    paginas_ok = 0

    for pag in range(1, max(1, int(max_paginas)) + 1):
        url = f"{base_url}/noticias?pagina={pag}"
        status_http, html, erro_str = _baixar_pagina_noticias_do_seguro(url, timeout=15)
        ultimo_status = status_http
        if erro_str or status_http != 200 or not html:
            ultimo_erro = erro_str or f"HTTP {status_http}"
            print(f"   [Aviso] Notícias do Seguro (CNseg) p.{pag}: {ultimo_erro}")
            break

        try:
            soup = BeautifulSoup(html, "html.parser")
            script = soup.find("script", id="__NEXT_DATA__")
            if not script or not script.string:
                ultimo_erro = "html_sem_next_data"
                print(f"   [Aviso] Notícias do Seguro (CNseg) p.{pag}: __NEXT_DATA__ ausente")
                break
            data = json.loads(script.string)
            page_props = data.get("props", {}).get("pageProps", {})
            noticias = page_props.get("noticias")
            if isinstance(noticias, dict):
                lista = noticias.get("data") or []
            elif isinstance(noticias, list):
                lista = noticias
            else:
                ultimo_erro = "estrutura_noticias_inesperada"
                print(f"   [Aviso] Notícias do Seguro (CNseg) p.{pag}: estrutura inesperada")
                break
        except Exception as e:
            ultimo_erro = f"erro_parse_next_data: {type(e).__name__}"
            print(f"   [Aviso] Notícias do Seguro (CNseg) p.{pag}: {ultimo_erro}")
            break

        paginas_ok += 1
        min_data_pag = None
        for raw_item in lista:
            attrs = raw_item.get("attributes") if isinstance(raw_item.get("attributes"), dict) else raw_item
            if not isinstance(attrs, dict):
                continue
            titulo = (attrs.get("titulo") or "").strip()
            slug = (attrs.get("slug") or "").strip().lstrip("/")
            if not titulo or not slug or slug in slugs_vistos:
                continue
            slugs_vistos.add(slug)

            data_raw = (attrs.get("dataNoticia") or attrs.get("publishedAt") or "").strip()
            m_dt = re.match(r"(\d{4}-\d{2}-\d{2})", data_raw)
            data_iso = m_dt.group(1) if m_dt else None
            if data_iso and (min_data_pag is None or data_iso < min_data_pag):
                min_data_pag = data_iso

            if data_iso and data_iso < limite_data_iso:
                continue

            resumo = clean_html(attrs.get("descricao") or attrs.get("resumo") or "")[:450]
            ed_obj = attrs.get("hub_editoria")
            editoria = ""
            if isinstance(ed_obj, dict):
                d_ed = ed_obj.get("data")
                if isinstance(d_ed, dict):
                    editoria = (d_ed.get("attributes", {}).get("nome") or d_ed.get("attributes", {}).get("titulo") or "").strip()
                else:
                    editoria = (ed_obj.get("nome") or ed_obj.get("titulo") or "").strip()
            elif isinstance(ed_obj, str):
                editoria = ed_obj.strip()

            passa, score = _classificar_item_noticias_do_seguro(titulo, resumo, editoria)
            if not passa:
                continue

            candidatos.append({
                "title": titulo,
                "link": f"{base_url}/noticias/{slug}",
                "published": data_raw,
                "data_publicacao": data_iso,
                "data_ilegivel": data_iso is None,
                "source": "Notícias do Seguro (CNseg)",
                "summary": resumo,
                "vertical_original": "seguros",
                "idioma": "pt",
                "eh_pista": False,
                "_score_ns": score,
            })

        if min_data_pag and min_data_pag < limite_data_iso:
            break

    # Ordena por prioridade temática e data mais recente, aplicando limite
    candidatos.sort(key=lambda x: (-x["_score_ns"], x.get("data_publicacao") or ""), reverse=False)
    # Reordena mantendo data mais recente em caso de empate de score
    candidatos.sort(key=lambda x: (x["_score_ns"], x.get("data_publicacao") or ""), reverse=True)

    selecionados = []
    if max_por_dia is not None:
        cont_dia = {}
        for it in candidatos:
            d_k = it.get("data_publicacao") or "sem_data"
            if cont_dia.get(d_k, 0) >= int(max_por_dia):
                continue
            cont_dia[d_k] = cont_dia.get(d_k, 0) + 1
            selecionados.append(it)
    else:
        selecionados = candidatos

    if max_itens is not None:
        selecionados = selecionados[: int(max_itens)]

    for it in selecionados:
        it.pop("_score_ns", None)

    ULTIMO_STATUS_FEEDS_DIRETOS.append({
        "fonte": "Notícias do Seguro (CNseg)",
        "status_http": 200 if paginas_ok > 0 else ultimo_status,
        "erro": None if paginas_ok > 0 else ultimo_erro,
        "itens_lidos": len(selecionados),
    })
    return selecionados


SIGLAS_PRESERVAR_TITULO = {
    "ANTT", "ANTAQ", "ANAC", "ANEEL", "ANP", "ANA", "ANM", "TCU", "STF", "STJ", "CGU",
    "MPOR", "MME", "MDIC", "MCID", "MMA", "MAPA", "AGU", "BNDES", "CVM", "SUSEP", "CNSEG",
    "PPP", "PPPS", "PPI", "PND", "PAC", "PCH", "PCHS", "SAF", "DOU", "EVTEA", "EVTEAS",
    "PL", "PLS", "PLP", "PEC", "MP", "IBS", "CBS", "IOF", "IR", "ICMS", "IPCA", "SELIC",
    "FIDC", "LCI", "LCA", "REIDI", "FMM", "CDFMM", "TUP", "TUPS", "ONS", "EPE", "CCEE",
    "CNPE", "CADE", "IBAMA", "DNIT", "INFRA", "S.A.", "BR", "SP", "RJ", "MG", "RS", "PR",
    "SC", "BA", "PE", "CE", "PA", "AM", "MT", "MS", "GO", "DF", "ES", "MA", "PI", "RN",
    "PB", "AL", "SE", "TO", "RO", "AC", "AP", "RR", "EUA", "UE", "COP", "COP30", "COP31",
    "ESG", "CBIO", "CBIOS", "SBCE", "MRV", "B3", "ABCR", "ABDIB", "ABEPAM", "ABRATEC",
    "ANBIMA", "CNH", "PF", "TI", "IA", "PIB", "SPE", "AIR", "PMR",
}


def _decodificar_header_email(val: str) -> str:
    if not val:
        return ""
    partes = decode_header(val)
    saida = []
    for texto, enc in partes:
        if isinstance(texto, bytes):
            saida.append(texto.decode(enc or "utf-8", errors="replace"))
        else:
            saida.append(str(texto))
    return "".join(saida).strip()


def _formatar_titulo_caixa_alta(titulo_bruto: str) -> str:
    """Converte títulos em CAIXA ALTA dos boletins da Agência iNFRA para formato editorial legível preservando siglas."""
    t = re.sub(r"\s+", " ", titulo_bruto or "").strip()
    if not t.isupper():
        return t
    minusculas = {
        "de", "da", "do", "das", "dos", "e", "em", "na", "no", "nas", "nos",
        "para", "por", "com", "sem", "sob", "sobre", "a", "o", "as", "os",
        "ao", "aos", "à", "às", "que", "se",
    }
    resultado = []
    for idx, p in enumerate(t.split(" ")):
        m = re.match(r"^([^\wÀ-ÿ]*)([\wÀ-ÿ\-\./]+)([^\wÀ-ÿ]*)$", p)
        if not m:
            resultado.append(p.lower())
            continue
        pref, miolo, suf = m.groups()
        miolo_up = miolo.upper()
        if miolo_up == "MPOR":
            formatada = "MPor"
        elif miolo_up == "PPPS":
            formatada = "PPPs"
        elif miolo_up == "PCHS":
            formatada = "PCHs"
        elif miolo_up == "EVTEAS":
            formatada = "EVTEAs"
        elif miolo_up in SIGLAS_PRESERVAR_TITULO or re.match(r"^(BR-\d+|R\$|\d+.*)$", miolo_up):
            formatada = miolo_up
        elif idx > 0 and miolo.lower() in minusculas:
            formatada = miolo.lower()
        else:
            formatada = miolo.capitalize()
        resultado.append(f"{pref}{formatada}{suf}")
    return " ".join(resultado)


_RE_ENERGIA_TERMOS_CURTOS = re.compile(
    r"\b(?:aneel|ccee|anp|ons|enel|light|cemig|copel)\b",
    re.IGNORECASE,
)


def _classificar_vertical_boletim(titulo: str, resumo: str) -> str:
    texto = f"{titulo} {resumo}".lower()
    if any(k in texto for k in ["debênture", "debenture", "lei 12.431", "lei 14.801", "fidc", "mercado de capitais", "emissão de", "títulos incentivados", "anbima", "cvm", "reidi"]):
        return "divida"
    if any(k in texto for k in ["mercado de carbono", "cbio", "cbios", "saf ", "combustível sustentável", "probioqav", "fundo clima", "eco invest", "ecoinvest", "minerais críticos", "transição energética", "descarbonização", "cop31", "cop 31", "biometano"]):
        return "carbono"
    if any(k in texto for k in ["seguro garantia", "susep", "cnseg", "resseguro", "apólice", "sinistro"]):
        return "seguros"
    if any(k in texto for k in ["inteligência artificial", " ia ", " ai ", "data center", "automação", "software", "govtech", "transformação digital"]):
        return "tech"
    if _RE_ENERGIA_TERMOS_CURTOS.search(texto) or any(k in texto for k in [
        "petrobras", "eletrobras", "equatorial", "neoenergia",
        "energia elétrica", "setor elétrico", "mercado livre de energia",
        "leilão de transmissão", "leilão de energia", "leilão de baterias", "reserva de capacidade",
        "distribuidora de energia", "transmissão de energia", "geração de energia",
        "petróleo", "gás natural", "combustíveis", "pré-sal", "tarifa de energia",
    ]):
        return "energia"
    if any(k in texto for k in ["concessão", "concessões", "leilão", "outorga", "ppi", "pnd", "antt", "anac", "antaq", "rodovia", "ferrovia", "porto", "aeroporto", "hidrovia", "reequilíbrio"]):
        return "infra"
    return "outros"


def _parse_boletim_agencia_infra(html_content: str, base_url: str, published_str: str = "", max_atos_dou: int = 10) -> list:
    """
    Desmembra o boletim de assinantes da Agência iNFRA (iNFRA Transportes / Saneamento & Cidades e iNFRAEnergia) em:
    1) Reportagens exclusivas de abertura (#1, #2, #3, #4);
    2) Atos estratégicos selecionados do Diário Oficial (#Diario), Agenda Regulatória (#Agenda) e Fique de Olho (#Fique),
       já com os links oficiais desembrulhados (.gov.br / in.gov.br / agenciainfra.com).
    """
    if not html_content:
        return []
    soup = BeautifulSoup(html_content, "html.parser")
    for bar in soup.select("#archiveBar, #awesomewrap, script, style"):
        bar.decompose()

    itens = []
    header_txt = soup.get_text(" ", strip=True)[:500].lower()
    escopo = "iNFRAEnergia" if "infraenergia" in header_txt else "iNFRA Transportes"
    fonte_label = f"Agência iNFRA ({escopo})"

    blocos_td = soup.select(".mcnTextContent")
    if not blocos_td:
        blocos_td = [soup]

    rep_idx = 0
    atos_candidatos = []
    atos_vistos = set()

    palavras_chave_atos = (
        "mpor", "portos e aeroportos", "ministério dos transportes", "antaq", "anac", "antt",
        "ppi", "pnd", "evtea", "debênture", "reidi", "arrendamento", "concessão", "concessões",
        "reequilíbrio", "fmm", "marinha mercante", "saf", "probioqav", "tcu", "secexconsenso",
        "ferrovi", "rodovi", "portuári", "aeroport", "tup", "hidrovi", "bndes",
    )
    termos_rotina_ignorar = (
        "autorizou o diretor",
        "autoriza o afastamento",
        "viajar a ",
        "afastamento do país",
        "designa representantes",
        "consolida os membros titulares",
        "comissão gestora do plano diretor de logística",
    )
    termos_alta_prioridade = (
        "evtea", "debênture", "reidi", "ppi", "pnd", "portaria 530", "arrendamento",
        "concessão", "concessões", "leilão", "reequilíbrio", "consulta pública",
        "audiência pública", "tomada de subsídios", "saf", "probioqav", "tcu",
        "acórdão", "decreto", "tarif",
    )

    for td in blocos_td:
        td_copy = BeautifulSoup(str(td), "html.parser")
        for br in td_copy.find_all("br"):
            br.replace_with("\n")
        for blk in td_copy.find_all(["p", "div", "h1", "h2", "h3", "h4", "li"]):
            blk.insert_before("\n")
            blk.insert_after("\n")
        linhas = [re.sub(r"[ \t\xa0]+", " ", ln).strip() for ln in td_copy.get_text().splitlines()]
        linhas = [ln for ln in linhas if ln]

        # 1. Reportagem principal em CAIXA ALTA
        tit_cand = None
        inicio_idx = 0
        for i, ln in enumerate(linhas):
            if (
                len(ln) >= 28
                and ln.isupper()
                and not ln.startswith("TRAMITAÇÃO DE PROPOSTAS")
                and not ln.startswith("NOVAS PROPOSTAS")
                and "AGÊNCIA INFRA" not in ln
            ):
                tit_cand = ln
                inicio_idx = i + 1
                break

        if tit_cand:
            rep_idx += 1
            paragrafos = []
            for ln in linhas[inicio_idx:]:
                if "voltar para o topo" in ln.lower():
                    break
                if "da agência infra" in ln.lower() and len(ln) < 95:
                    continue
                if len(ln) > 45:
                    paragrafos.append(ln)
                if len(" ".join(paragrafos)) >= 390:
                    break
            resumo = " ".join(paragrafos)[:430].strip()
            if resumo:
                titulo_limpo = _formatar_titulo_caixa_alta(tit_cand)
                vert = _classificar_vertical_boletim(titulo_limpo, resumo)
                if vert == "outros" and escopo == "iNFRAEnergia":
                    vert = "energia"
                itens.append({
                    "title": titulo_limpo,
                    "link": f"{base_url}#{rep_idx}",
                    "published": published_str,
                    "source": fonte_label,
                    "summary": resumo,
                    "vertical_original": vert,
                })

        # 2. Itens estruturados de Diário Oficial (#Diario), Agenda e Fique de Olho (#Fique)
        raw_td_html = str(td)
        fragmentos_html = re.split(r"(?:<br\s*/?>\s*){1,}|</p>|<p[^>]*>", raw_td_html, flags=re.I)
        for frag in fragmentos_html:
            if "<strong>" not in frag.lower() and "<b>" not in frag.lower():
                continue
            f_soup = BeautifulSoup(frag, "html.parser")
            strong = f_soup.find(["strong", "b"])
            if not strong:
                continue
            topico = strong.get_text(" ", strip=True).strip(" -–—:")
            if not topico or len(topico) > 45 or len(topico) < 3:
                continue
            txt_item = re.sub(r"\s+", " ", f_soup.get_text(" ", strip=True)).strip()
            if not txt_item.startswith(topico) or " - " not in txt_item[: len(topico) + 6]:
                continue
            if len(txt_item) < 70 or len(txt_item) > 950:
                continue
            if topico.lower() in (
                "lula", "george santoro", "tomé franca", "dario durigan",
                "vladimir lima", "alexandre silveira", "não publicado",
                "imagens", "artes", "spam", "importante",
            ):
                continue
            txt_low = txt_item.lower()
            if any(ign in txt_low for ign in termos_rotina_ignorar):
                continue
            if not (any(k in txt_low for k in palavras_chave_atos) or _RE_ENERGIA_TERMOS_CURTOS.search(txt_low)):
                continue
            if txt_item in atos_vistos:
                continue
            atos_vistos.add(txt_item)

            link_ato = None
            for a in f_soup.find_all("a", href=True):
                href = a["href"].strip()
                if href.startswith("https://") and "list-manage.com" not in href and "mailchi.mp" not in href:
                    link_ato = href
                    break
            if not link_ato:
                link_ato = f"{base_url}#Diario-{len(atos_vistos)}"

            corpo_ato = txt_item.split(" - ", 1)[-1].strip()
            primeira_frase = corpo_ato.split(". ")[0].strip()
            titulo_ato = f"[{topico}] {primeira_frase}"
            if len(titulo_ato) > 130:
                titulo_ato = titulo_ato[:127] + "..."

            score_prioridade = sum(2 for k in termos_alta_prioridade if k in txt_low)
            if "mpor" in txt_low or "antaq" in txt_low or "anac" in txt_low or "antt" in txt_low:
                score_prioridade += 3

            vert = _classificar_vertical_boletim(titulo_ato, txt_item)
            atos_candidatos.append((
                score_prioridade,
                {
                    "title": titulo_ato,
                    "link": link_ato,
                    "published": published_str,
                    "source": f"{fonte_label} — DOU & Radar",
                    "summary": txt_item[:430],
                    "vertical_original": vert,
                },
            ))

    # Seleciona os atos de maior prioridade estratégica para não inflar excessivamente o lote
    atos_candidatos.sort(key=lambda x: x[0], reverse=True)
    for _, item_ato in atos_candidatos[:max_atos_dou]:
        itens.append(item_ato)

    return itens


def _fetch_agencia_infra_mailchimp_fallback(when="24h") -> list:
    """
    Fallback HTTPS (porta 443) para ler e desmembrar as edições recentes do boletim de assinantes
    da Agência iNFRA mesmo quando a máquina local estiver sob bloqueio de firewall na porta 993 (IMAP).
    """
    horas_janela = 84 if when == "72h" else 36
    limite_dt = datetime.now(timezone.utc) - timedelta(hours=horas_janela)
    feed_url = "https://us14.campaign-archive.com/feed?u=d460dd1bcf9ba0ae040e1fc0f&id=849973d069"
    itens_extraidos = []

    try:
        r = requests.get(feed_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10, verify=False)
        if r.status_code != 200:
            return []
        feed = feedparser.parse(r.content)
        for entry in feed.entries[:6]:
            title = entry.get("title", "")
            link = (entry.get("link") or "").split("?")[0].strip()
            pub_str = entry.get("published", "")
            if not link.startswith("https://mailchi.mp/"):
                continue
            if "degustação" in title.lower() or "nova fase" in title.lower():
                continue
            try:
                dt_pub = parsedate_to_datetime(pub_str)
                if dt_pub.tzinfo is None:
                    dt_pub = dt_pub.replace(tzinfo=timezone.utc)
                if dt_pub < limite_dt:
                    continue
            except Exception:
                pass

            r_ed = requests.get(link, headers={"User-Agent": "Mozilla/5.0"}, timeout=10, verify=False)
            if r_ed.status_code == 200:
                itens_ed = _parse_boletim_agencia_infra(r_ed.text, link, pub_str, max_atos_dou=8)
                itens_extraidos.extend(itens_ed)
    except Exception as e:
        print(f"   [Aviso] Falha no fallback HTTPS do boletim Agência iNFRA: {e}")

    return itens_extraidos


_NEWSLETTER_PUBLIC_HOSTS_BY_SENDER = {
    "capitalreset": {"capitalreset.uol.com.br", "capitalreset.com", "www.capitalreset.com"},
    "jota.info": {"jota.info", "www.jota.info"},
    "cnseg": {"cnseg.org.br", "www.cnseg.org.br"},
    "noticiasseguro": {"noticiasdoseguro.org.br", "www.noticiasdoseguro.org.br"},
    "portalbenews": {"portalbenews.com.br", "www.portalbenews.com.br"},
    "benews": {"portalbenews.com.br", "www.portalbenews.com.br"},
    "mckinsey.com": {"mckinsey.com", "www.mckinsey.com"},
    "a16z": {"a16z.news", "www.a16z.news", "a16z.com", "www.a16z.com"},
    "substack.com": {"substack.com", "www.substack.com"},
    "jeffsu.org": {"jeffsu.org", "www.jeffsu.org"},
    "environmental-finance.com": {"environmental-finance.com", "www.environmental-finance.com"},
    "cfainstitute.org": {"cfainstitute.org", "www.cfainstitute.org", "rpc.cfainstitute.org"},
    "garp.com": {"garp.com", "www.garp.com", "garp.org", "www.garp.org"},
    "valor.globo.com": {"valor.globo.com"},
    "estadao.com.br": {"estadao.com.br", "www.estadao.com.br"},
    "folha.uol.com.br": {"folha.uol.com.br", "www1.folha.uol.com.br"},
    "oglobo.globo.com": {"oglobo.globo.com"},
}

_TRACKING_QUERY_PARAMS = {
    "s_cid", "cid", "qs", "stcr", "hlkid", "hctky", "hdpid", "fbclid", "gclid",
    "mc_cid", "mc_eid", "mkt_tok", "account_id", "email", "subscriber_id",
    "ref", "trk", "source", "campaign", "campaign_id", "oly_anon_id", "oly_enc_id",
    "vero_conv", "vero_id", "pt", "ct", "mt", "referrer",
}

_STOPWORDS_NEWSLETTER = {
    "para", "como", "sobre", "entre", "apos", "pelo", "pela", "pelos", "pelas",
    "mais", "menos", "pode", "podem", "entra", "entram", "esta", "estao", "isso",
    "esse", "essa", "aqui", "onde", "quando", "with", "from", "that", "this",
    "into", "your", "their", "have", "will", "what", "about", "after", "before",
}

_CTAS_LEITURA_NEWSLETTER = (
    "leia mais",
    "leia a reportagem completa",
    "leia a materia completa",
    "leia na integra",
    "read the full article",
    "read the article",
    "read more",
)

_TERMOS_ADMIN_NEWSLETTER = (
    "unsubscribe", "cancelar assinatura", "privacy policy", "manage subscriptions",
    "update my preferences", "contact us", "alimentado por beehiiv", "meuestadao",
    "whatsapp", "ir para newsletters", "copyright", "app store", "google play",
    "facebook", "instagram", "youtube", "linkedin", "tiktok", "podcast",
    "wechat", "weibo", "gostei", "nao gostei", "inscreva-se", "clique aqui",
    "ver mais quadrinhos", "os melhores livros", "veja receita",
)

ULTIMOS_LINKS_NEWSLETTER_BLOQUEADOS = []


def obter_links_newsletter_bloqueados():
    """Retorna cópia dos itens de newsletter descartados por falta de link público (A-081)."""
    return [dict(it) for it in ULTIMOS_LINKS_NEWSLETTER_BLOQUEADOS]


def limpar_links_newsletter_bloqueados():
    """Esvazia a lista de itens de newsletter bloqueados no início de uma nova coleta (A-081 r2)."""
    ULTIMOS_LINKS_NEWSLETTER_BLOQUEADOS.clear()


def _hosts_publicos_para_remetente(remetente: str) -> set:
    rem_low = (remetente or "").lower()
    hosts = set()
    for chave, cj in _NEWSLETTER_PUBLIC_HOSTS_BY_SENDER.items():
        if chave in rem_low:
            hosts.update(cj)
    return hosts


def _normalizar_texto_newsletter(texto: str) -> str:
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFD", (texto or "").lower())
        if unicodedata.category(c) != "Mn"
    )
    return re.sub(r"[^a-z0-9]+", " ", sem_acento).strip()


def _extrair_titulo_alvo_assunto(assunto: str) -> str:
    s = (assunto or "").strip()
    if "|" in s:
        partes = [p.strip() for p in s.split("|") if p.strip()]
        if len(partes) >= 2 and len(partes[1]) >= 12:
            s = partes[1]
    return s


def _palavras_chave_newsletter(texto: str) -> list:
    toks = _normalizar_texto_newsletter(texto).split()
    return [t for t in toks if len(t) >= 4 and t not in _STOPWORDS_NEWSLETTER]


def _score_correspondencia_assunto(titulo_alvo: str, texto_candidato: str) -> float:
    from difflib import SequenceMatcher
    n_alvo = _normalizar_texto_newsletter(titulo_alvo)
    n_cand = _normalizar_texto_newsletter(texto_candidato)
    if not n_alvo or not n_cand:
        return 0.0
    if n_alvo == n_cand:
        return 1.0
    if n_alvo in n_cand and len(n_alvo) >= 15:
        return 0.95
    seq = SequenceMatcher(None, n_alvo, n_cand).ratio()
    kws_alvo = _palavras_chave_newsletter(titulo_alvo)
    if not kws_alvo:
        return seq
    hits = sum(1 for kw in kws_alvo if kw in n_cand)
    frac = hits / len(kws_alvo)
    return max(seq, 0.5 * seq + 0.5 * frac)


def _score_slug_url_assunto(titulo_alvo: str, url: str) -> tuple:
    parsed = urllib.parse.urlparse(url or "")
    slug_norm = _normalizar_texto_newsletter(parsed.path or "")
    kws = _palavras_chave_newsletter(titulo_alvo)
    if not slug_norm or not kws:
        return (0.0, 0)
    hits = sum(1 for kw in kws if kw in slug_norm)
    return (hits / len(kws), hits)


def _limpar_parametros_rastreamento_url(url: str) -> str:
    if not url or not isinstance(url, str):
        return ""
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme != "https" or not parsed.hostname:
        return ""
    if parsed.query:
        pares = urllib.parse.parse_qsl(parsed.query, keep_blank_values=False)
        mantidos = []
        for k, v in pares:
            kl = k.lower().strip()
            if kl.startswith(("utm_", "__", "campaign", "oly_", "vero_")) or kl in _TRACKING_QUERY_PARAMS:
                continue
            mantidos.append((k, v))
        nova_query = urllib.parse.urlencode(mantidos, doseq=True)
    else:
        nova_query = ""
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path, parsed.params, nova_query, ""))


def _eh_link_administrativo_newsletter(texto_ancora: str, url: str) -> bool:
    t_norm = _normalizar_texto_newsletter(texto_ancora)
    url_low = (url or "").lower()
    if any(p in url_low for p in ("/u/", "/unsubscribe", "/privacy", "/homefeed", "/contact-us", "/about-us/", "apple-store", "play.google", "beehiivstatus.com")):
        return True
    if t_norm in ("", "imagem", "chat", "mensagem", "in", "tw", "fb", "insta", "x"):
        return True
    if t_norm.startswith("imagem ") and any(
        rs in t_norm for rs in ("facebook", "instagram", "linkedin", "youtube", "tiktok", "podcast", "wechat", "weibo", "app store", "google play", "logo", "estadao", "mckinsey", "gostei")
    ):
        return True
    if any(adm in t_norm for adm in _TERMOS_ADMIN_NEWSLETTER):
        return True
    return False


def _extrair_candidatos_links_newsletter(html_content: str) -> list:
    candidatos = []
    if not html_content:
        return candidatos
    soup = BeautifulSoup(html_content, "html.parser")
    for a in soup.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if not href.startswith("https://"):
            continue
        host = (urllib.parse.urlparse(href).hostname or "").lower()
        if not host or host == "mail.google.com":
            continue
        texto = a.get_text(" ", strip=True)
        candidatos.append({"url": href, "host": host, "texto": texto, "origem": "anchor"})

    # Comentários condicionais do Outlook (ex.: CFA Institute <!--[if mso]><v:roundrect href="https://..."><![endif]-->)
    for m_com in re.finditer(r"<!--\[if[^\]]*\]>(.*?)<!\[endif\]-->", html_content, flags=re.I | re.S):
        bloco = m_com.group(1)
        for m_href in re.finditer(r'href\s*=\s*["\'](https://[^"\']+)["\']', bloco, flags=re.I):
            href = m_href.group(1).strip()
            host = (urllib.parse.urlparse(href).hostname or "").lower()
            if not host or host == "mail.google.com":
                continue
            candidatos.append({"url": href, "host": host, "texto": "", "origem": "mso_comment"})
    return candidatos


def _seguir_um_redirecionamento_newsletter(url: str, timeout: int = 5):
    """Segue exatamente UM redirecionamento (sem cookies, timeout curto) e retorna o Location absoluto ou None."""
    try:
        sess = requests.Session()
        sess.cookies.clear()
        headers = {"User-Agent": "Mozilla/5.0"}
        resp = sess.head(url, headers=headers, allow_redirects=False, timeout=timeout)
        if resp.status_code in (400, 403, 405, 501):
            resp.close()
            resp = sess.get(url, headers=headers, allow_redirects=False, timeout=timeout, stream=True)
        try:
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = (resp.headers.get("Location") or "").strip()
                if loc:
                    return urllib.parse.urljoin(url, loc)
            return None
        finally:
            resp.close()
    except Exception:
        return None


def resolver_link_newsletter(html_content: str, assunto: str, remetente: str, seguidor_redirect=None) -> dict:
    """
    Aplica a regra de escolha de link para newsletters do Gmail (Decisões 70 e 94, Pacote A-081):
      1) Link público direto no corpo (ou comentário condicional MSO) cujo host é o site público do remetente
         e corresponde ao assunto (âncora ou slug), removendo parâmetros de rastreamento;
      2) Se só houver link de rastreamento correspondente ao assunto (ou CTA único de leitura), seguir UM
         redirecionamento sem cookies com timeout curto; aceitar apenas se o destino final for host público
         do remetente, removendo parâmetros;
      3) Senão, bloquear o item com motivo 'link_newsletter_bloqueado' (nunca mail.google.com).
    """
    hosts_publicos = _hosts_publicos_para_remetente(remetente)
    titulo_alvo = _extrair_titulo_alvo_assunto(assunto)
    candidatos = _extrair_candidatos_links_newsletter(html_content)
    seguir = seguidor_redirect or _seguir_um_redirecionamento_newsletter

    if not hosts_publicos or not candidatos:
        return {
            "link": None,
            "regra": "regra_3_bloqueado",
            "link_original": None,
            "motivo": "link_newsletter_bloqueado",
            "host_destino_recusado": None,
        }

    # Regra 1: link público direto no corpo correspondente ao assunto
    melhor_r1 = None
    melhor_score_r1 = 0.0
    for c in candidatos:
        if c["host"] not in hosts_publicos:
            continue
        if c["origem"] == "anchor" and _eh_link_administrativo_newsletter(c["texto"], c["url"]):
            continue
        sc_anc = _score_correspondencia_assunto(titulo_alvo, c["texto"])
        sc_slug, hits_slug = _score_slug_url_assunto(titulo_alvo, c["url"])
        sc = sc_anc if c["origem"] == "anchor" else max(sc_anc, sc_slug)
        valido = (sc >= 0.45) or (c["origem"] == "mso_comment" and hits_slug >= 2)
        if valido and sc > melhor_score_r1:
            melhor_score_r1 = sc
            melhor_r1 = c

    if melhor_r1:
        url_limpa = _limpar_parametros_rastreamento_url(melhor_r1["url"])
        if url_limpa:
            return {
                "link": url_limpa,
                "regra": "regra_1_link_publico_corpo",
                "link_original": melhor_r1["url"],
                "motivo": None,
                "host_destino_recusado": None,
            }

    # Regra 2a: link de rastreamento cujo texto âncora corresponde ao assunto
    melhor_r2 = None
    melhor_score_r2 = 0.0
    ctas_leitura = []
    for c in candidatos:
        if c["origem"] != "anchor":
            continue
        if _eh_link_administrativo_newsletter(c["texto"], c["url"]):
            continue
        sc = _score_correspondencia_assunto(titulo_alvo, c["texto"])
        if sc >= 0.45 and sc > melhor_score_r2:
            melhor_score_r2 = sc
            melhor_r2 = c
        t_norm = _normalizar_texto_newsletter(c["texto"])
        if any(cta in t_norm for cta in _CTAS_LEITURA_NEWSLETTER):
            ctas_leitura.append(c)

    if melhor_r2:
        dest = seguir(melhor_r2["url"])
        host_recusado = None
        if dest and isinstance(dest, str):
            dest_host = (urllib.parse.urlparse(dest).hostname or "").lower()
            if dest.startswith("https://") and dest_host in hosts_publicos:
                url_limpa = _limpar_parametros_rastreamento_url(dest)
                if url_limpa:
                    return {
                        "link": url_limpa,
                        "regra": "regra_2_redirect_unico",
                        "link_original": melhor_r2["url"],
                        "motivo": None,
                        "host_destino_recusado": None,
                    }
            elif dest_host:
                host_recusado = dest_host
        return {
            "link": None,
            "regra": "regra_3_bloqueado",
            "link_original": melhor_r2["url"],
            "motivo": "link_newsletter_bloqueado",
            "host_destino_recusado": host_recusado,
        }

    # Regra 2b: CTA de leitura quando o e-mail não repete o assunto como âncora
    if ctas_leitura:
        # Conta links editoriais não-administrativos para distinguir e-mail de artigo único vs boletim multi-matérias
        editoriais = [c for c in candidatos if c["origem"] == "anchor" and not _eh_link_administrativo_newsletter(c["texto"], c["url"])]
        eh_artigo_unico = len(editoriais) <= 2
        cand_cta = ctas_leitura[0]
        dest = seguir(cand_cta["url"])
        host_recusado = None
        if dest and isinstance(dest, str):
            dest_host = (urllib.parse.urlparse(dest).hostname or "").lower()
            if dest.startswith("https://") and dest_host in hosts_publicos:
                sc_slug, hits_slug = _score_slug_url_assunto(titulo_alvo, dest)
                if eh_artigo_unico or sc_slug >= 0.35 or hits_slug >= 2:
                    url_limpa = _limpar_parametros_rastreamento_url(dest)
                    if url_limpa:
                        return {
                            "link": url_limpa,
                            "regra": "regra_2_redirect_unico_cta",
                            "link_original": cand_cta["url"],
                            "motivo": None,
                            "host_destino_recusado": None,
                        }
            elif dest_host:
                host_recusado = dest_host
        return {
            "link": None,
            "regra": "regra_3_bloqueado",
            "link_original": cand_cta["url"],
            "motivo": "link_newsletter_bloqueado",
            "host_destino_recusado": host_recusado,
        }

    return {
        "link": None,
        "regra": "regra_3_bloqueado",
        "link_original": None,
        "motivo": "link_newsletter_bloqueado",
        "host_destino_recusado": None,
    }


def fetch_gmail_imap_newsletters(when="24h", max_items=35):
    """
    Lê newsletters recentes no Gmail diretamente via IMAP SSL (porta 993) em modo readonly:
    - Alcança tanto e-mails não lidos quanto já lidos;
    - Quando encontra boletins da Agência iNFRA (infrajornalismo@agenciainfra.com), busca a versão
      web limpa (mailchi.mp) e desmembra cada reportagem exclusiva (#1, #2, #3) e os atos estratégicos
      do DOU / Agenda / Fique de Olho com links oficiais desembrulhados;
    - Quando executado em rede corporativa local com porta 993 bloqueada, aciona automaticamente
      o fallback HTTPS (porta 443) sem interromper a execução.
    """
    limpar_links_newsletter_bloqueados()
    user = os.getenv("GMAIL_USER", "").strip()
    password = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    if not user or not password:
        # DESATIVADO: boletim de assinante da Agencia iNFRA (conteudo pago) nao e fonte do clipping.
        # return _fetch_agencia_infra_mailchimp_fallback(when=when)
        return []

    dias_busca = 4 if when == "72h" else 2
    itens_coletados = []
    extraiu_agencia_infra_imap = False

    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(5)
    try:
        M = imaplib.IMAP4_SSL("imap.gmail.com", 993)
        M.login(user, password)

        # Seleciona a caixa Todos os e-mails (All Mail) para alcançar todas as abas e mensagens já lidas
        status, folders = M.list()
        mailbox = "INBOX"
        if status == "OK" and folders:
            for f in folders:
                f_str = f.decode("utf-8", errors="replace")
                if "\\All" in f_str or "Todos" in f_str or "All Mail" in f_str:
                    m = re.search(r'"([^"]+)"$', f_str)
                    if m:
                        mailbox = m.group(1)
                        break

        M.select(f'"{mailbox}"', readonly=True)

        # Busca mensagens recentes dos remetentes monitorados
        typ, data = M.uid("SEARCH", "X-GM-RAW", f'"newer_than:{dias_busca}d"')
        uids = data[0].split() if (typ == "OK" and data and data[0]) else []

        # Processa das mais recentes para as mais antigas (limite de segurança de 80 cabeçalhos)
        for uid in reversed(uids[-80:]):
            typ_h, hdr_data = M.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
            if typ_h != "OK" or not hdr_data or not hdr_data[0]:
                continue
            raw_hdr = hdr_data[0][1]
            msg_hdr = email.message_from_bytes(raw_hdr)
            frm = _decodificar_header_email(msg_hdr.get("From", ""))
            subj = _decodificar_header_email(msg_hdr.get("Subject", ""))
            dt_str = _decodificar_header_email(msg_hdr.get("Date", ""))

            frm_low = frm.lower()
            if not any(dom in frm_low for dom in GMAIL_ALLOWED_SENDERS):
                continue
            if any(w in subj.lower() for w in ["agradecemos por escolher", "pedido foi recebido", "recebemos o seu cadastro", "senha", "fatura"]):
                continue

            # Baixa o corpo completo apenas para os remetentes aprovados na allowlist
            typ_b, body_data = M.uid("FETCH", uid, "(RFC822)")
            if typ_b != "OK" or not body_data or not body_data[0]:
                continue
            msg_full = email.message_from_bytes(body_data[0][1])

            text_parts = []
            html_parts = []
            for part in msg_full.walk():
                ctype = part.get_content_type()
                cdisp = str(part.get("Content-Disposition") or "")
                if "attachment" in cdisp.lower():
                    continue
                if ctype == "text/plain":
                    payload = part.get_payload(decode=True)
                    if payload:
                        charset = part.get_content_charset() or "utf-8"
                        text_parts.append(payload.decode(charset, errors="replace"))
                elif ctype == "text/html":
                    payload = part.get_payload(decode=True)
                    if payload:
                        charset = part.get_content_charset() or "utf-8"
                        html_parts.append(payload.decode(charset, errors="replace"))

            full_txt = "\n".join(text_parts)
            full_html = "\n".join(html_parts)

            # Tratamento especializado para os boletins de assinantes da Agência iNFRA
            # DESATIVADO (04/11/2026): boletim de assinante da Agencia iNFRA (conteudo pago) nao e fonte do clipping; codigo mantido so para estudo comparativo local.
            # if "agenciainfra.com" in frm_low:
            #     m_mc = re.search(r"https://mailchi\.mp/[a-zA-Z0-9_/\-]+", full_txt + " " + full_html)
            #     if m_mc:
            #         clean_mc_url = m_mc.group(0).strip()
            #         html_para_parse = full_html
            #         try:
            #             r_mc = requests.get(clean_mc_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=8, verify=False)
            #             if r_mc.status_code == 200 and len(r_mc.text) > 5000:
            #                 html_para_parse = r_mc.text
            #         except Exception:
            #             pass
            #         itens_infra = _parse_boletim_agencia_infra(html_para_parse, clean_mc_url, dt_str, max_atos_dou=8)
            #         if itens_infra:
            #             itens_coletados.extend(itens_infra)
            #             extraiu_agencia_infra_imap = True
            #             continue
            if "agenciainfra.com" in frm_low:
                continue  # salvaguarda: nunca processar e-mails da Agencia iNFRA

            # Demais newsletters (Reset News, JOTA, CNseg, McKinsey, a16z, Substack, Estadão, CFA, etc.)
            resumo_limpo = clean_html(full_html or full_txt)
            # Remove cabeçalhos genéricos de 'View in browser' do início do resumo
            resumo_limpo = re.sub(r"^(View this email in your browser|Ver no navegador|Read online)\s*", "", resumo_limpo, flags=re.I)

            res_link = resolver_link_newsletter(full_html, subj, frm)
            link_ext = res_link.get("link") or ""
            sender_clean = re.sub(r"<[^>]+>", "", frm).replace('"', "").strip() or "Newsletter"
            if not link_ext:
                ULTIMOS_LINKS_NEWSLETTER_BLOQUEADOS.append({
                    "title": subj,
                    "link": "",
                    "published": dt_str,
                    "source": f"{sender_clean} (Newsletter Gmail)",
                    "vertical_original": "newsletter",
                    "motivo": "link_newsletter_bloqueado",
                    "regra": res_link.get("regra") or "regra_3_bloqueado",
                    "host_destino_recusado": res_link.get("host_destino_recusado"),
                })
                continue

            vert = _classificar_vertical_boletim(subj, resumo_limpo[:450])
            itens_coletados.append({
                "title": subj,
                "link": link_ext,
                "published": dt_str,
                "source": f"{sender_clean} (Newsletter Gmail)",
                "summary": resumo_limpo[:450],
                "vertical_original": vert,
            })

            if len(itens_coletados) >= max_items:
                break

        M.logout()
    except Exception as e:
        print(f"   [Info] IMAP 993 indisponível nesta rede ({type(e).__name__}) — acionando fallback HTTPS 443.")
        # DESATIVADO: boletim de assinante da Agencia iNFRA (conteudo pago) nao e fonte do clipping.
        # itens_fallback_infra = _fetch_agencia_infra_mailchimp_fallback(when=when)
        itens_fallback_infra = []
        itens_fallback_atom = fetch_gmail_newsletters(max_items=15)
        return itens_fallback_infra + itens_fallback_atom
    finally:
        socket.setdefaulttimeout(old_timeout)

    # DESATIVADO: boletim de assinante da Agencia iNFRA (conteudo pago) nao e fonte do clipping.
    # if not extraiu_agencia_infra_imap:
    #     itens_coletados.extend(_fetch_agencia_infra_mailchimp_fallback(when=when))

    return itens_coletados


def fetch_gmail_newsletters(max_items=12):
    """
    Lê newsletters recentes no Gmail via canal HTTPS Atom (porta 443).
    Não sofre bloqueio de firewall na porta 993/IMAP.
    """
    limpar_links_newsletter_bloqueados()
    user = os.getenv("GMAIL_USER", "").strip()
    password = os.getenv("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    if not user or not password:
        return []

    tags = ["", "important", "^smartlabel_notification", "clipping"]
    seen_ids = set()
    newsletters = []

    for tag in tags:
        url = f"https://mail.google.com/mail/feed/atom/{tag}" if tag else "https://mail.google.com/mail/feed/atom"
        try:
            r = requests.get(url, auth=(user, password), timeout=8)
            if r.status_code != 200:
                continue
            feed = feedparser.parse(r.content)
            for entry in feed.entries:
                eid = entry.get("id", entry.get("link", ""))
                if eid in seen_ids:
                    continue
                author = entry.get("author_detail", {})
                sender_name = author.get("name", "Newsletter")
                sender_email = author.get("email", "").lower()

                if not any(domain in sender_email for domain in GMAIL_ALLOWED_SENDERS):
                    continue

                # Ignora e-mails administrativos de assinatura/cadastro
                title = entry.get("title", "")
                if any(w in title.lower() for w in ["agradecemos por escolher", "pedido foi recebido", "senha", "fatura"]):
                    continue

                seen_ids.add(eid)
                summary_raw = entry.get("summary", "")
                summary = clean_html(summary_raw)
                # Nunca publica link mail.google.com (Decisões 70 e 94, A-081): só aceita se houver URL pública do remetente no corpo
                hosts_pub = _hosts_publicos_para_remetente(sender_email)
                link_publico = ""
                for m_url in re.finditer(r"https://[^\s\"'<>]+", summary_raw or ""):
                    cand_u = m_url.group(0).rstrip(".,;)")
                    cand_h = (urllib.parse.urlparse(cand_u).hostname or "").lower()
                    if cand_h in hosts_pub and cand_h != "mail.google.com":
                        link_publico = _limpar_parametros_rastreamento_url(cand_u)
                        if link_publico:
                            break
                if not link_publico:
                    ULTIMOS_LINKS_NEWSLETTER_BLOQUEADOS.append({
                        "title": title,
                        "link": "",
                        "published": entry.get("issued", entry.get("published", "")),
                        "source": f"{sender_name} (Newsletter Gmail)",
                        "vertical_original": "newsletter",
                        "motivo": "link_newsletter_bloqueado",
                        "regra": "regra_3_bloqueado_atom",
                        "host_destino_recusado": None,
                    })
                    continue

                newsletters.append({
                    "title": title,
                    "link": link_publico,
                    "published": entry.get("issued", entry.get("published", "")),
                    "source": f"{sender_name} (Newsletter Gmail)",
                    "summary": summary[:450],
                    "vertical_original": "newsletter",
                })
                if len(newsletters) >= max_items:
                    return newsletters
        except Exception as e:
            print(f"   [Aviso] Falha ao consultar aba Gmail '{tag or 'inbox'}': {e}")

    return newsletters


def _carregar_queries_estatais(tamanho_bloco=2):
    """
    Carrega os termos de busca das empresas estatais vinculadas ao MPOR (`vinculo == 'vinculada_mpor'`)
    a partir de clipping/termos_estatais.json (Decisões 57, 64, 106, 108 e 109), agrupando-os em
    blocos para compor extra_vip_queries sem termos fixos no código.
    """
    caminho = os.path.join(os.path.dirname(os.path.abspath(__file__)), "termos_estatais.json")
    if not os.path.exists(caminho):
        print(f"   [Aviso] Lista de estatais não encontrada em {caminho}; buscas de estatais desativadas.")
        return []
    try:
        with open(caminho, "r", encoding="utf-8") as f:
            dados = json.load(f)
        termos = []
        for ent in dados.get("entidades", []):
            if (ent.get("vinculo") or "vinculada_mpor") != "vinculada_mpor":
                continue
            t = (ent.get("termos_busca") or "").strip()
            if not t:
                continue
            if t.startswith("(") and t.endswith(")"):
                t = t[1:-1].strip()
            if t:
                termos.append(t)
        queries_blocos = []
        for i in range(0, len(termos), max(1, int(tamanho_bloco))):
            bloco = termos[i : i + max(1, int(tamanho_bloco))]
            if bloco:
                queries_blocos.append("(" + " OR ".join(bloco) + ")")
        return queries_blocos
    except Exception as e:
        print(f"   [Aviso] Falha ao ler lista de estatais ({caminho}): {type(e).__name__}")
        return []


_CONTEXTO_ESTATAIS_DELEGADAS_FATOS = (
    "(porto OR contrato OR arrendamento OR leilão OR obra OR dragagem OR tarifa OR diretoria OR investimento)"
)

_CONTEXTO_ESTATAIS_DELEGADAS_APURACAO = (
    '("Polícia Federal" OR "Ministério Público" OR TCU OR CGU OR inquérito OR fraude OR improbidade OR liminar) '
    "-tráfico -drogas -cocaína"
)


def _carregar_queries_estatais_delegadas(caminho_json=None):
    """
    Monta no máximo 8 consultas curtas (<28 palavras sem contar OR) para as autoridades portuárias
    delegadas (`vinculo == 'porto_delegado'`) lidas de clipping/termos_estatais.json (Decisões 106,
    108 e 109, A-098): 5 blocos regionais de fatos concretos + 3 blocos de apuração.
    Retorna lista de tuplas (tipo, nome, query_str).
    """
    caminho = caminho_json or os.path.join(os.path.dirname(os.path.abspath(__file__)), "termos_estatais.json")
    if not os.path.exists(caminho):
        return []
    try:
        with open(caminho, "r", encoding="utf-8") as f:
            dados = json.load(f)
    except Exception as e:
        print(f"   [Aviso] Falha ao ler autoridades delegadas ({caminho}): {type(e).__name__}")
        return []

    ordem_fatos = ("sul_pr_rs", "sul_sc", "ne", "se_n_sp_ro", "se_n_ap_am")
    ordem_apuracao = ("sul_pr_rs", "sul_sc", "ne_se_n")
    por_bloco_fatos = {b: [] for b in ordem_fatos}
    por_bloco_apur = {b: [] for b in ordem_apuracao}

    def _limpar_termo(t_raw):
        t = (t_raw or "").strip()
        if t.startswith("(") and t.endswith(")"):
            t = t[1:-1].strip()
        return t

    for ent in dados.get("entidades", []):
        if (ent.get("vinculo") or "") != "porto_delegado":
            continue
        t = _limpar_termo(ent.get("termos_busca"))
        if not t:
            continue
        bf = (ent.get("bloco_fatos") or "").strip()
        if bf in por_bloco_fatos:
            por_bloco_fatos[bf].append(t)
        ba = (ent.get("bloco_apuracao") or "").strip()
        if ba in por_bloco_apur:
            por_bloco_apur[ba].append(t)

    consultas = []
    for bf in ordem_fatos:
        termos_b = por_bloco_fatos[bf]
        if not termos_b:
            continue
        q = f"({' OR '.join(termos_b)}) {_CONTEXTO_ESTATAIS_DELEGADAS_FATOS}"
        consultas.append(("estatais_delegadas_fatos", f"delegadas_fatos_{bf}", q))

    for ba in ordem_apuracao:
        termos_b = por_bloco_apur[ba]
        if not termos_b:
            continue
        # Em apuração, usa o primeiro termo citado de cada entidade quando o bloco completo passaria de 27 palavras
        q_full = f"({' OR '.join(termos_b)}) {_CONTEXTO_ESTATAIS_DELEGADAS_APURACAO}"
        if len([w for w in q_full.split() if w.upper() != "OR"]) < 28:
            q = q_full
        else:
            primarios = [t.split(" OR ")[0].strip() for t in termos_b]
            q = f"({' OR '.join(primarios)}) {_CONTEXTO_ESTATAIS_DELEGADAS_APURACAO}"
        consultas.append(("estatais_delegadas_apuracao", f"delegadas_apuracao_{ba}", q))

    return consultas[:8]


def fetch_estatais_delegadas_news(
    when="24h",
    margem_horas=None,
    pausa_seg=1.0,
    max_results=8,
    consultas_override=None,
    limpar_diagnostico=True,
):
    """
    Executa as até 8 consultas das autoridades portuárias delegadas (5 fatos + 3 apuração)
    com pausa de 1 s, isolamento de falha por consulta (HTTP 429/403/503, erro de rede ou feed
    bozo vazio interrompem apenas as consultas restantes das delegadas) e registro em
    ULTIMO_DIAGNOSTICO_ESTATAIS_DELEGADAS e ULTIMO_DIAGNOSTICO_VIP (A-098, Decisões 106/108/109).
    """
    import time

    if limpar_diagnostico:
        ULTIMO_DIAGNOSTICO_ESTATAIS_DELEGADAS.clear()

    consultas = list(consultas_override) if consultas_override is not None else _carregar_queries_estatais_delegadas()
    agora_utc = datetime.now(timezone.utc)
    margem = margem_horas if margem_horas is not None else calcular_margem_horas(when=when, agora_utc=agora_utc)
    limite_dt = agora_utc - timedelta(hours=margem)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    }

    resultados = []
    links_vistos = set()
    interromper = False
    motivo_interrupcao = ""

    for idx, item_q in enumerate(consultas):
        if len(item_q) == 4:
            tipo_q, nome_q, q_str, url_custom = item_q
        else:
            tipo_q, nome_q, q_str = item_q
            url_custom = None

        if interromper:
            ULTIMO_DIAGNOSTICO_ESTATAIS_DELEGADAS.append({
                "nome": nome_q,
                "tipo": tipo_q,
                "texto": q_str,
                "status_http": None,
                "lidos": 0,
                "entraram": 0,
                "erro": motivo_interrupcao,
                "pulada_por_falha_anterior": True,
            })
            continue

        if idx > 0 and pausa_seg and pausa_seg > 0:
            time.sleep(pausa_seg)

        encoded = urllib.parse.quote(f"{q_str} when:{when}")
        url = url_custom or f"https://news.google.com/rss/search?q={encoded}&hl=pt-BR&gl=BR&ceid=BR:pt-419"

        status_http = None
        lidos = 0
        entraram = 0
        erro_str = None
        itens_consulta = []

        try:
            try:
                resp = requests.get(url, headers=headers, timeout=15)
                status_http = resp.status_code
                raw_bytes = resp.content
            except requests.exceptions.SSLError:
                resp = requests.get(url, headers=headers, verify=False, timeout=15)
                status_http = resp.status_code
                raw_bytes = resp.content
            if status_http in (403, 429, 503):
                erro_str = f"HTTP {status_http}"
                interromper = True
                motivo_interrupcao = f"pulada apos {erro_str} em {nome_q}"
                print(f"   [Aviso] Estatais delegadas ({nome_q}): {erro_str}; interrompendo consultas restantes das delegadas.")
            elif status_http >= 400:
                erro_str = f"HTTP {status_http}"
                interromper = True
                motivo_interrupcao = f"pulada apos {erro_str} em {nome_q}"
                print(f"   [Aviso] Estatais delegadas ({nome_q}): {erro_str}; interrompendo consultas restantes das delegadas.")
            else:
                feed = feedparser.parse(raw_bytes)
                bozo = bool(getattr(feed, "bozo", False))
                entries = list(getattr(feed, "entries", []) or [])
                if bozo and not entries:
                    bozo_exc = getattr(feed, "bozo_exception", None)
                    erro_str = f"feed_bozo: {type(bozo_exc).__name__ if bozo_exc else 'desconhecido'}"
                    interromper = True
                    motivo_interrupcao = f"pulada apos {erro_str} em {nome_q}"
                    print(f"   [Aviso] Estatais delegadas ({nome_q}): {erro_str}; interrompendo consultas restantes das delegadas.")
                else:
                    lidos = len(entries)
                    for entry in entries:
                        source_obj = entry.get("source", {})
                        source = (source_obj.get("title") or "").strip()
                        source_href = (source_obj.get("href") or "").lower().strip()
                        title = (entry.get("title") or "").strip()
                        if not source and " - " in title:
                            source = title.split(" - ")[-1].strip()
                        if source_href and not source_href.startswith("https://"):
                            continue
                        if any(dom in source_href for dom in SOCIAL_MEDIA_BLOCKLIST):
                            continue
                        if source.lower() in ("instagram", "facebook", "tiktok", "threads"):
                            continue
                        src_low = source.lower()
                        tit_low = title.lower()
                        if any(b in src_low for b in PUBLI_FONTES_BLOCKLIST):
                            continue
                        if any(tit_low.startswith(b) or b in tit_low for b in PUBLI_TITULOS_BLOCKLIST):
                            continue
                        link = (entry.get("link") or "").strip()
                        if not link.startswith("https://news.google.com/"):
                            continue
                        published_raw = entry.get("published", "")
                        dt_pub = parsear_data_publicacao(published_raw)
                        if dt_pub is not None and dt_pub < limite_dt:
                            continue
                        item_dict = {
                            "title": title,
                            "link": link,
                            "published": published_raw,
                            "data_publicacao": dt_pub.astimezone(FUSO_BRT).strftime("%Y-%m-%d") if dt_pub else None,
                            "data_ilegivel": dt_pub is None,
                            "source": source or "Fonte Web",
                            "summary": clean_html(entry.get("summary", "")),
                            "vertical_original": "estatais",
                            "idioma": "pt",
                            "eh_pista": False,
                        }
                        itens_consulta.append(item_dict)
                        if link not in links_vistos:
                            links_vistos.add(link)
                            resultados.append(item_dict)
                            entraram += 1
                        if len(itens_consulta) >= max_results:
                            break
        except Exception as e:
            erro_str = f"{type(e).__name__}: {str(e)[:120]}"
            interromper = True
            motivo_interrupcao = f"pulada apos {type(e).__name__} em {nome_q}"
            print(f"   [Aviso] Estatais delegadas ({nome_q}): {erro_str}; interrompendo consultas restantes das delegadas.")

        _registrar_metrica_busca_aberta(tipo_q, q_str, itens_consulta)
        ULTIMO_DIAGNOSTICO_ESTATAIS_DELEGADAS.append({
            "nome": nome_q,
            "tipo": tipo_q,
            "texto": q_str,
            "status_http": status_http,
            "lidos": lidos,
            "entraram": entraram,
            "erro": erro_str,
            "pulada_por_falha_anterior": False,
        })

    return resultados


# Decisões 100 e 101 (A-096): termos depurados de apuração nas 7 estatais vinculadas
# e de governança/supervisão de estatais federais em geral.
TERMOS_APURACAO_ESTATAIS = (
    '("Polícia Federal" OR "operação policial" OR "Ministério Público" OR "MPF" OR "TCU" OR "CGU" '
    'OR "inquérito" OR "denúncia" OR "corrupção" OR "fraude" OR "improbidade" OR "decisão judicial" OR "liminar")'
)

QUERIES_GOVERNANCA_ESTATAIS = [
    # B1 (dividida em 2 blocos curtos para evitar IncompleteRead no Google News RSS)
    '("Secretaria de Coordenação e Governança das Empresas Estatais" OR "SISEST" OR "CGPAR")',
    '("SEST" ("empresas estatais" OR "estatais federais" OR governança OR CGPAR OR SISEST) -SENAT) '
    'OR ("supervisão ministerial" (estatal OR estatais OR "empresa pública"))',
    # B2 (dividida em 2 blocos curtos para evitar IncompleteRead no Google News RSS)
    '("Lei das Estatais" OR "governança de estatais" OR "governança das estatais" '
    'OR ("Lei 13.303" (federal OR federais OR governança OR SEST OR TCU OR Congresso)))',
    '("TCU" ("estatais federais" OR "empresas estatais" OR "governança de estatais" OR "Lei das Estatais" OR "SEST"))',
]


def _carregar_queries_estatais_apuracao(tamanho_bloco=2):
    """
    Lê os blocos das 7 estatais vinculadas ao MPOR de clipping/termos_estatais.json
    e combina cada bloco com TERMOS_APURACAO_ESTATAIS (Decisões 100 e 101, A-096).
    """
    blocos = _carregar_queries_estatais(tamanho_bloco=tamanho_bloco)
    return [f"{bloco} {TERMOS_APURACAO_ESTATAIS}" for bloco in blocos]


def _registrar_metrica_busca_aberta(chave_reg, query_str, itens):
    """Registra contagem de vagas com tema de buscas abertas extras no mesmo padrão do diagnóstico VIP."""
    termos = _extrair_termos_tema_query(query_str)
    n_com_tema = sum(1 for it in itens if _titulo_contem_termo_tema(it.get("title", ""), termos))
    n_total = len(itens)
    if chave_reg in ULTIMO_DIAGNOSTICO_VIP:
        ULTIMO_DIAGNOSTICO_VIP[chave_reg]["vip_vagas_com_tema"] += n_com_tema
        ULTIMO_DIAGNOSTICO_VIP[chave_reg]["vip_vagas_total"] += n_total
    else:
        ULTIMO_DIAGNOSTICO_VIP[chave_reg] = {
            "vip_vagas_com_tema": n_com_tema,
            "vip_vagas_total": n_total,
        }


# Bloco 5b — Sites especializados de seguros (Decisões 97 e 103, A-095)
SEGUROS_SITES_ESPECIALIZADOS = [
    ("cqcs.com.br", 4),
    ("fenacor.org.br", 3),
    ("revistacobertura.com.br", 2),
]

SEGUROS_SITES_TERMOS_QUERY = (
    '("Marco Legal dos Seguros" OR "Lei 15.040" OR SUSEP OR CNSP '
    'OR "seguro-garantia" OR "seguro garantia" OR resseguro OR "grandes riscos")'
)

_SEGUROS_SITES_EXCLUSOES = (
    "homenage",
    "premio",
    "premia",
    "trofeu",
    "medalha",
    "merito segurador",
    "contrata",
    "nomeia",
    "novo diretor",
    "nova diretora",
    "novo superintendente",
    "nova gerente",
    "novo gerente",
    "diretor comercial",
    "campanha",
    "best friday",
    "natal solidario",
    "gptw",
    "marcas mais admiradas",
    "aceita inscricoes",
    "novos postos de trabalho",
    "licenca remunerada",
)


def _normalizar_titulo_seguros_site(titulo: str, source: str = "") -> str:
    """Normaliza título removendo sufixo ' - Veículo', acentos e pontuação para deduplicação (A-095)."""
    t = (titulo or "").strip()
    if source and t.lower().endswith(f" - {source.strip().lower()}"):
        t = t[: -(len(source.strip()) + 3)].strip()
    else:
        t = re.sub(
            r"\s+[-–|]\s+(?:CQCS|Revista Cobertura|Fenacor|Notícias do Seguro|CNseg|Valor Econômico|Estadão|Folha.*)$",
            "",
            t,
            flags=re.I,
        ).strip()
    tn = _normalizar_texto_vip(t)
    return re.sub(r"[^a-z0-9]+", " ", tn).strip()


def _titulo_seguros_site_repetido(tn: str, vistos_norm: list) -> bool:
    if not tn:
        return False
    from difflib import SequenceMatcher
    for v in vistos_norm:
        if not v:
            continue
        if tn == v:
            return True
        if len(tn) >= 25 and len(v) >= 25 and (tn in v or v in tn):
            return True
        if SequenceMatcher(None, tn, v).ratio() >= 0.78:
            return True
    return False


def _excluido_seguros_site(titulo: str) -> str:
    """Retorna o termo de exclusão própria casado no título normalizado, ou '' se não barrado."""
    tn = _normalizar_texto_vip(titulo)
    for termo in _SEGUROS_SITES_EXCLUSOES:
        if termo in tn:
            return termo
    return ""


def fetch_seguros_sites_especializados(
    when="24h",
    margem_horas=None,
    titulos_existentes=None,
    max_busca_por_dominio=10,
):
    """
    Bloco 5b (Decisões 97 e 103, A-095): busca dedicada por domínio nos 3 sites especializados
    de seguros (cqcs, fenacor, revistacobertura) via Google News RSS, com:
      (a) exclusão própria no título (_SEGUROS_SITES_EXCLUSOES);
      (b) pré-filtro _classificar_item_noticias_do_seguro (somente leitura);
      (c) deduplicação por título normalizado contra coleta prévia e entre os 3 sites;
      (d) ordenação por pontuação do pré-filtro + data e corte pelo máximo diário do domínio.
    Falha em um site gera aviso, registra no diagnóstico e segue sem derrubar a coleta.
    """
    vistos_norm = [
        _normalizar_titulo_seguros_site(t)
        for t in (titulos_existentes or [])
        if (t or "").strip()
    ]
    coletados_todos = []

    for dominio, max_dia in SEGUROS_SITES_ESPECIALIZADOS:
        slug = dominio.split(".")[0]
        chave_diag = f"seguros_sites_{slug}"
        q_dom = f"site:{dominio} {SEGUROS_SITES_TERMOS_QUERY}"
        lidos = 0
        barrados_exclusao = 0
        barrados_prefiltro = 0
        repetidos = 0
        cortados_limite = 0
        falha_str = None
        selecionados = []

        try:
            brutos = fetch_google_news(
                q_dom,
                when=when,
                max_results=max_busca_por_dominio,
                margem_horas=margem_horas,
                vertical_tag="seguros",
            )
            if ULTIMA_FALHA_GOOGLE_NEWS:
                falha_str = str(ULTIMA_FALHA_GOOGLE_NEWS)[:160]
            lidos = len(brutos)
            candidatos = []
            for it in brutos:
                tit = (it.get("title") or "").strip()
                res = (it.get("summary") or "").strip()
                src = (it.get("source") or "").strip()
                # (a) exclusão própria no título
                if _excluido_seguros_site(tit):
                    barrados_exclusao += 1
                    continue
                # (b) pré-filtro do Notícias do Seguro (inalterado)
                passou_pf, score_pf = _classificar_item_noticias_do_seguro(tit, res, "")
                if not passou_pf:
                    barrados_prefiltro += 1
                    continue
                # (c) deduplicação por título normalizado
                tn = _normalizar_titulo_seguros_site(tit, src)
                if _titulo_seguros_site_repetido(tn, vistos_norm):
                    repetidos += 1
                    continue
                candidatos.append((score_pf, it.get("data_publicacao") or "", tn, it))

            # (d) ordenação por pontuação do pré-filtro e data, aplicando limite diário do domínio
            candidatos.sort(key=lambda c: (c[0], c[1]), reverse=True)
            aprovados = candidatos[:max_dia]
            cortados_limite = max(0, len(candidatos) - len(aprovados))

            for _, _, tn, it in aprovados:
                it["vertical_original"] = "seguros"
                vistos_norm.append(tn)
                selecionados.append(it)
                coletados_todos.append(it)
        except Exception as e:
            falha_str = f"{type(e).__name__}"
            print(f"   [Aviso] Busca {chave_diag} falhou ({falha_str}); seguindo com demais fontes.")

        ULTIMO_DIAGNOSTICO_VIP[chave_diag] = {
            "vip_vagas_com_tema": len(selecionados),
            "vip_vagas_total": lidos,
            "consulta": q_dom,
            "lidos": lidos,
            "barrados_exclusao": barrados_exclusao,
            "barrados_prefiltro": barrados_prefiltro,
            "repetidos": repetidos,
            "cortados_limite": cortados_limite,
            "entraram": len(selecionados),
            "falha": falha_str,
        }

    return coletados_todos


# Bloco 5c — Empresas do setor de transportes na vertical infra (Decisões 64 e 67, A-080)
_ARQUIVO_EMPRESAS_INFRA = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "empresas_monitoradas.csv"
)

_INFRA_EMPRESAS_GRUPOS = ("aeroporto", "rodovia", "ferrovia", "arrendamento", "tup")

_INFRA_EMPRESAS_CONTEXTO_QUERY = {
    "aeroporto": "(ANAC OR concessão OR tarifa OR reequilíbrio OR obras OR leilão OR relicitação)",
    "rodovia": '(ANTT OR pedágio OR tarifa OR "free flow" OR concessão OR obras OR leilão) -acidente -colisão',
    "ferrovia": "(ANTT OR ferrovia OR malha OR concessão OR obras OR investimento OR leilão) -acidente",
    "arrendamento": "(ANTAQ OR porto OR portuário OR terminal OR arrendamento OR cais OR dragagem)",
    "tup": "(ANTAQ OR porto OR portuário OR terminal OR TUP OR cais OR dragagem)",
}

# Lotes compactos de busca por grupo (Decisão 105: 18 consultas/execução, <28 palavras cada)
# Todos os 244 registros do CSV continuam usados no casamento e na geração de empresa_candidatas.
_INFRA_EMPRESAS_LOTES_COMPACTOS = {
    "aeroporto": [
        ['"GRU Airport"', "RIOgaleão", "Viracopos", '"BH Airport"'],
        ["Aena", "Fraport", '"Zurich Airport"', '"Vinci Airports"'],
        ["Inframerica", '"Floripa Airport"', '"Salvador Bahia Airport"', '"Centro-Oeste Airports"'],
        ['"PAX Aeroportos"', '"CCR Aeroportos"', '"Motiva Aeroportos"', '"Norte da Amazônia Airports"'],
    ],
    "rodovia": [
        ["Arteris", "EcoRodovias", "EPR", "Motiva", '"Way Brasil"'],
        ["Concebra", "Concer", "Ecosul", "Ecovias", "Autopista"],
        ["Elovias", '"Litoral Pioneiro"', '"Nova 364"', '"Nova 381"', '"Nova Rota do Oeste"'],
        ["RIOSP", '"Rodovia do Aço"', '"Rota Verde Goiás"', "Transbrasiliana", '"Via Araucária"', '"Via Brasil"', '"Via Sul"'],
    ],
    "ferrovia": [
        ["Rumo", "VLI", '"MRS Logística"', "Transnordestina", "Ferroeste"],
        ['"Ferrovia Centro-Atlântica"', '"Ferrovia Norte-Sul"', '"Ferrovia Tereza Cristina"', "FIOL", "Bamin", '"Carajás"'],
    ],
    "arrendamento": [
        ['"Santos Brasil"', '"Brasil Terminal Portuário"', '"TCP"', '"Ecoporto Santos"', "Concais", "ICTSI", '"Multi-Rio"'],
        ["Tequimar", "Ultracargo", "Vopak", '"CLI Sul"', '"Sepetiba Tecon"', '"Tecon Salvador"', '"Pier Mauá"'],
        ['"Hidrovias do Brasil"', "COFCO", "Cargill", "ADM", "Ageo", "Braskem", '"CSN Mineração"'],
        ["Bracell", "Eldorado", "Fibria", '"JBS Terminais"', "Movecta", "TESC", "TERMAG", "Vports"],
    ],
    "tup": [
        ['"Porto do Açu"', "Portonave", '"Porto Itapoá"', '"DP World Santos"', '"Porto Sudeste"', '"Porto do Pecém"'],
        ['"Ponta da Madeira"', '"Terminal de Tubarão"', '"Ilha Guaíba"', '"Praia Mole"', "TIPLAM", '"Ponta Ubu"'],
        ["Tebig", "Alumar", "Trombetas", "Hermasa", "Unitapajós", '"Porto Chibatão"'],
        ["Petrocity", '"Porto Central"', "Portocel", '"Tecon Rio Grande"', '"Barra do Rio"', "Imetame", "Ferroport"],
    ],
}

_RGX_TERMO_PORTUARIO_INFRA = re.compile(
    r"\b(porto|portos|portuari\w*|terminal|terminais|cais|arrendament\w*|antaq|berco|bercos|calado|dragagem|tup)\b",
    re.I,
)

_INFRA_EMPRESAS_EXCLUSOES_COMUNS = (
    "acidente",
    "colisao",
    "transito",
    "congestionamento",
    "atropelamento",
    "capotamento",
    "tombamento",
    "vitima fatal",
    "promocao",
    "turismo",
    "passagem aerea",
    "passagens aereas",
    "voo inaugural",
    "novos voos",
    "novas rotas",
    "nova rota",
    "voo direto",
    "voos diretos",
    "melhores destinos",
    "previsao do tempo",
    "vagas de emprego",
    "processo seletivo",
    "arvore de natal",
)

_INFRA_EMPRESAS_SINAIS_REGULATORIOS = (
    "anac",
    "antt",
    "antaq",
    "tarifa",
    "pedagio",
    "free flow",
    "reequilibrio",
    "aditivo",
    "obras",
    "obra ",
    "duplicacao",
    "investimento",
    "leilao",
    "leiloes",
    "relicitacao",
    "concessao",
    "concessoes",
    "subconcessao",
    "arrendamento",
    "caducidade",
    "outorga",
    "contrato",
    "venda",
    "aquisicao",
    "controle",
    "acionista",
    "dragagem",
    "tcu",
    "mpor",
)

_INFRA_EMPRESAS_EXCLUSOES_AEROPORTO = (
    "voo",
    "voos",
    "rota",
    "rotas",
    "passagem",
    "passagens",
    "sala vip",
    "duty free",
    "embarque",
    "desembarque",
    "turista",
    "turistas",
)

# Termos isolados genéricos demais para busca aberta (cobertos por ativos compostos)
_INFRA_EMPRESAS_TERMOS_GENERICOS_PULAR_QUERY = {
    "vale",
    "perola",
    "pantanal",
}

_INFRA_EMPRESAS_MARCADORES_LACUNA = {
    "",
    "-",
    "--",
    "?",
    "a preencher",
    "a confirmar",
    "a definir",
    "a verificar",
    "nao informado",
    "nao disponivel",
    "sem informacao",
    "sem grupo",
    "desconhecido",
    "n/a",
    "na",
    "n/d",
    "nd",
    "none",
    "null",
    "tbd",
    "pendente",
}


def _limpar_marcador_grupo_economico(valor: str) -> str:
    """Trata marcadores de lacuna ('a preencher', 'a confirmar', '?', '-', 'n/d' etc.) como vazio (Decisão 107)."""
    s = (valor or "").strip()
    if not s:
        return ""
    if re.fullmatch(r"[\s?\-_./—–]+", s):
        return ""
    sn = _normalizar_texto_vip(s)
    sn_limpo = re.sub(r"[^a-z0-9/?-]+", " ", sn).strip()
    if sn_limpo in _INFRA_EMPRESAS_MARCADORES_LACUNA:
        return ""
    if any(
        sn_limpo.startswith(pref)
        for pref in ("a preencher", "a confirmar", "a definir", "a verificar", "nao informado", "sem informacao")
    ):
        return ""
    return s


def _carregar_empresas_monitoradas(caminho=None):
    """Lê codigo/clipping/empresas_monitoradas.csv sem falhar se ausente."""
    import csv

    arq = caminho or _ARQUIVO_EMPRESAS_INFRA
    if not os.path.isfile(arq):
        print(f"   [Aviso] Arquivo de empresas monitoradas ausente: {arq}")
        return []
    linhas = []
    with open(arq, "r", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            linhas.append({
                "id": (row.get("id") or "").strip(),
                "grupo": (row.get("grupo") or "").strip(),
                "nome_de_uso": (row.get("nome_de_uso") or "").strip(),
                "grupo_economico": _limpar_marcador_grupo_economico(row.get("grupo_economico") or ""),
                "termos_busca": [
                    t.strip() for t in (row.get("termos_busca") or "").split("|") if t.strip()
                ],
                "termos_mercado": [
                    t.strip() for t in (row.get("termos_mercado") or "").split("|") if t.strip()
                ],
                "rotulo": (row.get("rotulo") or "").strip(),
            })
    return linhas


def _normalizar_titulo_infra_empresa(titulo: str, source: str = "") -> str:
    """Normaliza título removendo sufixo ' - Veículo', acentos e pontuação para deduplicação (A-080)."""
    t = (titulo or "").strip()
    if source and t.lower().endswith(f" - {source.strip().lower()}"):
        t = t[: -(len(source.strip()) + 3)].strip()
    elif " - " in t:
        partes = t.rsplit(" - ", 1)
        if len(partes[1]) <= 40:
            t = partes[0].strip()
    tn = _normalizar_texto_vip(t)
    return re.sub(r"[^a-z0-9]+", " ", tn).strip()


def _titulo_infra_empresa_repetido(tn: str, vistos_norm: list) -> bool:
    """Verifica repetição por título normalizado contra coleta prévia e entre grupos (A-080)."""
    if not tn:
        return False
    from difflib import SequenceMatcher

    for v in vistos_norm:
        if not v:
            continue
        if tn == v:
            return True
        if len(tn) >= 25 and len(v) >= 25 and (tn in v or v in tn):
            return True
        if SequenceMatcher(None, tn, v).ratio() >= 0.78:
            return True
    return False


def _excluido_infra_empresa(titulo: str, grupo: str) -> str:
    """Retorna o termo de exclusão casado no título normalizado, ou '' se permitido."""
    tn = _normalizar_texto_vip(titulo)
    for termo in _INFRA_EMPRESAS_EXCLUSOES_COMUNS:
        if re.search(rf"\b{re.escape(termo)}", tn):
            return termo
    if grupo == "aeroporto":
        tem_reg = any(re.search(rf"\b{re.escape(r)}", tn) for r in _INFRA_EMPRESAS_SINAIS_REGULATORIOS)
        if not tem_reg:
            for termo in _INFRA_EMPRESAS_EXCLUSOES_AEROPORTO:
                if re.search(rf"\b{re.escape(termo)}\b", tn):
                    return termo
    return ""


def _extrair_termos_consulta_empresa(emp: dict) -> list:
    """Seleciona termos enxutos de busca para a empresa, privilegiando nomes de mercado quando existirem."""
    brutos = []
    if emp.get("termos_mercado"):
        brutos.extend(emp["termos_mercado"])
        # Em rodovias/aeroportos/ferrovias, inclui também o nome de uso curto se diferente
        nome = emp.get("nome_de_uso", "")
        if nome and len(nome) <= 32 and "(" not in nome and " - " not in nome:
            brutos.append(nome)
    else:
        for t in emp.get("termos_busca", []):
            # Evita razões sociais longas demais que nunca aparecem literais em manchete
            t_curto = t.split(" - ")[0].strip() if len(t) > 42 and " - " in t else t
            t_curto = re.sub(r"\s*\(.*?\)\s*", " ", t_curto).strip()
            t_curto = re.sub(r"\s+", " ", t_curto)
            if t_curto:
                brutos.append(t_curto)

    filtrados = []
    vistos = set()
    for t in brutos:
        tn = _normalizar_texto_vip(t)
        if not tn or len(tn) < 3:
            continue
        if tn in _INFRA_EMPRESAS_TERMOS_GENERICOS_PULAR_QUERY:
            if tn == "pantanal" and emp.get("grupo") == "rodovia":
                t = "Motiva Pantanal"
                tn = "motiva pantanal"
            else:
                continue
        if tn not in vistos:
            vistos.add(tn)
            filtrados.append(t)
    return filtrados


def _tem_termo_portuario_infra_empresa(titulo: str, resumo: str) -> bool:
    """Exige contexto portuário explícito no título ou resumo para arrendamentos e TUPs (Decisão 105)."""
    txt = _normalizar_texto_vip(f"{titulo} {resumo}")
    return bool(_RGX_TERMO_PORTUARIO_INFRA.search(txt))


def _montar_lotes_consulta_empresas(empresas_grupo: list, grupo: str = "", max_termos_lote: int = 8, max_chars_or: int = 240) -> list:
    """Retorna os lotes compactos do grupo (18 consultas totais, <28 palavras/consulta; Decisão 105)."""
    if grupo and grupo in _INFRA_EMPRESAS_LOTES_COMPACTOS:
        return [list(lote) for lote in _INFRA_EMPRESAS_LOTES_COMPACTOS[grupo]]
    termos_unicos = []
    vistos = set()
    for emp in empresas_grupo:
        for t in _extrair_termos_consulta_empresa(emp):
            tn = _normalizar_texto_vip(t)
            if tn not in vistos:
                vistos.add(tn)
                termos_unicos.append(t)

    lotes = []
    atual = []
    chars_atual = 0
    for t in termos_unicos:
        frag = f'"{t}"' if " " in t or "-" in t else t
        add_len = len(frag) + (4 if atual else 0)
        if atual and (len(atual) >= max_termos_lote or chars_atual + add_len > max_chars_or):
            lotes.append(atual)
            atual = []
            chars_atual = 0
        atual.append(frag)
        chars_atual += add_len
    if atual:
        lotes.append(atual)
    return lotes


def _classificar_termo_mercado_ativo(emp: dict, termo: str, freq_mercado_grupo: dict, freq_ge_grupo: dict):
    """
    Classifica um termo de `termos_mercado` sobre as colunas do CSV (A-099), sem lista fixa de grupos:
      - R1: igual a `nome_de_uso` ou a algum item de `termos_busca` -> 'ativo'
      - R2: aparece em mais de uma linha do grupo ou em `grupo_economico` -> 'operador_ou_grupo'
      - R3: prefixo próprio de `nome_de_uso` (omite identificador do ativo) -> 'operador_ou_grupo'
      - R4a/R4b: termo (ou seus tokens distintivos fora de palavras genéricas do setor) contido em
        `nome_de_uso` fora do prefixo -> 'ativo'
      - R5: sem âncora em `nome_de_uso` -> 'nao_resolvido' (tratado conservadoramente como operador)
    """
    palavras_genericas_setor = {
        "airport", "airports", "aeroporto", "aeroportos",
        "rodovia", "rodovias", "ferrovia", "ferrovias",
        "estrada", "ferro", "terminal", "terminais",
        "porto", "portos", "logistica", "concessionaria",
        "brasil", "do", "da", "de", "dos", "das", "e", "a", "o",
    }
    tn = _normalizar_texto_vip(termo).strip()
    nome_n = _normalizar_texto_vip(emp.get("nome_de_uso") or "").strip()
    buscas_n = [
        _normalizar_texto_vip(b).strip()
        for b in (emp.get("termos_busca") or [])
        if (b or "").strip()
    ]
    if not tn:
        return "nao_resolvido", "R5: termo vazio"
    if tn == nome_n or tn in buscas_n:
        return "ativo", "R1: igual a nome_de_uso ou termos_busca"
    if freq_mercado_grupo.get(tn, 0) > 1 or freq_ge_grupo.get(tn, 0) > 0:
        return "operador_ou_grupo", "R2: aparece em mais de uma linha do grupo ou em grupo_economico"
    if nome_n.startswith(tn + " "):
        return "operador_ou_grupo", "R3: prefixo de nome_de_uso que omite identificador do ativo"
    if re.search(rf"\b{re.escape(tn)}\b", nome_n):
        return "ativo", "R4a: termo contido em nome_de_uso fora do prefixo"
    nome_tokens = re.findall(r"[a-z0-9]+", nome_n)
    termo_tokens = re.findall(r"[a-z0-9]+", tn)
    distintivos = [tok for tok in termo_tokens if len(tok) >= 3 and tok not in palavras_genericas_setor]
    if (
        distintivos
        and all(tok in nome_tokens for tok in distintivos)
        and nome_tokens[: len(distintivos)] != distintivos
    ):
        return "ativo", "R4b: token distintivo presente em nome_de_uso fora do prefixo"
    return "nao_resolvido", "R5: sem ancora em nome_de_uso (conservador: operador)"


def _extrair_identificadores_ativo_nome(emp: dict, termos_operador: list) -> list:
    """
    Deriva o(s) identificador(es) do ativo a partir de `nome_de_uso` (A-099 rodadas 2 e 3), sem lista
    digitada à mão: extrai cada parte entre parênteses separada por `/` e o restante fora dos
    parênteses após remover os termos de operador/grupo da linha e palavras genéricas do setor.
    Regra B (A-099 r3): descarta identificador cujo texto normalizado seja exatamente o nome oficial
    de uma das 27 unidades da federação (IBGE). Retorna lista vazia se sobrar apenas texto genérico,
    nome exato de UF ou vazio.
    """
    palavras_genericas = {
        "airport", "airports", "aeroporto", "aeroportos",
        "rodovia", "rodovias", "autopista", "autopistas",
        "ferrovia", "ferrovias", "estrada", "ferro",
        "terminal", "terminais", "logistica", "concessionaria",
        "brasil", "spe", "do", "da", "de", "dos", "das", "e", "a", "o", "em",
    }
    # Lista oficial das 27 unidades da federação do Brasil (normalizadas sem acento).
    # Fonte: IBGE — Divisão Territorial Brasileira / API de Localidades
    # (https://servicodados.ibge.gov.br/api/v1/localidades/estados — conferido pelo Claude em 16/12/2026: 27 nomes iguais aos da API).
    ufs_ibge = {
        "acre", "alagoas", "amapa", "amazonas", "bahia", "ceara",
        "distrito federal", "espirito santo", "goias", "maranhao",
        "mato grosso", "mato grosso do sul", "minas gerais", "para",
        "paraiba", "parana", "pernambuco", "piaui", "rio de janeiro",
        "rio grande do norte", "rio grande do sul", "rondonia",
        "roraima", "santa catarina", "sao paulo", "sergipe", "tocantins",
    }
    ops_limpos = []
    for op in (termos_operador or []):
        on = re.sub(r"[^a-z0-9]+", " ", _normalizar_texto_vip(op)).strip()
        if on and on not in ops_limpos:
            ops_limpos.append(on)
    # Remove termos maiores antes dos menores (ex.: 'ferrovia norte sul' antes de 'rumo')
    ops_limpos.sort(key=len, reverse=True)

    def _limpar(frag: str) -> str:
        fn = re.sub(r"[^a-z0-9]+", " ", _normalizar_texto_vip(frag)).strip()
        for on in ops_limpos:
            fn = re.sub(rf"\b{re.escape(on)}\b", " ", fn)
            fn = re.sub(r"\s+", " ", fn).strip()
        toks = fn.split()
        while toks and toks[0] in palavras_genericas:
            toks.pop(0)
        while toks and toks[-1] in palavras_genericas:
            toks.pop()
        if not toks:
            return ""
        significativos = [t for t in toks if t not in palavras_genericas and len(t) >= 3]
        if not significativos:
            return ""
        ident = " ".join(toks)
        if ident in ufs_ibge:
            return ""
        return ident

    nome = emp.get("nome_de_uso") or ""
    identificadores = []
    for m in re.finditer(r"\(([^)]+)\)", nome):
        for parte in m.group(1).split("/"):
            limpo = _limpar(parte)
            if limpo and limpo not in identificadores:
                identificadores.append(limpo)

    fora_par = re.sub(r"\([^)]*\)", " ", nome)
    limpo_fora = _limpar(fora_par)
    if limpo_fora and limpo_fora not in identificadores:
        identificadores.append(limpo_fora)

    return identificadores


def _casar_empresas_no_item(titulo: str, resumo: str, grupo: str, empresas_grupo: list):
    """
    Identifica empresas do grupo no título/resumo, resolvendo colisões entre modais, e retorna:
      (casadas, candidatas, candidatas_mercado)
    onde `candidatas` inclui apenas concessionárias casadas por nome específico, por termo de mercado
    do próprio ativo ou por combinação inequívoca de operador/grupo + identificador do ativo derivado
    de `nome_de_uso` (com trava de ambiguidade), além de grupo(s) econômico(s) válidos da coluna
    `grupo_economico` do CSV (Decisões 105, 107 e A-099 r1/r2), e `candidatas_mercado` marca quais
    rótulos são nomes de imprensa (Decisão 67).
    """
    texto_norm = _normalizar_texto_vip(f"{titulo} {resumo}")
    if not texto_norm:
        return [], [], []
    texto_palavras = " " + re.sub(r"[^a-z0-9]+", " ", texto_norm).strip() + " "

    sinal_aero = bool(re.search(r"\b(aeroporto|aeroportos|anac|terminal aereo|congonhas|guarulhos|galeao|viracopos|confins|brasilia|salvador|fortaleza|florianopolis|porto alegre|recife|curitiba|goiania|belem|manaus)\b", texto_norm))
    sinal_rod = bool(re.search(r"\b(rodovia|rodovias|estrada|pedagio|free flow|antt|duplicacao|autopista|br-\d|sp-\d|concessionaria de rodovia)\b", texto_norm))

    freq_mercado_grupo = {}
    freq_ge_grupo = {}
    for emp_ref in empresas_grupo:
        vistos_m_ref = set()
        for tm_ref in (emp_ref.get("termos_mercado") or []):
            tn_ref = _normalizar_texto_vip(tm_ref).strip()
            if tn_ref and tn_ref not in vistos_m_ref:
                vistos_m_ref.add(tn_ref)
                freq_mercado_grupo[tn_ref] = freq_mercado_grupo.get(tn_ref, 0) + 1
        ge_ref = _normalizar_texto_vip(
            _limpar_marcador_grupo_economico(emp_ref.get("grupo_economico") or "")
        ).strip()
        if ge_ref:
            freq_ge_grupo[ge_ref] = freq_ge_grupo.get(ge_ref, 0) + 1

    casadas_especificas = []
    casadas_por_grupo = []
    grupos_econ = []
    mercado_set = set()
    vistos_nome = set()
    vistos_ge = set()
    # Registra casamentos (op_norm, ident) -> lista de nomes para aplicar a trava de ambiguidade (A-099 r2)
    candidatos_op_ident = {}
    # Regra A (A-099 r3): operadores que já tiveram concessão nomeada especificamente na matéria
    ops_com_especifica = set()

    for emp in empresas_grupo:
        nome = emp["nome_de_uso"]
        ge = _limpar_marcador_grupo_economico(emp.get("grupo_economico") or "")
        eh_rotulo_mercado = "nome de imprensa" in (emp.get("rotulo") or "").lower()

        # Separa termos específicos do ativo (nome_de_uso, termos_busca e termos_mercado classificados
        # como 'ativo') de termos de operador/grupo (A-099).
        termos_especificos = [nome] + list(emp.get("termos_busca") or [])
        termos_mercado_ativo = []
        termos_mercado_grupo = []
        for tm in (emp.get("termos_mercado") or []):
            classe_tm, _ = _classificar_termo_mercado_ativo(emp, tm, freq_mercado_grupo, freq_ge_grupo)
            if classe_tm == "ativo":
                termos_mercado_ativo.append(tm)
            else:
                termos_mercado_grupo.append(tm)
        if ge:
            termos_mercado_grupo.append(ge)

        def _casa_termo(termo: str) -> bool:
            tn = _normalizar_texto_vip(termo)
            if not tn or len(tn) < 3:
                return False
            if tn in ("vale", "perola") and grupo == "tup":
                return False
            if tn in ("motiva", "ccr"):
                if grupo == "aeroporto" and not sinal_aero:
                    return False
                if grupo == "rodovia" and not sinal_rod:
                    return False
            if len(tn) <= 7 or " " not in tn:
                return bool(re.search(rf"\b{re.escape(tn)}\b", texto_norm))
            return tn in texto_norm

        bateu_especifico = any(_casa_termo(t) for t in termos_especificos) or any(
            _casa_termo(t) for t in termos_mercado_ativo
        )
        ops_casados = [] if bateu_especifico else [t for t in termos_mercado_grupo if _casa_termo(t)]
        bateu_mercado = bool(ops_casados)

        if bateu_especifico or bateu_mercado:
            if nome not in vistos_nome:
                vistos_nome.add(nome)
                if bateu_especifico:
                    casadas_especificas.append(nome)
                    for op_t_esp in termos_mercado_grupo:
                        op_n_esp = _normalizar_texto_vip(op_t_esp).strip()
                        if op_n_esp:
                            ops_com_especifica.add(op_n_esp)
                else:
                    casadas_por_grupo.append(nome)
                    idents_ativo = _extrair_identificadores_ativo_nome(emp, termos_mercado_grupo)
                    idents_casados = [
                        ident for ident in idents_ativo
                        if f" {ident} " in texto_palavras
                    ]
                    if idents_casados:
                        for op_t in ops_casados:
                            op_n = _normalizar_texto_vip(op_t).strip()
                            for ident in idents_casados:
                                candidatos_op_ident.setdefault((op_n, ident), [])
                                if nome not in candidatos_op_ident[(op_n, ident)]:
                                    candidatos_op_ident[(op_n, ident)].append(nome)
                if eh_rotulo_mercado:
                    mercado_set.add(nome)
            if ge and ge not in vistos_ge:
                vistos_ge.add(ge)
                grupos_econ.append(ge)
                if eh_rotulo_mercado or _normalizar_texto_vip(ge) in ("motiva", "arteris", "ecorodovias", "epr", "rumo", "vli", "aena", "fraport", "zurich airport", "vinci airports"):
                    mercado_set.add(ge)

    # A-099 rodadas 2 e 3: promove concessão casada por operador + identificador do ativo, com trava de
    # ambiguidade e Regra A (se o operador já teve concessão nomeada especificamente, não promove outra).
    for (op_n, _), nomes_par in candidatos_op_ident.items():
        if op_n in ops_com_especifica:
            continue
        if len(nomes_par) == 1:
            nome_rec = nomes_par[0]
            if nome_rec not in casadas_especificas:
                casadas_especificas.append(nome_rec)

    casadas = (casadas_especificas + [n for n in casadas_por_grupo if n not in casadas_especificas])[:5]
    # Candidatas para a etiqueta da IA (A-099 r1/r2): concessionárias nomeadas explicitamente (ou por
    # termo de ativo, ou por operador + identificador inequívoco do ativo) + grupos econômicos válidos.
    candidatas = []
    for c in casadas_especificas + grupos_econ:
        if c and c not in candidatas:
            candidatas.append(c)
    candidatas = candidatas[:8]
    candidatas_mercado = [c for c in candidatas if c in mercado_set]
    return casadas, candidatas, candidatas_mercado


def _consultar_google_news_infra_empresas(
    query: str,
    when: str = "24h",
    max_results: int = 10,
    margem_horas=None,
    excluir_agencia_infra: bool = False,
):
    """
    Consulta própria ao Google News RSS para o Bloco 5c, distinguindo falha/bloqueio de busca vazia
    sem alterar fetch_google_news. Usa requests + feedparser sobre os bytes recebidos para evitar
    IncompleteRead do urllib no Windows. Nunca contorna bloqueios (429/403/CAPTCHA).
    """
    encoded = urllib.parse.quote(f"{query} when:{when}")
    url = f"https://news.google.com/rss/search?q={encoded}&hl=pt-BR&gl=BR&ceid=BR:pt-419"

    try:
        resp = requests.get(url, timeout=15)
        status_http = resp.status_code
        raw_bytes = resp.content
    except requests.exceptions.SSLError:
        try:
            resp = requests.get(url, verify=False, timeout=15)
            status_http = resp.status_code
            raw_bytes = resp.content
        except Exception as e2:
            return [], None, f"{type(e2).__name__}: {str(e2)[:100]}", False
    except Exception as e:
        return [], None, f"{type(e).__name__}: {str(e)[:100]}", False

    if status_http in (403, 429, 503):
        return [], status_http, f"HTTP {status_http} (bloqueio/limite)", True
    if status_http >= 400:
        return [], status_http, f"HTTP {status_http}", False

    head_low = raw_bytes[:1024].decode("utf-8", errors="ignore").lower()
    if any(ind in head_low for ind in _INDICADORES_BLOQUEIO_RSS) or "captcha" in head_low:
        return [], status_http, "bloqueio/CAPTCHA detectado na resposta", True

    try:
        feed = feedparser.parse(raw_bytes)
    except Exception as e:
        return [], status_http, f"{type(e).__name__}: {str(e)[:100]}", False

    bozo = bool(feed.get("bozo"))
    bozo_exc = feed.get("bozo_exception")
    if bozo and not feed.entries:
        exc_nome = type(bozo_exc).__name__ if bozo_exc else "BozoError"
        exc_msg = str(bozo_exc)[:100] if bozo_exc else ""
        return [], status_http, f"{exc_nome}: {exc_msg}".strip(": "), False

    agora_utc = datetime.now(timezone.utc)
    margem = margem_horas if margem_horas is not None else calcular_margem_horas(when=when, agora_utc=agora_utc)
    limite_dt = agora_utc - timedelta(hours=margem)
    links_antigos_vistos = {it.get("link", "") for it in ULTIMOS_DESCARTADOS_ANTIGOS}

    items = []
    for entry in feed.entries:
        source_obj = entry.get("source", {})
        source = source_obj.get("title", "")
        source_href = (source_obj.get("href") or "").lower().strip()
        title = entry.get("title", "")
        if not source and " - " in title:
            source = title.split(" - ")[-1]

        if excluir_agencia_infra:
            if "agenciainfra" in source_href or "agência infra" in source.lower() or "agencia infra" in source.lower():
                continue

        if source_href and not source_href.startswith("https://"):
            continue
        if any(dom in source_href for dom in SOCIAL_MEDIA_BLOCKLIST):
            continue
        if source.strip().lower() in ("instagram", "facebook", "tiktok", "threads"):
            continue

        src_low = source.strip().lower()
        tit_low = title.strip().lower()
        if any(b in src_low for b in PUBLI_FONTES_BLOCKLIST):
            continue
        if any(tit_low.startswith(b) or b in tit_low for b in PUBLI_TITULOS_BLOCKLIST):
            continue

        link = entry.get("link", "").strip()
        if not link.startswith("https://news.google.com/"):
            continue

        published_raw = entry.get("published", "")
        dt_pub = parsear_data_publicacao(published_raw)
        if dt_pub is not None and dt_pub < limite_dt:
            if link not in links_antigos_vistos:
                links_antigos_vistos.add(link)
                ULTIMOS_DESCARTADOS_ANTIGOS.append({
                    "title": title,
                    "link": link,
                    "published": published_raw,
                    "data_publicacao": dt_pub.astimezone(FUSO_BRT).strftime("%Y-%m-%d"),
                    "source": source or "Fonte Web",
                    "vertical_original": "infra",
                    "motivo": "materia_antiga",
                })
            continue

        items.append({
            "title": title,
            "link": link,
            "published": published_raw,
            "data_publicacao": dt_pub.astimezone(FUSO_BRT).strftime("%Y-%m-%d") if dt_pub else None,
            "data_ilegivel": dt_pub is None,
            "source": source or "Fonte Web",
            "summary": clean_html(entry.get("summary", "")),
            "idioma": "pt",
            "eh_pista": False,
        })
        if len(items) >= max_results:
            break

    return items, status_http, None, False


def fetch_infra_empresas_monitoradas(
    when="24h",
    margem_horas=None,
    titulos_existentes=None,
    max_por_lote=10,
    pausa_segundos=0.8,
    excluir_agencia_infra=False,
    grupos=None,
    caminho_csv=None,
):
    """
    Bloco 5c (Decisões 64 e 67, A-080): busca notícias das empresas monitoradas do setor de
    transportes (aeroporto, rodovia, ferrovia, arrendamento, tup) via Google News RSS, com
    consultas agrupadas por grupo, contexto do setor/regulatório, exclusões de ruído, corte
    de repetidas por título contra toda a coleta do dia e métrica por grupo em
    ULTIMO_DIAGNOSTICO_VIP distinguindo falha de busca de dia sem notícia.
    """
    import time

    todas_empresas = _carregar_empresas_monitoradas(caminho=caminho_csv)
    grupos_ativos = tuple(grupos) if grupos else _INFRA_EMPRESAS_GRUPOS

    vistos_norm = [
        _normalizar_titulo_infra_empresa(t)
        for t in (titulos_existentes or [])
        if (t or "").strip()
    ]
    links_vistos = set()
    coletados_todos = []
    bloqueio_global = False

    for idx_grp, grp in enumerate(grupos_ativos):
        chave_diag = f"infra_empresas_{grp}"
        empresas_grp = [e for e in todas_empresas if e.get("grupo") == grp]
        lotes = _montar_lotes_consulta_empresas(empresas_grp, grupo=grp)
        ctx = _INFRA_EMPRESAS_CONTEXTO_QUERY.get(grp, "")

        lidos = 0
        barrados_exclusao = 0
        barrados_sem_contexto_portuario = 0
        barrados_sem_match = 0
        repetidos = 0
        consultas_ok = 0
        consultas_falha = 0
        consultas_vazias = 0
        falhas_msgs = []
        selecionados = []

        if bloqueio_global:
            falhas_msgs.append("interrompido por bloqueio anterior do Google Notícias")
            consultas_falha = len(lotes)
        else:
            for idx_lote, frags in enumerate(lotes):
                q_lote = f"({' OR '.join(frags)}) {ctx}".strip()
                brutos, _st, erro_str, bloqueado = _consultar_google_news_infra_empresas(
                    q_lote,
                    when=when,
                    max_results=max_por_lote,
                    margem_horas=margem_horas,
                    excluir_agencia_infra=excluir_agencia_infra,
                )
                if erro_str:
                    consultas_falha += 1
                    falhas_msgs.append(f"lote {idx_lote + 1}: {erro_str}")
                    print(f"   [Aviso] Busca {chave_diag} lote {idx_lote + 1}/{len(lotes)} falhou ({erro_str}).")
                    if bloqueado:
                        bloqueio_global = True
                        print(f"   [Aviso] Bloqueio detectado no Google Notícias; interrompendo buscas do Bloco 5c sem contornar.")
                        break
                else:
                    consultas_ok += 1
                    if not brutos:
                        consultas_vazias += 1
                    lidos += len(brutos)
                    for it in brutos:
                        lk = it.get("link", "")
                        if lk and lk in links_vistos:
                            repetidos += 1
                            continue
                        tit = (it.get("title") or "").strip()
                        res = (it.get("summary") or "").strip()
                        src = (it.get("source") or "").strip()

                        if _excluido_infra_empresa(tit, grp):
                            barrados_exclusao += 1
                            continue

                        if grp in ("arrendamento", "tup") and not _tem_termo_portuario_infra_empresa(tit, res):
                            barrados_sem_contexto_portuario += 1
                            continue

                        casadas, candidatas, candidatas_mercado = _casar_empresas_no_item(tit, res, grp, empresas_grp)
                        if not casadas:
                            barrados_sem_match += 1
                            continue

                        tn = _normalizar_titulo_infra_empresa(tit, src)
                        if _titulo_infra_empresa_repetido(tn, vistos_norm):
                            repetidos += 1
                            continue

                        it["vertical_original"] = "infra"
                        it["empresa_grupo"] = grp
                        it["empresas_casadas"] = casadas
                        it["empresa_candidatas"] = candidatas
                        it["empresa_candidatas_mercado"] = candidatas_mercado
                        vistos_norm.append(tn)
                        if lk:
                            links_vistos.add(lk)
                        selecionados.append(it)
                        coletados_todos.append(it)

                if pausa_segundos and (idx_lote + 1 < len(lotes) or idx_grp + 1 < len(grupos_ativos)):
                    time.sleep(pausa_segundos)

        if consultas_falha > 0 and consultas_ok == 0:
            status_grp = "falha"
        elif consultas_falha > 0:
            status_grp = "falha_parcial"
        elif lidos == 0:
            status_grp = "vazio"
        else:
            status_grp = "ok"

        ULTIMO_DIAGNOSTICO_VIP[chave_diag] = {
            "vip_vagas_com_tema": len(selecionados),
            "vip_vagas_total": lidos,
            "consultas": len(lotes),
            "consultas_ok": consultas_ok,
            "consultas_falha": consultas_falha,
            "consultas_vazias": consultas_vazias,
            "lidos": lidos,
            "barrados_exclusao": barrados_exclusao,
            "barrados_sem_contexto_portuario": barrados_sem_contexto_portuario,
            "barrados_sem_match": barrados_sem_match,
            "repetidos": repetidos,
            "entraram": len(selecionados),
            "status": status_grp,
            "falha": "; ".join(falhas_msgs) if falhas_msgs else None,
            "vazio": (consultas_falha == 0 and lidos == 0),
        }

    return coletados_todos


def fetch_all_raw_news(when="24h"):
    """
    Varre todas as 5 verticais estratégicas combinando:
    1) Via Expressa VIP (Valor, O Globo, Folha, Estadão, Agência iNFRA, JOTA, CNseg)
    2) Feeds Diretos Especializados (Capital Reset, JOTA, a16z)
    3) Newsletters do Gmail (Reset News, JOTA, CNseg, McKinsey, Substack IA, Environmental Finance, etc.)
    4) Varredura Aberta Temática no Google News RSS
    """
    queries = {
        "infra": {
            "nome": "Transportes, Logística & Outorgas",
            "query": '(concessão OR leilão OR outorga OR PPI OR reequilíbrio OR arrendamento OR "free flow" OR "contas vinculadas" OR "reforma tributária" OR TCU) (ANTT OR ANAC OR ANTAQ OR rodovia OR ferrovia OR porto OR aeroporto OR hidrovia OR dragagem)',
            "vip_query": '(concessão OR leilão OR outorga OR PPI OR arrendamento OR "free flow" OR "contas vinculadas" OR TCU OR ANTT OR ANAC OR ANTAQ OR ferrovia OR rodovia OR porto OR aeroporto OR hidrovia OR dragagem)',
            "extra_vip_queries": [
                '("agência reguladora" OR ANTT OR ANTAQ OR ANAC) (diretoria OR sabatina OR vacância)',
                '(Abdib OR "Associação Brasileira da Infraestrutura")',
                # Decisao 47 (07/12/2026), ajuste de Marcos: plurais e "infraestrutura" em busca separada,
                # para somar matérias sem tirar espaço da busca principal (que ficou como antes).
                '(infraestrutura OR concessões OR leilões OR outorgas OR arrendamentos OR rodovias OR ferrovias OR portos OR aeroportos OR hidrovias)',
                # Decisões 57 e 64 (A-076 / A-079): empresas estatais vinculadas ao MPOR lidas de termos_estatais.json
                *_carregar_queries_estatais(),
                # Decisões 100 e 101 (A-096): investigações nas 7 vinculadas e governança/supervisão de estatais federais
                *[("estatais_apuracao", q) for q in _carregar_queries_estatais_apuracao()],
                *[("estatais_governanca", q) for q in QUERIES_GOVERNANCA_ESTATAIS],
            ],
            "extra_queries_abertas": [
                # Decisões 100 e 101 (A-096): buscas abertas de apuração (7 vinculadas) e governança/supervisão (geral)
                *[("estatais_apuracao_aberta", q) for q in _carregar_queries_estatais_apuracao()],
                *[("estatais_governanca_aberta", q) for q in QUERIES_GOVERNANCA_ESTATAIS],
            ],
        },
        "energia": {
            "nome": "Energia",
            "query": '(ANEEL OR CCEE OR ONS OR ANP OR "setor elétrico" OR "mercado livre de energia" OR "leilão de transmissão" OR "leilão de baterias" OR "energia elétrica" OR "gás natural" OR petróleo) (concessão OR leilão OR outorga OR regulação OR tarifa OR transmissão OR distribuição OR geração OR renovação OR Petrobras)',
            "vip_query": '(ANEEL OR CCEE OR ONS OR ANP OR "setor elétrico" OR "mercado livre de energia" OR "energia elétrica" OR "gás natural" OR petróleo OR Petrobras OR Eletrobras OR Enel OR Light OR "leilão de transmissão" OR "leilão de baterias" OR "leilão de energia")',
            "extra_vip_queries": [
                '("agência reguladora" OR ANEEL OR ANP) (diretoria OR sabatina OR vacância OR decisão OR norma)',
                '("distribuidora de energia" OR "transmissão de energia" OR "geração de energia" OR "armazenamento de energia" OR "reserva de capacidade" OR "pré-sal" OR "gás natural" OR "combustíveis") (leilão OR concessão OR renovação OR regulação OR ANEEL OR ANP)',
            ],
        },
        "seguros": {
            "nome": "Seguros de Grandes Riscos",
            "query": '("Marco Legal dos Seguros" OR "Lei 15.040" OR "seguro-garantia" OR "seguro garantia" OR "performance bond" OR SUSEP OR CNSP OR CNseg OR "grandes riscos" OR resseguro OR "seguro climático" OR "seguro paramétrico") (seguros OR regulação OR obras OR sinistro OR infraestrutura OR clima)',
            "vip_query": '("Marco Legal dos Seguros" OR "Lei 15.040" OR SUSEP OR CNSP OR CNseg OR "seguro-garantia" OR "seguro garantia" OR resseguro OR "grandes riscos" OR "seguro climático" OR "seguro paramétrico")',
            "extra_vip_queries": [
                # Decisão 90 (14/12/2026, A-091): reforço VIP para Marco Legal dos Seguros, CNSP e seguro-garantia
                '("Marco Legal dos Seguros" OR "Lei 15.040" OR CNSP OR "seguro-garantia" OR "performance bond")',
            ],
        },
        "carbono": {
            "nome": "Mercado de Carbono & Transição Climática",
            "query": '("crédito de carbono" OR "mercado de carbono" OR SBCE OR "Fundo Clima" OR "transição ecológica" OR "finanças verdes" OR "Eco Invest")',
            "vip_query": '("mercado de carbono" OR "crédito de carbono" OR SBCE OR "Fundo Clima" OR "transição energética" OR descarbonização)',
            "extra_vip_queries": [
                '(ProBioQAV OR "combustível sustentável de aviação" OR "Combustível do Futuro" OR CORSIA OR "combustível marítimo" OR "descarbonização portuária" OR "corredor verde" OR "SAF aviação" OR "SAF combustível")',
            ],
        },
        "divida": {
            "nome": "Instrumentos de Dívida & Mercado de Capitais",
            "query": '("debêntures de infraestrutura" OR "debêntures incentivadas" OR "Lei 14.801" OR "Lei 12.431" OR REIDI OR FMM OR FNAC OR "fundo garantidor" OR CVM OR ANBIMA) (emissão OR infraestrutura OR tributação OR IOF OR crédito OR regulação)',
            "vip_query": '(debêntures OR "Lei 14.801" OR "Lei 12.431" OR REIDI OR FMM OR FNAC OR "fundo garantidor" OR CVM OR ANBIMA OR BNDES) (infraestrutura OR emissão OR IOF OR tributação OR "crédito privado" OR FIDC)',
        },
        "tech": {
            "nome": "Tecnologia, IA & Gestão Aplicada",
            "query": '("inteligência artificial" OR "data center" OR McKinsey OR GovTech OR automação) (infraestrutura OR energia OR regulação OR governo OR financeiro OR produtividade)',
            "vip_query": '("inteligência artificial" OR "data center" OR McKinsey OR automação) (infraestrutura OR energia OR regulação OR bancos OR seguros OR gestão)',
            "extra_vip_queries": [
                # Decisão 58 (08/12/2026, A-076): ataques/riscos cibernéticos em infraestrutura crítica (Brasil e exterior)
                '("ataque cibernético" OR "ataque hacker" OR ransomware OR cibersegurança OR "segurança cibernética") (porto OR aeroporto OR "autoridade portuária" OR logística OR ferrovia OR rodovia OR energia OR "infraestrutura crítica" OR transporte OR banco OR pagamento)',
                # Decisão 58 (08/12/2026, A-076): criptografia pós-quântica e computação quântica no mercado financeiro e criptoativos
                '("computação quântica" OR "criptografia pós-quântica" OR "pós-quântica" OR "segurança quântica" OR "ameaça quântica") (banco OR financeiro OR cripto OR criptoativo OR blockchain OR pagamento OR bitcoin OR mercado OR regulação)',
            ],
        },
        "politica": {
            "nome": "Política & Articulação Institucional",
            "query": '("reforma ministerial" OR "disputa por ministério" OR "comando de estatal" OR "liderança na Câmara" OR "liderança no Senado" OR "comissão de infraestrutura" OR "comissão de finanças") (Congresso OR governo OR Lula OR Motta OR Alcolumbre)',
            "vip_query": '(ministério OR ministro OR estatal OR estatais OR "reforma ministerial" OR comissão OR liderança OR "Câmara" OR "Senado" OR "Congresso" OR veto OR "medida provisória") (disputa OR troca OR comando OR presidência OR indicação OR articulação OR votação OR infraestrutura OR orçamento)',
        },
        "economia": {
            "nome": "Economia & Política Fiscal/Tributária",
            "query": '("reforma tributária" OR "arcabouço fiscal" OR "meta fiscal" OR Copom OR "Banco Central" OR "Ministério da Fazenda") (regulamentação OR decisão OR impacto OR investimento OR juros OR orçamento)',
            "vip_query": '("reforma tributária" OR Copom OR Selic OR "Banco Central" OR "arcabouço fiscal" OR "política fiscal" OR "orçamento" OR "bloqueio" OR "contingenciamento" OR "Fazenda" OR "PIB" OR "inflação" OR "IPCA" OR "câmbio" OR "PAC")',
        },
    }

    resetar_metricas_google_news()
    ULTIMOS_DESCARTADOS_ANTIGOS.clear()
    ULTIMO_DIAGNOSTICO_VIP.clear()
    ULTIMO_DIAGNOSTICO_ESTATAIS_DELEGADAS.clear()
    margem_dia = calcular_margem_horas(when=when)
    coleta = []
    seen_links = set()

    def adicionar_itens(lista, vertical_tag):
        for it in lista:
            lk = it.get("link", "")
            if "mailchi.mp" in lk or "list-manage.com" in lk or "campaign-archive.com" in lk:
                continue  # salvaguarda: links de boletim de assinante nunca entram no clipping
            if lk and lk not in seen_links:
                seen_links.add(lk)
                it["vertical_original"] = it.get("vertical_original") or vertical_tag
                coleta.append(it)

    def _coletar_fonte(nome_fonte, fn):
        try:
            return fn() or []
        except Exception as e:
            print(f"   [Aviso coleta] Falha na fonte {nome_fonte}: {type(e).__name__}: {e}")
            return []

    # 1. Via Expressa VIP + Varredura Aberta por vertical (VIP ampliado: até 24 VIP + 8 Abertas)
    for key, info in queries.items():
        # 1a. Faixa VIP (Assinaturas & Veículos Prioritários — grupos de até 3 sites sem parênteses + tema, A-062)
        itens_vip = _coletar_fonte(
            f"vip:{key}",
            lambda q=info["vip_query"], k=key: _buscar_vip_em_grupos(q, when=when, max_results=24, margem_horas=margem_dia, vertical_tag=k),
        )
        if len(itens_vip) < 4:
            itens_vip_72 = _coletar_fonte(
                f"vip_72h:{key}",
                lambda q=info["vip_query"], k=key: _buscar_vip_em_grupos(q, when="72h", max_results=24, margem_horas=margem_dia, vertical_tag=k),
            )
            if itens_vip_72:
                itens_vip = itens_vip_72
        adicionar_itens(itens_vip, key)

        # 1a-extra. Buscas VIP complementares (ex.: governança de agências reguladoras, estatais)
        for idx_ex, item_extra in enumerate(info.get("extra_vip_queries", []), 1):
            if isinstance(item_extra, tuple):
                chave_ex, q_extra = item_extra
            else:
                chave_ex = f"{key}_extra" if idx_ex == 1 else f"{key}_extra_{idx_ex}"
                q_extra = item_extra
            itens_extra = _coletar_fonte(
                f"vip_extra:{chave_ex}",
                lambda q=q_extra, k=key, ch=chave_ex: _buscar_vip_em_grupos(q, when=when, max_results=10, margem_horas=margem_dia, vertical_tag=k, chave_metrica=ch),
            )
            adicionar_itens(itens_extra, key)

        # 1b. Faixa Aberta (Descoberta geral)
        itens_abertos = _coletar_fonte(
            f"aberta:{key}",
            lambda q=info["query"], k=key: fetch_google_news(q, when=when, max_results=8, margem_horas=margem_dia, vertical_tag=k),
        )
        if len(itens_abertos) < 4 and when == "24h":
            itens_abertos_48 = _coletar_fonte(
                f"aberta_48h:{key}",
                lambda q=info["query"], k=key: fetch_google_news(q, when="48h", max_results=8, margem_horas=margem_dia, vertical_tag=k),
            )
            if itens_abertos_48:
                itens_abertos = itens_abertos_48
        adicionar_itens(itens_abertos, key)

        # 1b-extra. Buscas abertas complementares (somente verticais com extra_queries_abertas; Decisões 100 e 101, A-096)
        for idx_ab, item_ab in enumerate(info.get("extra_queries_abertas", []), 1):
            if isinstance(item_ab, tuple):
                chave_ab, q_ab = item_ab
            else:
                chave_ab = f"{key}_aberta_extra_{idx_ab}"
                q_ab = item_ab
            try:
                itens_ab_ex = fetch_google_news(q_ab, when=when, max_results=8, margem_horas=margem_dia, vertical_tag=key)
            except Exception as e:
                print(f"   [Aviso] Falha na busca aberta extra {chave_ab}: {type(e).__name__}")
                itens_ab_ex = []
            _registrar_metrica_busca_aberta(chave_ab, q_ab, itens_ab_ex)
            adicionar_itens(itens_ab_ex, key)

    # 1c. Buscas próprias no Google Notícias para Poder360 e Portal BE News (A-054 + Política/Economia)
    buscas_dedicadas = [
        (
            'site:poder360.com.br (infraestrutura OR concessão OR leilão OR porto OR aeroporto OR ferrovia OR rodovia OR hidrovia OR aviação OR ANTT OR ANTAQ OR ANAC OR debêntures OR REIDI OR seguro OR SUSEP OR carbono OR SBCE OR "mercado de capitais")',
            8,
            "infra",
        ),
        (
            'site:poder360.com.br (ANEEL OR ANP OR CCEE OR ONS OR "energia elétrica" OR "setor elétrico" OR "mercado livre de energia" OR petróleo OR "gás natural" OR Petrobras OR Eletrobras OR Enel OR Light OR "leilão de transmissão" OR "leilão de baterias" OR "leilão de energia")',
            6,
            "energia",
        ),
        (
            'site:poder360.com.br (ministério OR estatal OR comissão OR liderança OR Congresso OR Senado OR Câmara OR "reforma ministerial" OR veto)',
            6,
            "politica",
        ),
        (
            'site:poder360.com.br ("reforma tributária" OR Copom OR Selic OR "Banco Central" OR fiscal OR orçamento OR Fazenda OR PIB)',
            6,
            "economia",
        ),
        (
            'site:portalbenews.com.br (infraestrutura OR porto OR aeroporto OR hidrovia OR ferrovia OR rodovia OR transporte OR aviação OR concessão OR leilão OR arrendamento OR dragagem OR ANTAQ OR ANTT OR ANAC OR debêntures OR seguro OR carbono OR logística)',
            8,
            "infra",
        ),
    ]
    for q_ded, max_ded, vert_ded in buscas_dedicadas:
        itens_ded = _coletar_fonte(
            f"dedicada:{vert_ded}",
            lambda q=q_ded, m=max_ded, v=vert_ded: fetch_google_news(q, when=when, max_results=m, margem_horas=margem_dia, vertical_tag=v),
        )
        adicionar_itens(itens_ded, vert_ded)

    # 2. Feeds Diretos Especializados (Agência iNFRA=15, BE News=12, Abdib=10, Capital Reset=10, JOTA=10, a16z=6)
    itens_diretos = _coletar_fonte(
        "feeds_diretos",
        lambda: fetch_direct_rss_feeds(max_per_feed=10, excluir_verticais=("internacional",), limpar_status=True),
    )
    adicionar_itens(itens_diretos, "direto")

    # 3. Newsletters do Gmail via IMAP 993 + Extrator Estruturado Agência iNFRA (com fallback HTTPS 443)
    itens_gmail = _coletar_fonte(
        "gmail_newsletters",
        lambda: fetch_gmail_imap_newsletters(when=when, max_items=35),
    )
    adicionar_itens(itens_gmail, "gmail")

    # 4. Vertical Infraestrutura Internacional (Decisões 79 e 81, A-086): RSS diretos EN + Google News EN/PT + Reconecta (pista)
    itens_internacional = _coletar_fonte(
        "internacional",
        lambda: fetch_internacional_news(when=when, margem_horas=margem_dia, limpar_status=False),
    )
    adicionar_itens(itens_internacional, "internacional")

    # 5. Portal Notícias do Seguro (CNseg) — Vertical Seguros (Decisão 84, A-089)
    itens_ns = _coletar_fonte(
        "noticias_do_seguro",
        lambda: fetch_noticias_do_seguro(margem_horas=margem_dia, max_itens=3, limpar_status=False),
    )
    adicionar_itens(itens_ns, "seguros")

    # 5b. Sites especializados de seguros — Vertical Seguros (Decisões 97 e 103, A-095)
    titulos_ja_coletados = [it.get("title", "") for it in coleta]
    itens_sites_seg = _coletar_fonte(
        "seguros_sites_especializados",
        lambda: fetch_seguros_sites_especializados(
            when=when,
            margem_horas=margem_dia,
            titulos_existentes=titulos_ja_coletados,
        ),
    )
    adicionar_itens(itens_sites_seg, "seguros")

    # 5c. Empresas do setor de transportes — Vertical Infra (Decisões 64 e 67, A-080)
    titulos_ja_coletados_infra = [it.get("title", "") for it in coleta]
    itens_emp_infra = _coletar_fonte(
        "infra_empresas_monitoradas",
        lambda: fetch_infra_empresas_monitoradas(
            when=when,
            margem_horas=margem_dia,
            titulos_existentes=titulos_ja_coletados_infra,
        ),
    )
    adicionar_itens(itens_emp_infra, "infra")

    # 5d. Autoridades portuárias dos portos delegados — Vertical Estatais (Decisões 106, 108 e 109, A-098)
    # Roda após todas as outras buscas do Google Notícias, com pausa de 1 s e falha isolada.
    itens_delegadas = _coletar_fonte(
        "estatais_delegadas",
        lambda: fetch_estatais_delegadas_news(
            when=when,
            margem_horas=margem_dia,
            pausa_seg=1.0,
            limpar_diagnostico=True,
        ),
    )
    adicionar_itens(itens_delegadas, "estatais")

    return coleta


if __name__ == "__main__":
    dados = fetch_all_raw_news(when="24h")
    print(f"Total de notícias brutas coletadas: {len(dados)}")
    por_fonte = {}
    for d in dados:
        por_fonte[d["source"]] = por_fonte.get(d["source"], 0) + 1
    print("Distribuição por fonte:", por_fonte)
