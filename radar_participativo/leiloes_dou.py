"""
Atualização diária da aba Leilões (A-122), por regras fixas, sem inteligência artificial:
1. Seção 3 do Diário Oficial (arquivos já guardados pelo radar): suspensão, nova data, edital e resultado.
2. Página de cada projeto na ANTAQ: etapa oficial (estudos, TCU, edital, leilão, contrato).
O que não é um desses quatro tipos (esclarecimentos, garantias, atas) é contado e não aparece.
Os eventos ficam em leiloes_eventos.json, para a suspensão não sumir quando sair da janela de 30 dias.
"""
import concurrent.futures
import datetime
import hashlib
import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
import urllib3

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

PASTA = Path(__file__).parent
ARQ_CARTEIRA = PASTA / "carteira_leiloes.json"
ARQ_EVENTOS = PASTA / "leiloes_eventos.json"
PASTA_CACHE = PASTA / "cache_dou"
ULTIMO_DIAGNOSTICO: Dict[str, Any] = {}

ORGAOS = (("Transportes Terrestres", "ANTT"), ("Transportes Aquaviários", "ANTAQ"), ("Aviação Civil", "ANAC"),
          ("Ministério de Portos e Aeroportos", "MPOR"), ("Ministério dos Transportes", "MT"))
ROTULOS = {"SUSPENSAO": "⏸️ Suspensão", "NOVA_DATA": "📅 Nova data", "RESULTADO": "✅ Resultado", "EDITAL": "📢 Edital"}
RX_CERTAME = re.compile(r"edital de processo competitivo|procedimento competitivo|processo competitivo|leil[aã]o|comiss[aã]o de outorga|"
                        r"edital de concess[aã]o|edital de chamamento n.{0,40}autoriza[cç][aã]o", re.I)
RX_FORA = re.compile(r"preg[aã]o|leiloeir[oa]|bens (?:inserv|m[oó]veis)|ve[ií]culos|sucata|credenciamento|termo aditivo|extrato de contrato|"
                     r"audi[eê]ncia p[uú]blica n", re.I)
RX_TIPO = (
    ("SUSPENSAO", re.compile(r"suspens[aã]o (?:tempor[aá]ria )?(?:do|da) (?:certame|leil[aã]o|licita[cç][aã]o|sess[aã]o|edital|processo competitivo)|"
                             r"fica(?:m)? suspens[oa]s?|suspende(?:r)? (?:o|a) (?:certame|leil[aã]o|licita[cç][aã]o|sess[aã]o)", re.I)),
    ("NOVA_DATA", re.compile(r"ficam? alterad[oa]s? (?:os?|as?) (?:eventos?|datas?|cronograma)|ficam? adiad[oa]s?|altera[cç][aã]o (?:do|no|ao) (?:anexo \d+ - )?cronograma|"
                             r"nov[oa] (?:data|cronograma) (?:da|do|de|para)|remarcad[oa]|prorroga[cç][aã]o[^.]{0,90}prazo", re.I)),
    ("RESULTADO", re.compile(r"resultado (?:do|de) julgamento|declara-se.{0,120}vencedora|como vencedora|homologa(?:do|r|[cç][aã]o d)[^.]{0,60}resultado|"
                             r"resultado referente ao", re.I)),
    ("EDITAL", re.compile(r"torna p[uú]blic[oa] (?:que realizar[aá]|a publica[cç][aã]o do edital|o edital)|aviso de (?:licita[cç][aã]o|leil[aã]o)", re.I)),
)


def _limpo(t: str) -> str:
    return re.sub(r"\s+", " ", t or "").strip()


def classificar(titulo: str, texto: str) -> Optional[str]:
    """Tipo do aviso, ou None quando não é de certame de concessão ou é rotina."""
    t = _limpo(texto)
    if RX_FORA.search(titulo + " " + t[:400]) or not RX_CERTAME.search(t[:900]):
        return None
    # Retificação de texto anterior cita o assunto sem ser o fato novo
    if re.search(r"retificar a data constante do cabe[cç]alho", t, re.I):
        return "ROTINA"
    for tipo, rx in RX_TIPO:
        if rx.search(titulo + " " + t[:2500]):
            return tipo
    return "ROTINA"


def _trecho(tipo: str, texto: str) -> str:
    """Frase literal do ato que contém o fato, a partir do início da oração."""
    t = _limpo(texto)
    m = None
    if tipo == "RESULTADO":
        m = re.search(r"declara-se|como vencedora|homologa", t, re.I)
    m = m or dict(RX_TIPO)[tipo].search(t) or RX_CERTAME.search(t)
    ini = 0
    for marca in (r"(?<!S\.A)\. (?=[A-ZÀ-Ú])", r"COMUNICAR(?:,? (?:que:?|o que segue:?))? ?", r"comunica(?:r)? que:? ", r", comunica (?=a )", r"\b[IVX]+ - ", r"; "):
        for x in re.finditer(marca, t):
            if x.end() <= m.start():
                ini = max(ini, x.end())
    if m.start() - ini > 420:
        ini = m.start()
    s = re.sub(r"^(?:[IVX]+ - |que:? )+", "", t[ini:ini + 520].lstrip(" .:;,"))
    fim = re.search(r"(?<!S\.A)(?<!nº)\. (?=[A-ZÀ-Ú])", s[90:])
    if fim:
        s = s[:90 + fim.start() + 1]
    corte = re.search(r":? (?:EVENTO DESCRI|Eventos Descri)", s)
    if corte:
        s = s[:corte.start()] + "."
    if len(s) >= 500:
        s = s[:480].rsplit(" ", 1)[0] + "..."
    return s[:1].upper() + s[1:]


def _objeto(texto: str) -> str:
    t = _limpo(texto)
    m = re.search(r"a[cç][oõ]es da (.{8,170}?)(?:,| vem a p[uú]blico|(?<!S\.A)\. )", t, re.I)
    if m:
        return "Venda das ações da " + m.group(1).strip()
    for rx in (r"(?:para|de) concess[aã]o d[oa] (.{8,150}?)(?:,| vem a p[uú]blico|\. )",
               r"explora[cç][aã]o d[oa] (.{8,120}?)(?:,| vem a p[uú]blico|\. )"):
        m = re.search(rx, t, re.I)
        if m:
            return m.group(1).strip()
    return ""


def _datas(janela: int, ref: datetime.date) -> List[datetime.date]:
    return [ref - datetime.timedelta(days=k) for k in range(janela, -1, -1)]


def ler_eventos_secao3(ref: datetime.date, janela: int = 30) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    eventos, cont, vistos = [], {"avisos_certame": 0, "rotina": 0, "dias_lidos": 0}, set()
    for d in _datas(janela, ref):
        arq = PASTA_CACHE / f"dou_{d:%d-%m-%Y}_do3.json"
        try:
            j = json.loads(arq.read_text(encoding="utf-8"))
        except Exception:
            continue
        cont["dias_lidos"] += 1
        for i in (j if isinstance(j, list) else j.get("itens") or []):
            h = i.get("hierarchyStr") or ""
            orgao = next((s for n, s in ORGAOS if n in h), None)
            if not orgao:
                continue
            texto, titulo = i.get("texto_integral") or i.get("content") or "", _limpo(i.get("title"))
            tipo = classificar(titulo, texto)
            if tipo is None:
                continue
            chave = hashlib.sha1(_limpo(texto).encode("utf-8")).hexdigest()[:12]
            if chave in vistos:
                continue
            vistos.add(chave)
            cont["avisos_certame"] += 1
            if tipo == "ROTINA":
                cont["rotina"] += 1
                continue
            ed = re.search(r"EDITAL[^.]{0,60}?N[ºo°.]*\s*0*(\d+/\d{4})|LEIL[AÃ]O\s+N[ºo°.]*\s*0*(\d+/\d{4})", texto, re.I)
            eventos.append({"chave": chave, "data_iso": d.isoformat(), "data_br": f"{d:%d/%m/%Y}", "orgao": orgao, "tipo": tipo,
                            "titulo": titulo, "trecho": _trecho(tipo, texto), "url": i.get("url_oficial") or "",
                            "edital": (ed.group(1) or ed.group(2)) if ed else "", "objeto": _objeto(texto),
                            "tem_vencedora": bool(re.search(r"na qualidade de compradora|declarada vencedora|como vencedora", _limpo(texto), re.I)), "texto_busca": _limpo(texto)[:1500]})
    return eventos, cont


def ler_etapas_antaq(projetos: List[Dict[str, Any]]) -> Dict[str, Dict[str, str]]:
    """Etapas publicadas na página de cada projeto da ANTAQ. Falha devolve o projeto fora do resultado."""
    def um(p):
        try:
            r = requests.get(p["pagina_antaq"], headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "pt-BR"}, verify=False, timeout=20)
            t = re.sub(r"\\u([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), r.text) if r.status_code == 200 else ""
            m = re.search(r"Status do projeto\s*--\s*([^\"\\]{20,600})", t)
            if not m:
                return p["id"], None
            return p["id"], {k.strip(): v.strip(" .") for k, v in (x.split(":", 1) for x in m.group(1).split(";") if ":" in x)}
        except Exception:
            return p["id"], None
    alvo = [p for p in projetos if p.get("pagina_antaq")]
    with concurrent.futures.ThreadPoolExecutor(3) as ex:
        return {k: v for k, v in ex.map(um, alvo) if v}


def _data_br(s: str) -> Optional[datetime.date]:
    m = re.search(r"(\d{2})/(\d{2})/(\d{4})(?!.*\d{2}/\d{2}/\d{4})", s or "")
    return datetime.date(int(m.group(3)), int(m.group(2)), int(m.group(1))) if m else None


def aplicar_etapa_antaq(p: Dict[str, Any], et: Dict[str, str], hoje: datetime.date) -> None:
    leilao, edital, tcu = et.get("Leilão de Projeto", ""), et.get("Regularidade Processual", ""), et.get("TCU", "")
    partes = [f"{r}: {v}" for r, v in (("TCU", tcu), ("edital", edital), ("leilão", leilao), ("contrato", et.get("Contrato", ""))) if v]
    p["etapa_antaq"] = "; ".join(partes)
    if p["fase_leilao"] in ("REALIZADO_RECENTE", "SUSPENSO"):
        return
    sessao = _data_br(leilao)
    if leilao.startswith("concluído"):
        p["fase_leilao"] = "REALIZADO_RECENTE"
    elif edital.startswith("concluído"):
        p["fase_leilao"] = "EDITAL_PUBLICADO"
        if sessao:
            p["data_evento_iso"] = sessao.isoformat()
            p["data_evento_br"] = f"Sessão marcada para {sessao:%d/%m/%Y}"


def aplicar_eventos(projetos: List[Dict[str, Any]], eventos: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    novos: Dict[str, Dict[str, Any]] = {}
    for e in sorted(eventos, key=lambda x: x["data_iso"]):
        p = next((p for p in projetos if p.get("padrao_dou") and re.search(p["padrao_dou"], e["texto_busca"], re.I)), None)
        if p is None:
            chave = f"{e['orgao']}_{e['edital'] or e['chave']}".replace("/", "_")
            p = novos.get(chave)
            if p is None:
                aer = e["orgao"] == "ANAC"
                por = e["orgao"] in ("ANTAQ", "MPOR")
                obj = e["objeto"] or e["titulo"]
                p = novos[chave] = {
                    "id": f"LEILAO_DOU_{chave}", "setor": "aeroportos" if aer else "portos_hidrovias" if por else "rodovias_ferrovias",
                    "setor_nome": "✈️ Aeroportos (ANAC)" if aer else "⚓ Portos & Hidrovias (ANTAQ)" if por else "🛣️ Rodovias & Ferrovias (MT / ANTT)",
                    "orgao_sigla": e["orgao"], "codigo_ativo": f"EDITAL {e['edital']}" if e["edital"] else "DIÁRIO OFICIAL",
                    "titulo": obj[:1].upper() + obj[1:], "fase_leilao": "EDITAL_PUBLICADO", "capex_estimado": "Ver edital", "prazo_concessao": "Ver edital",
                    "data_evento_br": "Ver Diário Oficial", "data_evento_iso": "", "local_certame": "", "situacao": "",
                    "fonte_referencia": "Diário Oficial da União, Seção 3 (leitura automática)", "data_conferencia": e["data_br"],
                    "url": e["url"], "documentos": [], "automatico": True,
                }
        p.setdefault("eventos_dou", []).insert(0, e)
        conf = _data_br(p.get("data_conferencia", ""))
        if p.get("automatico"):
            p["data_conferencia"], p["url"] = e["data_br"], e["url"]
            p["documentos"] = [{"rotulo": f"📰 Diário Oficial {e['data_br']}", "url": e["url"], "categoria": "EDITAL"}]
        elif conf and datetime.date.fromisoformat(e["data_iso"]) <= conf:
            continue  # já considerado na conferência feita à mão
        if e["tipo"] == "SUSPENSAO":
            p["fase_leilao"] = "SUSPENSO"
        elif e["tipo"] == "RESULTADO" or e.get("tem_vencedora"):
            p["fase_leilao"] = "REALIZADO_RECENTE"
        elif e["tipo"] == "EDITAL" or (e["tipo"] == "NOVA_DATA" and p["fase_leilao"] in ("SUSPENSO", "FASE_NAO_CONFIRMADA")):
            p["fase_leilao"] = "EDITAL_PUBLICADO"
    return projetos + list(novos.values())


def marcar_sessao_vencida(projetos: List[Dict[str, Any]], hoje: datetime.date) -> None:
    """Data da sessão passou e ninguém registrou o resultado: o cartão avisa, em vez de seguir como edital aberto."""
    for p in projetos:
        try:
            s = datetime.date.fromisoformat(p.get("data_evento_iso") or "")
        except ValueError:
            continue
        p["dias_restantes"] = (s - hoje).days
        if s < hoje and p["fase_leilao"] == "EDITAL_PUBLICADO":
            p["fase_leilao"] = "RESULTADO_A_CONFERIR"


def carregar_carteira() -> List[Dict[str, Any]]:
    return json.loads(ARQ_CARTEIRA.read_text(encoding="utf-8"))["projetos"]


def atualizar_leiloes(projetos: List[Dict[str, Any]], data_ref: Optional[datetime.date] = None, com_rede: bool = True) -> List[Dict[str, Any]]:
    """Nunca derruba o radar: em falha, devolve a carteira como veio."""
    hoje = data_ref or datetime.date.today()
    diag = {"estado": "respondeu", "erro": "", "eventos": 0, "rotina": 0}
    try:
        try:
            guardados = json.loads(ARQ_EVENTOS.read_text(encoding="utf-8"))
        except Exception:
            guardados = []
        lidos, cont = ler_eventos_secao3(hoje)
        tudo = {e["chave"]: e for e in guardados}
        tudo.update({e["chave"]: e for e in lidos})
        eventos = sorted(tudo.values(), key=lambda e: e["data_iso"])
        limite = (hoje - datetime.timedelta(days=180)).isoformat()
        eventos = [e for e in eventos if e["data_iso"] >= limite]
        if lidos:
            ARQ_EVENTOS.write_bytes(json.dumps(eventos, ensure_ascii=False, indent=1).encode("utf-8"))
        etapas = ler_etapas_antaq(projetos) if com_rede else {}
        for p in projetos:
            if p["id"] in etapas:
                aplicar_etapa_antaq(p, etapas[p["id"]], hoje)
        projetos = aplicar_eventos(projetos, eventos)
        marcar_sessao_vencida(projetos, hoje)
        ordem = {"SUSPENSO": 0, "RESULTADO_A_CONFERIR": 1, "EDITAL_PUBLICADO": 2, "AVALIACAO_TCU_AJUSTES": 3, "ESTRUTURACAO_AUDIENCIA": 4, "FASE_NAO_CONFIRMADA": 5}
        projetos.sort(key=lambda p: ordem.get(p["fase_leilao"], 9))
        diag.update({"eventos": len(eventos), **cont, "etapas_antaq": len(etapas)})
    except Exception as e:
        diag.update({"estado": "falhou", "erro": str(e)[:200]})
        print(f"   [Aviso Leilões] Atualização automática não aplicada nesta rodada: {e}")
    ULTIMO_DIAGNOSTICO.clear()
    ULTIMO_DIAGNOSTICO.update(diag)
    return projetos
