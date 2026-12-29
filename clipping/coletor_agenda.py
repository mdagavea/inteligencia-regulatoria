"""Coletor da Agenda Única dos próximos 7 dias (STF, Plenário do TCU e comissões do Congresso).

Fontes oficiais (sem IA, Decisões 51, 65, 74, 75 e 76 — Pacote A-056 v1.1):
- Câmara dos Deputados: https://dadosabertos.camara.leg.br/api/v2/eventos
- Senado Federal: https://legis.senado.leg.br/dadosabertos/comissao/agenda/{inicio}/{fim}
- TCU (Plenário): https://portal.tcu.gov.br/sessoes e PDFs oficiais de pauta
- STF (Plenário e Plenário Virtual): https://portal.stf.jus.br/pauta/

Temas e comissões-alvo são lidos exclusivamente de `clipping/termos_legislativo.json`.
Conteúdo baixado de APIs, páginas e PDFs oficiais é tratado estritamente como dado.
"""

from __future__ import annotations

import datetime
import hashlib
import html
import http.client
import io
import json
import re
import ssl
import time
import urllib.error
import urllib.request
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup

import coletor_legislativo as cl

CAMARA_API = cl.CAMARA_API
SENADO_API = cl.SENADO_API
TCU_SESSOES_URL = "https://portal.tcu.gov.br/sessoes"
STF_PAUTA_URL = "https://portal.stf.jus.br/pauta/"

HEADERS_API = dict(cl.HEADERS_API)
HEADERS_WEB = {
    "User-Agent": HEADERS_API["User-Agent"],
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

TIPOS_CERIMONIAIS_CAMARA = (
    "sessao solene",
    "homenagem",
    "entrega de premio",
    "sessao nao deliberativa solene",
    "sessao deliberativa solene",
    "comemoracao",
)

SITUACOES_CANCELADAS = (
    "cancelada",
    "cancelado",
    "suspensa",
    "suspenso",
    "nao realizada",
    "nao realizado",
)

CARGOS_AUTORIDADE_EXCECAO = (
    "ministro",
    "ministra",
    "secretario-executivo",
    "secretaria-executiva",
    "secretario executivo",
    "secretaria executiva",
    "secretario nacional",
    "secretaria nacional",
    "diretor-geral",
    "diretora-geral",
    "diretor geral",
    "diretora geral",
    "diretor-presidente",
    "diretora-presidente",
    "diretor presidente",
    "diretora presidente",
    "diretor",
    "diretora",
    "superintendente",
    "presidente",
)

ORGAOS_AUTORIDADE_EXCECAO = (
    "portos e aeroportos",
    "ministerio dos transportes",
    "ministro dos transportes",
    "ministro de estado dos transportes",
    "antaq",
    "agencia nacional de transportes aquaviarios",
    "anac",
    "agencia nacional de aviacao civil",
    "antt",
    "agencia nacional de transportes terrestres",
)


def _limpar_html(texto: str) -> str:
    if not texto:
        return ""
    s = html.unescape(str(texto))
    s = re.sub(r"<\s*br\s*/?\s*>", "\n", s, flags=re.I)
    s = re.sub(r"</\s*(?:p|li|div|tr)\s*>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    linhas = [" ".join(ln.split()) for ln in s.splitlines()]
    return "\n".join(ln for ln in linhas if ln)


def _extrair_assunto_e_convidados_camara(descricao: str) -> tuple[str, list[str]]:
    limpa = _limpar_html(descricao)
    if not limpa:
        return "", []
    # Tenta primeiro cabeçalho explícito ("Convidados:", "Participantes:", "Expositores:")
    m = re.search(r"\b(?:convidados|participantes|expositores)\s*:", limpa, re.I)
    if m:
        assunto = " ".join(limpa[: m.start()].split())
        bloco_conv = limpa[m.end() :]
    else:
        # Se não houver cabeçalho explícito, verifica lista numerada de convidados ("1) NOME...")
        m_num = re.search(r"(?:^|\n)\s*1\s*[\)\.]\s+", limpa)
        if not m_num:
            return " ".join(limpa.split()), []
        assunto = " ".join(limpa[: m_num.start()].split())
        bloco_conv = limpa[m_num.start() :]

    # Separa cada convidado individualmente (por item numerado "N)" ou "N." ou linha em branco)
    itens_brutos = re.split(r"(?:^|\n)\s*\d+\s*[\)\.]\s+", bloco_conv)
    convidados: list[str] = []
    for item in itens_brutos:
        ln_limpa = " ".join(item.split()).strip(" ;,-")
        if not ln_limpa or ln_limpa.lower().startswith("(req "):
            continue
        if len(ln_limpa) >= 5:
            convidados.append(cl.truncar_ementa(ln_limpa, 180))
        if len(convidados) >= 12:
            break
    if not assunto:
        assunto = " ".join(limpa.split())
    return assunto, convidados


def _tem_autoridade_transporte_convidada(texto: str, convidados: list[str] | None = None) -> tuple[bool, str]:
    """Exceção (Seção 1 / Decisão 77): cargo e órgão devem estar no MESMO convidado (ou mesmo trecho isolado)."""
    unidades: list[str] = []
    if convidados:
        unidades.extend(str(c) for c in convidados if c)
    # Também analisa o assunto principal (sem a lista de convidados) dividido por ponto/ponto-e-vírgula/quebra
    if texto:
        for trecho in re.split(r"[\n;•]+", str(texto)):
            if trecho.strip():
                unidades.append(trecho.strip())

    for unidade in unidades:
        tn = cl.normalizar_texto(unidade)
        if not tn:
            continue
        org_hit = next((o for o in ORGAOS_AUTORIDADE_EXCECAO if cl._casa_exato(tn, o)), "")
        if not org_hit:
            continue
        # Evita confundir nome do órgão ("Secretaria Nacional de ...") com cargo de dirigente
        tn_sem_orgao_sec = re.sub(
            r"\b(?:gerente|coordenador\w*|assessor\w*|analista|especialista|representante)\b.{0,50}\bsecretaria\s+(?:nacional|executiva)\b",
            " ",
            tn,
        )
        # Também remove "secretaria nacional de ..." quando precedida de cargo não-dirigente ou isolada como nome de departamento
        tn_sem_orgao_sec = re.sub(r"\bsecretaria\s+nacional\s+d[aeo]\b", " ", tn_sem_orgao_sec)
        cargo_hit = next((c for c in CARGOS_AUTORIDADE_EXCECAO if cl._casa_exato(tn_sem_orgao_sec, c)), "")
        if cargo_hit:
            return True, f"excecao_convidado:{cargo_hit}+{org_hit}"
    return False, ""


def _eh_tipo_cerimonial(descricao_tipo: str, assunto: str = "") -> bool:
    tn = cl.normalizar_texto(descricao_tipo)
    if any(p in tn for p in TIPOS_CERIMONIAIS_CAMARA):
        return True
    an = cl.normalizar_texto(assunto)
    if an.startswith("homenagem ") or an.startswith("sessao solene"):
        return True
    return False


def _eh_situacao_cancelada(situacao: str) -> bool:
    sn = cl.normalizar_texto(situacao)
    return any(p in sn for p in SITUACOES_CANCELADAS)


def _garantir_lista(val: Any) -> list[Any]:
    if not val:
        return []
    if isinstance(val, list):
        return val
    return [val]


def _hora_brt() -> str:
    """Retorna a hora atual de Brasília no formato HH:MM."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo("America/Sao_Paulo")).strftime("%H:%M")
    except Exception:
        return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=-3))).strftime("%H:%M")


def _get_com_retry(sess: requests.Session, url: str, params: dict[str, Any] | None = None, headers: dict[str, str] | None = None, timeout: int = 30) -> requests.Response:
    ultimo_erro: Exception | None = None
    for k in range(3):
        try:
            resp = sess.get(url, params=params, headers=headers, timeout=timeout)
            if resp.status_code in (429, 500, 502, 503, 504) and k < 2:
                time.sleep(2.0 * (k + 1))
                continue
            return resp
        except Exception as e:
            ultimo_erro = e
            if k < 2:
                time.sleep(2.0 * (k + 1))
    raise RuntimeError(f"Falha ao consultar {url}: {ultimo_erro}")


def coletar_agenda_camara(
    data_inicio: str,
    data_fim: str,
    cfg: dict[str, Any] | None = None,
    sess: requests.Session | None = None,
) -> dict[str, Any]:
    """Coleta eventos futuros/agendados da Câmara dos Deputados via /api/v2/eventos."""
    cfg = cfg or cl.carregar_termos()
    sess = sess or cl._criar_sessao()
    aprovados: list[dict[str, Any]] = []
    descartados: list[dict[str, Any]] = []
    fora_por_comissao: list[dict[str, Any]] = []
    brutos: list[dict[str, Any]] = []

    try:
        eventos: list[dict[str, Any]] = []
        pag = 1
        while pag <= 10:
            resp = _get_com_retry(
                sess,
                f"{CAMARA_API}/eventos",
                params={
                    "dataInicio": data_inicio,
                    "dataFim": data_fim,
                    "itens": 100,
                    "pagina": pag,
                    "ordem": "ASC",
                    "ordenarPor": "dataHoraInicio",
                },
                headers=HEADERS_API,
            )
            if resp.status_code != 200:
                erro_tec = f"Câmara (/api/v2/eventos) respondeu HTTP {resp.status_code}"
                print(f"   [AGENDA] Falha técnica Câmara: {erro_tec}", flush=True)
                return {
                    "fonte": "Câmara",
                    "disponivel": False,
                    "aviso_falha": f"Agenda da Câmara indisponível às {_hora_brt()}",
                    "erro_tecnico": erro_tec,
                    "eventos": [],
                    "descartados": [],
                    "fora_por_comissao": [],
                    "brutos": [],
                    "total_lidos": 0,
                }
            dados = resp.json().get("dados") or []
            eventos.extend(dados)
            if len(dados) < 100:
                break
            pag += 1

        for ev in eventos:
            eid = ev.get("id")
            dh = str(ev.get("dataHoraInicio") or "")
            data_iso = dh[:10]
            hora = dh[11:16] if len(dh) >= 16 else ""
            tipo = str(ev.get("descricaoTipo") or "").strip()
            situacao = str(ev.get("situacao") or "").strip()
            orgs = ev.get("orgaos") or []
            siglas = [str(o.get("sigla") or "").strip() for o in orgs if o.get("sigla")]
            nomes = [str(o.get("nome") or "").strip() for o in orgs if o.get("nome")]
            orgao_sigla = siglas[0] if siglas else ""
            orgao_nome = nomes[0] if nomes else orgao_sigla
            link = f"https://www.camara.leg.br/evento-legislativo/{eid}" if eid else "https://www.camara.leg.br/agenda"
            desc_bruta = str(ev.get("descricao") or "")
            assunto_full, convidados = _extrair_assunto_e_convidados_camara(desc_bruta)
            assunto_trunc = cl.truncar_ementa(assunto_full or tipo, 240)

            brutos.append({
                "id": eid,
                "orgao": orgao_sigla,
                "data": data_iso,
                "hora": hora,
                "tipo": tipo,
                "situacao": situacao,
                "assunto": assunto_trunc,
                "link": link,
            })

            if _eh_situacao_cancelada(situacao):
                descartados.append({
                    "casa": "Câmara",
                    "orgao": orgao_sigla,
                    "data": data_iso,
                    "tipo": tipo,
                    "assunto": assunto_trunc,
                    "motivo": f"situacao:{situacao}",
                    "link": link,
                })
                continue

            if _eh_tipo_cerimonial(tipo, assunto_full):
                descartados.append({
                    "casa": "Câmara",
                    "orgao": orgao_sigla,
                    "data": data_iso,
                    "tipo": tipo,
                    "assunto": assunto_trunc,
                    "motivo": f"tipo_cerimonial:{tipo}",
                    "link": link,
                })
                continue

            texto_analise = " ".join(p for p in (assunto_full, " ".join(convidados)) if p)
            cls_ev = cl.classificar_temas(texto_analise, config=cfg)
            temas = list(cls_ev["temas"])
            termos = list(cls_ev["termos"])
            processos_match: list[dict[str, Any]] = []
            total_itens_pauta = 0
            outros_itens_pauta: list[str] = []

            # Para reuniões deliberativas em comissão potencialmente permitida, lê /pauta
            eh_delib = "deliberativ" in cl.normalizar_texto(tipo) or "votacao" in cl.normalizar_texto(assunto_full)
            comissao_pode_entrar_pauta = any(
                cl._comissao_audiencia_permitida(s, "", cfg, temas=["portos_aquaviario", "licenciamento_comunidades", "carbono"])
                for s in (siglas or [""])
            )
            if eh_delib and eid and comissao_pode_entrar_pauta:
                try:
                    rp = _get_com_retry(sess, f"{CAMARA_API}/eventos/{eid}/pauta", headers=HEADERS_API, timeout=20)
                    if rp.status_code == 200:
                        for item in rp.json().get("dados") or []:
                            prop_p = item.get("proposicao_") or {}
                            prop_rel = item.get("proposicaoRelacionada_") or {}
                            sig_raw = str(prop_p.get("siglaTipo") or "").strip().upper()
                            # Quando proposicao_ é parecer/substitutivo (PRL/SBT/EMP/RDT) ou sem ano, a proposição principal está em proposicaoRelacionada_
                            eh_parecer = sig_raw in ("PRL", "SBT", "EMP", "RDT") or not prop_p.get("ano")
                            prop = prop_rel if (eh_parecer and prop_rel) else (prop_p or prop_rel)
                            sig_p = str(prop.get("siglaTipo") or "").strip()
                            num_p = prop.get("numero")
                            ano_p = prop.get("ano")
                            ementa_p = str(prop.get("ementa") or prop_p.get("ementa") or item.get("titulo") or "").strip()
                            ident_p = f"{sig_p} {num_p}/{ano_p}".strip() if (sig_p and num_p and ano_p) else str(item.get("titulo") or "").strip()
                            total_itens_pauta += 1
                            cls_p = cl.classificar_temas(ementa_p, config=cfg, sigla=sig_p)
                            if not cls_p["casou"] and prop is prop_rel and prop_p.get("ementa"):
                                cls_alt = cl.classificar_temas(str(prop_p.get("ementa")), config=cfg, sigla=sig_p)
                                if cls_alt["casou"]:
                                    cls_p = cls_alt
                            if cls_p["casou"]:
                                for tm in cls_p["temas"]:
                                    if tm not in temas:
                                        temas.append(tm)
                                for tr in cls_p["termos"]:
                                    if tr not in termos:
                                        termos.append(tr)
                                processos_match.append({
                                    "identificacao": ident_p,
                                    "ementa": cl.truncar_ementa(ementa_p, 160),
                                    "temas": cls_p["temas"],
                                    "termos": cls_p["termos"],
                                })
                            elif ident_p and len(outros_itens_pauta) < 10:
                                outros_itens_pauta.append(ident_p)
                except Exception:
                    pass

            exc_ok, exc_motivo = _tem_autoridade_transporte_convidada(assunto_full, convidados)
            if exc_ok and exc_motivo not in termos:
                termos.append(exc_motivo)

            if not temas and not exc_ok:
                descartados.append({
                    "casa": "Câmara",
                    "orgao": orgao_sigla,
                    "data": data_iso,
                    "tipo": tipo,
                    "assunto": assunto_trunc,
                    "motivo": cls_ev["motivo_descarte"] or "sem_termo",
                    "link": link,
                })
                continue

            comissao_ok = exc_ok or any(
                cl._comissao_audiencia_permitida(s, "", cfg, temas=temas) for s in (siglas or [""])
            )
            if not comissao_ok:
                registro_fora = {
                    "casa": "Câmara",
                    "orgao_sigla": orgao_sigla,
                    "orgao_nome": orgao_nome,
                    "data": data_iso,
                    "hora": hora,
                    "tipo": tipo,
                    "assunto": assunto_trunc,
                    "temas": temas,
                    "termos_casados": termos,
                    "link": link,
                }
                fora_por_comissao.append(registro_fora)
                descartados.append({
                    "casa": "Câmara",
                    "orgao": orgao_sigla,
                    "data": data_iso,
                    "tipo": tipo,
                    "assunto": assunto_trunc,
                    "motivo": f"fora_por_comissao:{orgao_sigla}",
                    "termos_casados": termos,
                    "link": link,
                })
                continue

            aprovados.append({
                "id_evento": f"CAMARA-{eid}",
                "casa": "Câmara",
                "bloco": "Congresso",
                "orgao_sigla": orgao_sigla,
                "orgao_nome": orgao_nome,
                "data": data_iso,
                "hora": hora,
                "data_hora": f"{data_iso}T{hora}" if hora else data_iso,
                "tipo": tipo or "Reunião",
                "assunto": assunto_trunc,
                "processos": processos_match,
                "total_itens_pauta": total_itens_pauta,
                "outros_itens_pauta": outros_itens_pauta,
                "convidados": convidados[:5],
                "link": link,
                "temas": temas,
                "termos_casados": list(dict.fromkeys(termos)),
                "novo": False,
            })

        return {
            "fonte": "Câmara",
            "disponivel": True,
            "aviso_falha": "",
            "erro_tecnico": "",
            "eventos": aprovados,
            "descartados": descartados,
            "fora_por_comissao": fora_por_comissao,
            "brutos": brutos,
            "total_lidos": len(eventos),
        }
    except Exception as e:
        erro_tec = str(e)
        print(f"   [AGENDA] Falha técnica Câmara: {erro_tec}", flush=True)
        return {
            "fonte": "Câmara",
            "disponivel": False,
            "aviso_falha": f"Agenda da Câmara indisponível às {_hora_brt()}",
            "erro_tecnico": erro_tec,
            "eventos": [],
            "descartados": [],
            "fora_por_comissao": [],
            "brutos": [],
            "total_lidos": 0,
        }


def coletar_agenda_senado(
    data_inicio: str,
    data_fim: str,
    cfg: dict[str, Any] | None = None,
    sess: requests.Session | None = None,
) -> dict[str, Any]:
    """Coleta reuniões e audiências agendadas no Senado Federal via /dadosabertos/comissao/agenda."""
    cfg = cfg or cl.carregar_termos()
    sess = sess or cl._criar_sessao()
    aprovados: list[dict[str, Any]] = []
    descartados: list[dict[str, Any]] = []
    fora_por_comissao: list[dict[str, Any]] = []
    brutos: list[dict[str, Any]] = []

    d_ini = data_inicio.replace("-", "")
    d_fim = data_fim.replace("-", "")
    url = f"{SENADO_API}/comissao/agenda/{d_ini}/{d_fim}"

    try:
        resp = _get_com_retry(sess, url, headers=HEADERS_API)
        if resp.status_code != 200:
            erro_tec = f"Senado (/comissao/agenda) respondeu HTTP {resp.status_code}"
            print(f"   [AGENDA] Falha técnica Senado: {erro_tec}", flush=True)
            return {
                "fonte": "Senado",
                "disponivel": False,
                "aviso_falha": f"Agenda do Senado indisponível às {_hora_brt()}",
                "erro_tecnico": erro_tec,
                "eventos": [],
                "descartados": [],
                "fora_por_comissao": [],
                "brutos": [],
                "total_lidos": 0,
            }
        payload = resp.json()
        reunioes = _garantir_lista(
            payload.get("AgendaReuniao", {}).get("reunioes", {}).get("reuniao")
        )

        for reu in reunioes:
            cod = str(reu.get("codigo") or "")
            col = reu.get("colegiadoCriador") or {}
            orgao_sigla = str(col.get("sigla") or "").strip()
            orgao_nome = str(col.get("nome") or orgao_sigla).strip()
            dh = str(reu.get("dataInicio") or "")
            data_iso = dh[:10]
            hora = dh[11:16] if len(dh) >= 16 else ""
            situacao = str(reu.get("situacao") or "").strip()
            link = (
                str(reu.get("urlUltimaPautaSimplesPublicada") or "").strip()
                or f"https://legis.senado.leg.br/comissoes/reuniao?reuniao={cod}"
            )

            partes = _garantir_lista(reu.get("partes"))
            tipos_parte: list[str] = []
            finalidades: list[str] = []
            convidados: list[str] = []
            processos_match: list[dict[str, Any]] = []
            total_itens_pauta = 0
            outros_itens_pauta: list[str] = []
            temas: list[str] = []
            termos: list[str] = []
            motivo_base = "sem_termo"

            for pt in partes:
                if not isinstance(pt, dict):
                    continue
                tp = str(pt.get("descricaoTipo") or pt.get("nome") or "").strip()
                if tp and tp not in tipos_parte:
                    tipos_parte.append(tp)
                ev_pt = pt.get("evento") or {}
                if isinstance(ev_pt, dict):
                    fin = _limpar_html(ev_pt.get("finalidade") or "")
                    if fin:
                        finalidades.append(fin)
                    for cv in _garantir_lista(ev_pt.get("convidados")):
                        if isinstance(cv, dict):
                            nm = str(cv.get("nome") or "").strip()
                            cg = str(cv.get("cargo") or "").strip()
                            rot = f"{nm} ({cg})" if (nm and cg) else (nm or cg)
                            if rot and rot not in convidados:
                                convidados.append(rot)
                for it in _garantir_lista(pt.get("itens")):
                    if not isinstance(it, dict):
                        continue
                    doma = it.get("doma") if isinstance(it.get("doma"), dict) else {}
                    mat = it.get("materia") if isinstance(it.get("materia"), dict) else (doma or it)
                    ident_m = str(
                        mat.get("descricaoIdentificacao")
                        or it.get("identificacao")
                        or it.get("nome")
                        or doma.get("identificacaoPorExtenso")
                        or ""
                    ).strip()
                    em_m = str(
                        mat.get("ementa")
                        or doma.get("ementa")
                        or it.get("ementa")
                        or it.get("descricao")
                        or ""
                    ).strip()
                    explic_m = str(doma.get("explicacaoEmenta") or "").strip()
                    texto_item = f"{em_m} {explic_m}".strip() if explic_m else em_m
                    sig_m = ident_m.split()[0] if ident_m else ""
                    total_itens_pauta += 1
                    cls_m = cl.classificar_temas(texto_item, config=cfg, sigla=sig_m)
                    if cls_m["casou"]:
                        for tm in cls_m["temas"]:
                            if tm not in temas:
                                temas.append(tm)
                        for tr in cls_m["termos"]:
                            if tr not in termos:
                                termos.append(tr)
                        processos_match.append({
                            "identificacao": ident_m or "Item de pauta",
                            "ementa": cl.truncar_ementa(em_m, 160),
                            "temas": cls_m["temas"],
                            "termos": cls_m["termos"],
                        })
                    elif ident_m and len(outros_itens_pauta) < 10:
                        outros_itens_pauta.append(ident_m)

            tipo_str = " / ".join(tipos_parte) if tipos_parte else str((reu.get("tipo") or {}).get("descricao") if isinstance(reu.get("tipo"), dict) else (reu.get("tipo") or "Reunião"))
            assunto_full = " | ".join(finalidades) if finalidades else str(reu.get("titulo") or reu.get("descricao") or tipo_str)
            assunto_trunc = cl.truncar_ementa(assunto_full, 240)

            brutos.append({
                "id": cod,
                "orgao": orgao_sigla,
                "data": data_iso,
                "hora": hora,
                "tipo": tipo_str,
                "situacao": situacao,
                "assunto": assunto_trunc,
                "link": link,
            })

            if _eh_situacao_cancelada(situacao):
                descartados.append({
                    "casa": "Senado",
                    "orgao": orgao_sigla,
                    "data": data_iso,
                    "tipo": tipo_str,
                    "assunto": assunto_trunc,
                    "motivo": f"situacao:{situacao}",
                    "link": link,
                })
                continue

            texto_analise = " ".join(p for p in (assunto_full, " ".join(convidados)) if p)
            cls_ev = cl.classificar_temas(texto_analise, config=cfg)
            if cls_ev["casou"]:
                for tm in cls_ev["temas"]:
                    if tm not in temas:
                        temas.append(tm)
                for tr in cls_ev["termos"]:
                    if tr not in termos:
                        termos.append(tr)
            else:
                motivo_base = cls_ev["motivo_descarte"] or "sem_termo"

            exc_ok, exc_motivo = _tem_autoridade_transporte_convidada(assunto_full, convidados)
            if exc_ok and exc_motivo not in termos:
                termos.append(exc_motivo)

            if not temas and not exc_ok:
                descartados.append({
                    "casa": "Senado",
                    "orgao": orgao_sigla,
                    "data": data_iso,
                    "tipo": tipo_str,
                    "assunto": assunto_trunc,
                    "motivo": motivo_base,
                    "link": link,
                })
                continue

            comissao_ok = exc_ok or cl._comissao_audiencia_permitida(orgao_sigla, "", cfg, temas=temas)
            if not comissao_ok:
                fora_por_comissao.append({
                    "casa": "Senado",
                    "orgao_sigla": orgao_sigla,
                    "orgao_nome": orgao_nome,
                    "data": data_iso,
                    "hora": hora,
                    "tipo": tipo_str,
                    "assunto": assunto_trunc,
                    "temas": temas,
                    "termos_casados": list(dict.fromkeys(termos)),
                    "link": link,
                })
                descartados.append({
                    "casa": "Senado",
                    "orgao": orgao_sigla,
                    "data": data_iso,
                    "tipo": tipo_str,
                    "assunto": assunto_trunc,
                    "motivo": f"fora_por_comissao:{orgao_sigla}",
                    "termos_casados": list(dict.fromkeys(termos)),
                    "link": link,
                })
                continue

            aprovados.append({
                "id_evento": f"SENADO-{cod}",
                "casa": "Senado",
                "bloco": "Congresso",
                "orgao_sigla": orgao_sigla,
                "orgao_nome": orgao_nome,
                "data": data_iso,
                "hora": hora,
                "data_hora": f"{data_iso}T{hora}" if hora else data_iso,
                "tipo": tipo_str,
                "assunto": assunto_trunc,
                "processos": processos_match,
                "total_itens_pauta": total_itens_pauta,
                "outros_itens_pauta": outros_itens_pauta,
                "convidados": convidados[:5],
                "link": link,
                "temas": temas,
                "termos_casados": list(dict.fromkeys(termos)),
                "novo": False,
            })

        return {
            "fonte": "Senado",
            "disponivel": True,
            "aviso_falha": "",
            "erro_tecnico": "",
            "eventos": aprovados,
            "descartados": descartados,
            "fora_por_comissao": fora_por_comissao,
            "brutos": brutos,
            "total_lidos": len(reunioes),
        }
    except Exception as e:
        erro_tec = str(e)
        print(f"   [AGENDA] Falha técnica Senado: {erro_tec}", flush=True)
        return {
            "fonte": "Senado",
            "disponivel": False,
            "aviso_falha": f"Agenda do Senado indisponível às {_hora_brt()}",
            "erro_tecnico": erro_tec,
            "eventos": [],
            "descartados": [],
            "fora_por_comissao": [],
            "brutos": [],
            "total_lidos": 0,
        }


def coletar_agenda_senado_plenario(
    data_inicio: str,
    data_fim: str,
    cfg: dict[str, Any] | None = None,
    sess: requests.Session | None = None,
) -> dict[str, Any]:
    """Coleta sessões deliberativas do Plenário do Senado via /dadosabertos/plenario/agenda/mes/{YYYYMM01}."""
    cfg = cfg or cl.carregar_termos()
    sess = sess or cl._criar_sessao()
    aprovados: list[dict[str, Any]] = []
    descartados: list[dict[str, Any]] = []
    brutos: list[dict[str, Any]] = []

    try:
        d_ini_obj = datetime.date.fromisoformat(data_inicio)
        d_fim_obj = datetime.date.fromisoformat(data_fim)
        meses: list[str] = []
        cur = datetime.date(d_ini_obj.year, d_ini_obj.month, 1)
        fim_mes = datetime.date(d_fim_obj.year, d_fim_obj.month, 1)
        while cur <= fim_mes:
            meses.append(cur.strftime("%Y%m01"))
            prox_ano = cur.year + (1 if cur.month == 12 else 0)
            prox_mes = 1 if cur.month == 12 else (cur.month + 1)
            cur = datetime.date(prox_ano, prox_mes, 1)

        sessoes_lidas: list[dict[str, Any]] = []
        for idx_m, mes_str in enumerate(meses):
            if idx_m > 0:
                time.sleep(1.0)
            url = f"{SENADO_API}/plenario/agenda/mes/{mes_str}"
            resp = _get_com_retry(sess, url, headers=HEADERS_API)
            if resp.status_code != 200:
                erro_tec = f"Senado (/plenario/agenda/mes/{mes_str}) respondeu HTTP {resp.status_code}"
                print(f"   [AGENDA] Falha técnica Senado (Plenário): {erro_tec}", flush=True)
                return {
                    "fonte": "Senado (Plenário)",
                    "disponivel": False,
                    "aviso_falha": f"Agenda do Plenário do Senado indisponível às {_hora_brt()}",
                    "erro_tecnico": erro_tec,
                    "eventos": [],
                    "descartados": [],
                    "fora_por_comissao": [],
                    "brutos": [],
                    "total_lidos": 0,
                }
            payload = resp.json()
            sessoes_lidas.extend(
                _garantir_lista(payload.get("AgendaPlenario", {}).get("Sessoes", {}).get("Sessao"))
            )

        total_na_janela = 0
        for s in sessoes_lidas:
            if not isinstance(s, dict):
                continue
            data_iso = str(s.get("Data") or s.get("DataSessao") or "")[:10]
            if not (data_inicio <= data_iso <= data_fim):
                continue
            total_na_janela += 1
            cod = str(s.get("CodigoSessao") or "").strip()
            hora = str(s.get("Hora") or s.get("HoraInicio") or "").strip()[:5]
            tipo_sessao = " ".join(str(s.get("TipoSessao") or "Sessão Plenária").split())
            situacao = str(s.get("SituacaoSessao") or "").strip()
            casa_cod = str(s.get("Casa") or "SF").strip().upper()
            local_sessao = str(s.get("LocalSessao") or "Plenário do Senado Federal").strip()
            orgao_sigla = "Plenário CN" if casa_cod == "CN" or "conjunta" in cl.normalizar_texto(tipo_sessao) else "Plenário"
            link = (
                f"https://www25.senado.leg.br/web/atividade/sessao-plenaria/-/pauta/{cod}"
                if cod
                else "https://www25.senado.leg.br/web/atividade/sessao-plenaria"
            )

            brutos.append({
                "id": cod,
                "orgao": orgao_sigla,
                "data": data_iso,
                "hora": hora,
                "tipo": tipo_sessao,
                "situacao": situacao,
                "assunto": tipo_sessao,
                "link": link,
            })

            if _eh_situacao_cancelada(situacao):
                descartados.append({
                    "casa": "Senado",
                    "orgao": orgao_sigla,
                    "data": data_iso,
                    "tipo": tipo_sessao,
                    "assunto": tipo_sessao,
                    "motivo": f"situacao:{situacao}",
                    "link": link,
                })
                continue

            mats = _garantir_lista((s.get("Materias") or {}).get("Materia"))
            if not mats:
                descartados.append({
                    "casa": "Senado",
                    "orgao": orgao_sigla,
                    "data": data_iso,
                    "tipo": tipo_sessao,
                    "assunto": tipo_sessao,
                    "motivo": "sem_materias_pauta",
                    "link": link,
                })
                continue

            processos_match: list[dict[str, Any]] = []
            outros_itens_pauta: list[str] = []
            temas: list[str] = []
            termos: list[str] = []

            for mat in mats:
                if not isinstance(mat, dict):
                    continue
                sig_m = str(mat.get("SiglaMateria") or "").strip()
                num_m = str(mat.get("NumeroMateria") or "").lstrip("0") or str(mat.get("NumeroMateria") or "")
                ano_m = str(mat.get("AnoMateria") or "").strip()
                ident_m = str(mat.get("DescricaoIdentificacaoMateria") or "").strip()
                if not ident_m and sig_m and num_m and ano_m:
                    ident_m = f"{sig_m} {num_m}/{ano_m}"
                em_m = str(mat.get("Ementa") or mat.get("EmentaMateria") or mat.get("EmentaPapeleta") or "").strip()
                cls_m = cl.classificar_temas(em_m, config=cfg, sigla=sig_m)
                if cls_m["casou"]:
                    for tm in cls_m["temas"]:
                        if tm not in temas:
                            temas.append(tm)
                    for tr in cls_m["termos"]:
                        if tr not in termos:
                            termos.append(tr)
                    processos_match.append({
                        "identificacao": ident_m or "Matéria em Plenário",
                        "ementa": cl.truncar_ementa(em_m, 160),
                        "temas": cls_m["temas"],
                        "termos": cls_m["termos"],
                    })
                elif ident_m and len(outros_itens_pauta) < 10:
                    outros_itens_pauta.append(ident_m)

            if not temas:
                descartados.append({
                    "casa": "Senado",
                    "orgao": orgao_sigla,
                    "data": data_iso,
                    "tipo": tipo_sessao,
                    "assunto": tipo_sessao,
                    "motivo": "sem_termo",
                    "link": link,
                })
                continue

            aprovados.append({
                "id_evento": f"SENADO-PLEN-{cod}",
                "casa": "Senado",
                "bloco": "Congresso",
                "orgao_sigla": orgao_sigla,
                "orgao_nome": local_sessao,
                "data": data_iso,
                "hora": hora,
                "data_hora": f"{data_iso}T{hora}" if hora else data_iso,
                "tipo": tipo_sessao.title() if tipo_sessao.isupper() else tipo_sessao,
                "assunto": f"Pauta do {orgao_sigla} ({len(mats)} matérias)",
                "processos": processos_match,
                "total_itens_pauta": len(mats),
                "outros_itens_pauta": outros_itens_pauta,
                "convidados": [],
                "link": link,
                "temas": temas,
                "termos_casados": list(dict.fromkeys(termos)),
                "novo": False,
            })

        return {
            "fonte": "Senado (Plenário)",
            "disponivel": True,
            "aviso_falha": "",
            "erro_tecnico": "",
            "eventos": aprovados,
            "descartados": descartados,
            "fora_por_comissao": [],
            "brutos": brutos,
            "total_lidos": total_na_janela,
        }
    except Exception as e:
        erro_tec = str(e)
        print(f"   [AGENDA] Falha técnica Senado (Plenário): {erro_tec}", flush=True)
        return {
            "fonte": "Senado (Plenário)",
            "disponivel": False,
            "aviso_falha": f"Agenda do Plenário do Senado indisponível às {_hora_brt()}",
            "erro_tecnico": erro_tec,
            "eventos": [],
            "descartados": [],
            "fora_por_comissao": [],
            "brutos": [],
            "total_lidos": 0,
        }


def _extrair_unidade_jurisdicionada_tcu(texto_bloco: str) -> str:
    """Extrai o campo 'Unidade jurisdicionada:' do bloco textual de um processo da pauta do TCU."""
    m = re.search(
        r"Unidades?\s+jurisdicionadas?\s*:\s*(.+?)(?=(?:Interessad[oa]s?|Representa[çc][ãa]o\s+legal|Respons[áa]ve(?:l|is)|Recorrente|Solicitante|Embargante|Advogad[oa]|$))",
        texto_bloco,
        re.I,
    )
    if not m:
        return ""
    return " ".join(m.group(1).split()).strip(" .;")


_TCU_PETROBRAS_TERMOS_ESTRATEGIAS = (
    "investimento",
    "investimentos",
    "desinvestimento",
    "desinvestimentos",
    "carteira de projetos",
    "parceria",
    "parcerias",
    "aquisicao",
    "aquisicoes",
    "infraestrutura",
    "regulacao",
    "regulatori",
    "concessao",
    "concessoes",
    "arrendamento",
    "leilao",
    "desestatizacao",
    "outorga",
    "tarifa",
    "gasoduto",
    "oleoduto",
    "terminal",
    "excedente em oleo",
    "partilha de producao",
)

_TCU_PETROBRAS_EXCLUSOES_INTERNAS = (
    "tomada de contas especial",
    "embargos de declaracao",
    "recurso de reconsideracao",
    "superfaturamento",
    "dano ao erario",
    "navio-sonda",
    "navio sonda",
)


def _avaliar_unidade_tcu(texto_bloco: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """Avalia o filtro de unidade jurisdicionada do setor (Decisão 77) + regra específica da Petrobras."""
    unidade_bruta = _extrair_unidade_jurisdicionada_tcu(texto_bloco)
    if not unidade_bruta:
        return {
            "permitida": True,
            "unidade_nao_lida": True,
            "unidade": "",
            "motivo": "",
        }
    un_norm = cl.normalizar_texto(unidade_bruta)
    unidades_cfg = [cl.normalizar_texto(u) for u in (cfg.get("tcu_unidades_setor") or []) if u]
    casadas = [u for u in unidades_cfg if cl._casa_exato(un_norm, u)]
    if not casadas:
        return {
            "permitida": False,
            "unidade_nao_lida": False,
            "unidade": unidade_bruta,
            "motivo": f"tcu_unidade_fora_setor:{unidade_bruta[:80]}",
        }
    # Regra Petrobras (Decisão 77): se a única unidade setorial for Petrobras, exigir tema de investimento/desinvestimento/infraestrutura/regulação e excluir TCE/embargos internos
    so_petrobras = all(u in ("petrobras", "petroleo brasileiro") for u in casadas)
    if so_petrobras:
        bloco_norm = cl.normalizar_texto(texto_bloco)
        eh_interno = any(ex in bloco_norm for ex in _TCU_PETROBRAS_EXCLUSOES_INTERNAS)
        tem_estrategia = any(t in bloco_norm for t in _TCU_PETROBRAS_TERMOS_ESTRATEGIAS)
        if eh_interno or not tem_estrategia:
            return {
                "permitida": False,
                "unidade_nao_lida": False,
                "unidade": unidade_bruta,
                "motivo": "tcu_petrobras_processo_interno",
            }
    return {
        "permitida": True,
        "unidade_nao_lida": False,
        "unidade": unidade_bruta,
        "motivo": "",
    }


def _parsear_processos_pauta_tcu_pdf(raw_pdf: bytes) -> tuple[str, list[dict[str, str]]]:
    """Extrai o trecho literal inicial e os blocos de processos (TC NNN.NNN/AAAA-D) do PDF oficial da pauta do TCU."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(raw_pdf))
    paginas = [p.extract_text() or "" for p in reader.pages]
    texto_total = "\n".join(paginas)
    trecho_literal = " ".join(texto_total.split())[:500]

    # Divide pelos números de processo TC no formato 005.148/2026-0
    padrao_tc = re.compile(r"(?m)^\s*(\d{3}\.\d{3}/\d{4}-\d)\s*-?")
    matches = list(padrao_tc.finditer(texto_total))
    processos: list[dict[str, str]] = []
    for i, m in enumerate(matches):
        tc = m.group(1)
        ini = m.start()
        fim = matches[i + 1].start() if i + 1 < len(matches) else min(len(texto_total), ini + 1600)
        bloco = " ".join(texto_total[ini:fim].split())
        # Remove ruído de cabeçalho de página/ministro do próximo bloco se houver
        bloco = re.sub(r"\s+Emitida em \d{2}/\d{2}/\d{4}.*?PROCESSOS (?:RELACIONADOS|UNITÁRIOS)", " ", bloco)
        processos.append({"tc": f"TC {tc}", "texto": bloco[:1100]})
    return trecho_literal, processos


def coletar_agenda_tcu(
    data_inicio: str,
    data_fim: str,
    cfg: dict[str, Any] | None = None,
    sess: requests.Session | None = None,
) -> dict[str, Any]:
    """Coleta pautas das sessões do Plenário do TCU via https://portal.tcu.gov.br/sessoes e PDFs oficiais."""
    cfg = cfg or cl.carregar_termos()
    sess = sess or cl._criar_sessao()
    aprovados: list[dict[str, Any]] = []
    descartados: list[dict[str, Any]] = []
    brutos: list[dict[str, Any]] = []
    trechos_pauta: list[dict[str, str]] = []

    try:
        resp = _get_com_retry(sess, TCU_SESSOES_URL, headers=HEADERS_WEB, timeout=30)
        if resp.status_code != 200:
            erro_tec = f"Portal de Sessões do TCU respondeu HTTP {resp.status_code}"
            print(f"   [AGENDA] Falha técnica TCU: {erro_tec}", flush=True)
            return {
                "fonte": "TCU",
                "disponivel": False,
                "aviso_falha": f"Agenda do TCU indisponível às {_hora_brt()}",
                "erro_tecnico": erro_tec,
                "eventos": [],
                "descartados": [],
                "fora_por_comissao": [],
                "brutos": [],
                "trechos_pauta": [],
                "total_lidos": 0,
            }

        soup = BeautifulSoup(resp.text, "html.parser")
        linhas = soup.select("tr")
        sessoes_lidas = 0
        for tr in linhas:
            tds = tr.find_all("td")
            if len(tds) < 4:
                continue
            data_txt = tds[0].get_text(" ", strip=True)
            colegiado = tds[1].get_text(" ", strip=True)
            tipo_sessao = tds[2].get_text(" ", strip=True)
            m_dt = re.search(r"(\d{2})/(\d{2})/(\d{4})(?:\s*[–\-]\s*(\d{2}:\d{2}))?", data_txt)
            if not m_dt:
                continue
            data_iso = f"{m_dt.group(3)}-{m_dt.group(2)}-{m_dt.group(1)}"
            hora = m_dt.group(4) or ""
            if not (data_inicio <= data_iso <= data_fim):
                continue

            links = [a.get("href") or "" for a in tr.find_all("a", href=True)]
            link_sessao = next((f"https://portal.tcu.gov.br{u}" for u in links if u.startswith("/sessoes/")), TCU_SESSOES_URL)
            link_pauta = next((u for u in links if "downloadPauta/" in u), "")
            sid_m = re.search(r"sessao/(\d+)|downloadPauta/(\d+)", link_sessao + " " + link_pauta)
            sid = (sid_m.group(1) or sid_m.group(2)) if sid_m else f"{data_iso}"

            brutos.append({
                "id": sid,
                "orgao": colegiado,
                "data": data_iso,
                "hora": hora,
                "tipo": tipo_sessao,
                "assunto": f"Sessão {tipo_sessao} do {colegiado}",
                "link": link_pauta or link_sessao,
            })
            sessoes_lidas += 1

            # Regra 5 do CLAUDE.md e Seção 1: somente Plenário
            if cl.normalizar_texto(colegiado) != "plenario":
                descartados.append({
                    "casa": "TCU",
                    "orgao": colegiado,
                    "data": data_iso,
                    "tipo": tipo_sessao,
                    "assunto": f"Sessão {tipo_sessao} ({colegiado})",
                    "motivo": "colegiado_nao_plenario",
                    "link": link_sessao,
                })
                continue

            if not link_pauta:
                descartados.append({
                    "casa": "TCU",
                    "orgao": "Plenário",
                    "data": data_iso,
                    "tipo": tipo_sessao,
                    "assunto": f"Sessão {tipo_sessao} do Plenário (pauta não disponível)",
                    "motivo": "pauta_nao_disponivel",
                    "link": link_sessao,
                })
                continue

            rp = _get_com_retry(sess, link_pauta, headers=HEADERS_WEB, timeout=45)
            if rp.status_code != 200 or rp.content[:5] != b"%PDF-":
                descartados.append({
                    "casa": "TCU",
                    "orgao": "Plenário",
                    "data": data_iso,
                    "tipo": tipo_sessao,
                    "assunto": f"Falha ao baixar PDF da pauta ({rp.status_code})",
                    "motivo": f"pdf_indisponivel:{rp.status_code}",
                    "link": link_pauta,
                })
                continue

            trecho_lit, processos_pdf = _parsear_processos_pauta_tcu_pdf(rp.content)
            trechos_pauta.append({"sessao_id": sid, "data": data_iso, "link": link_pauta, "trecho": trecho_lit})

            processos_match: list[dict[str, Any]] = []
            processos_descartados: list[dict[str, Any]] = []
            temas: list[str] = []
            termos: list[str] = []
            for pr in processos_pdf:
                pr_norm = cl.normalizar_texto(pr["texto"])
                if "excluido de pauta" in pr_norm:
                    processos_descartados.append({
                        "identificacao": pr["tc"],
                        "motivo": "excluido_de_pauta",
                        "ementa": cl.truncar_ementa(pr["texto"], 140),
                    })
                    continue

                cls_p = cl.classificar_temas(pr["texto"], config=cfg)
                eh_req34 = "req 34/2026" in pr_norm or (
                    "solicitacao do congresso nacional" in pr_norm and "seguro" in pr_norm
                )
                if not (cls_p["casou"] or eh_req34):
                    processos_descartados.append({
                        "identificacao": pr["tc"],
                        "motivo": cls_p["motivo_descarte"] or "sem_termo",
                        "ementa": cl.truncar_ementa(pr["texto"], 140),
                    })
                    continue

                av_un = _avaliar_unidade_tcu(pr["texto"], cfg)
                if not av_un["permitida"] and not eh_req34:
                    processos_descartados.append({
                        "identificacao": pr["tc"],
                        "motivo": av_un["motivo"],
                        "unidade": av_un["unidade"],
                        "ementa": cl.truncar_ementa(pr["texto"], 140),
                    })
                    continue

                p_temas = list(cls_p["temas"])
                p_termos = list(cls_p["termos"])
                if eh_req34:
                    if "seguros" not in p_temas:
                        p_temas.append("seguros")
                    p_termos.append("acompanhamento_req34_2026_cae")
                for tm in p_temas:
                    if tm not in temas:
                        temas.append(tm)
                for tr_m in p_termos:
                    if tr_m not in termos:
                        termos.append(tr_m)
                processos_match.append({
                    "identificacao": pr["tc"],
                    "ementa": cl.truncar_ementa(pr["texto"], 180),
                    "unidade_jurisdicionada": av_un["unidade"],
                    "unidade_nao_lida": av_un["unidade_nao_lida"],
                    "temas": p_temas,
                    "termos": p_termos,
                })

            for pd in processos_descartados:
                descartados.append({
                    "casa": "TCU",
                    "orgao": "Plenário",
                    "data": data_iso,
                    "tipo": tipo_sessao,
                    "identificacao": pd["identificacao"],
                    "assunto": pd["ementa"],
                    "motivo": pd["motivo"],
                    "link": link_pauta,
                })

            if not processos_match:
                descartados.append({
                    "casa": "TCU",
                    "orgao": "Plenário",
                    "data": data_iso,
                    "tipo": tipo_sessao,
                    "assunto": f"Pauta do Plenário ({len(processos_pdf)} processos analisados, nenhum nos temas)",
                    "motivo": "sem_termo",
                    "link": link_pauta,
                })
                continue

            resumo_tcs = "; ".join(f"{p['identificacao']}" for p in processos_match[:6])
            extra = f" (+{len(processos_match) - 6})" if len(processos_match) > 6 else ""
            aprovados.append({
                "id_evento": f"TCU-{sid}",
                "casa": "TCU",
                "bloco": "TCU",
                "orgao_sigla": "Plenário",
                "orgao_nome": "Plenário do Tribunal de Contas da União",
                "data": data_iso,
                "hora": hora,
                "data_hora": f"{data_iso}T{hora}" if hora else data_iso,
                "tipo": f"Sessão {tipo_sessao}",
                "assunto": cl.truncar_ementa(
                    f"Pauta do Plenário com {len(processos_match)} processo(s) nos temas acompanhados: {resumo_tcs}{extra}",
                    240,
                ),
                "processos": processos_match,
                "convidados": [],
                "link": link_pauta,
                "temas": temas,
                "termos_casados": list(dict.fromkeys(termos)),
                "novo": False,
            })

        return {
            "fonte": "TCU",
            "disponivel": True,
            "aviso_falha": "",
            "erro_tecnico": "",
            "eventos": aprovados,
            "descartados": descartados,
            "fora_por_comissao": [],
            "brutos": brutos,
            "trechos_pauta": trechos_pauta,
            "total_lidos": sessoes_lidas,
        }
    except Exception as e:
        erro_tec = str(e)
        print(f"   [AGENDA] Falha técnica TCU: {erro_tec}", flush=True)
        return {
            "fonte": "TCU",
            "disponivel": False,
            "aviso_falha": f"Agenda do TCU indisponível às {_hora_brt()}",
            "erro_tecnico": erro_tec,
            "eventos": [],
            "descartados": [],
            "fora_por_comissao": [],
            "brutos": [],
            "trechos_pauta": [],
            "total_lidos": 0,
        }


def coletar_agenda_stf(
    data_inicio: str,
    data_fim: str,
    cfg: dict[str, Any] | None = None,
    sess: requests.Session | None = None,
) -> dict[str, Any]:
    """Consulta a pauta oficial do STF (Plenário e Plenário Virtual). Não contorna bloqueio automatizado."""
    sess = sess or cl._criar_sessao()
    try:
        resp = _get_com_retry(sess, STF_PAUTA_URL, headers=HEADERS_WEB, timeout=20)
        if resp.status_code in (401, 403):
            erro_tec = f"STF bloqueia acesso automatizado (HTTP {resp.status_code}) em {STF_PAUTA_URL}"
            print(f"   [AGENDA] Falha técnica STF: {erro_tec}", flush=True)
            return {
                "fonte": "STF",
                "disponivel": False,
                "aviso_falha": "STF bloqueia a consulta automática; pautas do Plenário e do Plenário Virtual não verificadas",
                "erro_tecnico": erro_tec,
                "eventos": [],
                "descartados": [],
                "fora_por_comissao": [],
                "brutos": [],
                "trechos_pauta": [],
                "total_lidos": 0,
            }
        if resp.status_code != 200:
            erro_tec = f"Portal do STF ({STF_PAUTA_URL}) respondeu HTTP {resp.status_code}"
            print(f"   [AGENDA] Falha técnica STF: {erro_tec}", flush=True)
            return {
                "fonte": "STF",
                "disponivel": False,
                "aviso_falha": f"Agenda do STF indisponível às {_hora_brt()}",
                "erro_tecnico": erro_tec,
                "eventos": [],
                "descartados": [],
                "fora_por_comissao": [],
                "brutos": [],
                "trechos_pauta": [],
                "total_lidos": 0,
            }
        # Se um dia o portal liberar HTTP 200, extrai trecho literal e verifica conteúdo real
        texto_limpo = _limpar_html(resp.text)
        if len(texto_limpo) < 100 or "403 forbidden" in texto_limpo.lower():
            erro_tec = f"STF não retornou conteúdo de pauta legível em {STF_PAUTA_URL}"
            print(f"   [AGENDA] Falha técnica STF: {erro_tec}", flush=True)
            return {
                "fonte": "STF",
                "disponivel": False,
                "aviso_falha": f"Agenda do STF indisponível às {_hora_brt()}",
                "erro_tecnico": erro_tec,
                "eventos": [],
                "descartados": [],
                "fora_por_comissao": [],
                "brutos": [],
                "trechos_pauta": [],
                "total_lidos": 0,
            }
        return {
            "fonte": "STF",
            "disponivel": True,
            "aviso_falha": "",
            "erro_tecnico": "",
            "eventos": [],
            "descartados": [],
            "fora_por_comissao": [],
            "brutos": [],
            "trechos_pauta": [{"link": STF_PAUTA_URL, "trecho": texto_limpo[:500]}],
            "total_lidos": 0,
        }
    except Exception as e:
        erro_tec = str(e)
        print(f"   [AGENDA] Falha técnica STF: {erro_tec}", flush=True)
        return {
            "fonte": "STF",
            "disponivel": False,
            "aviso_falha": f"Agenda do STF indisponível às {_hora_brt()}",
            "erro_tecnico": erro_tec,
            "eventos": [],
            "descartados": [],
            "fora_por_comissao": [],
            "brutos": [],
            "trechos_pauta": [],
            "total_lidos": 0,
        }


# ---------------------------------------------------------------------------
# Executivo e Agências do Setor (A-087, Decisões 80 e 88)
# ---------------------------------------------------------------------------

_DIAS_SEMANA_PT_MAP = {
    "segunda": 0, "segunda-feira": 0,
    "terca": 1, "terca-feira": 1,
    "quarta": 2, "quarta-feira": 2,
    "quinta": 3, "quinta-feira": 3,
    "sexta": 4, "sexta-feira": 4,
    "sabado": 5,
    "domingo": 6,
}

_MESES_PT_MAP = {
    "janeiro": 1, "jan": 1,
    "fevereiro": 2, "fev": 2,
    "marco": 3, "mar": 3,
    "abril": 4, "abr": 4,
    "maio": 5, "mai": 5,
    "junho": 6, "jun": 6,
    "julho": 7, "jul": 7,
    "agosto": 8, "ago": 8,
    "setembro": 9, "set": 9,
    "outubro": 10, "out": 10,
    "novembro": 11, "nov": 11,
    "dezembro": 12, "dez": 12,
}

_MARCADORES_PASSADO_EVENTO = (
    "foram leiloadas", "foram leiloados", "foi leiloada", "foi leiloado",
    "foram arrematados", "foram arrematadas", "foi arrematado", "foi arrematada",
    "ocorreu nesta", "ocorreu neste", "aconteceu nesta", "aconteceu neste",
    "se reuniu nesta", "se reuniu neste", "reuniu-se nesta", "reuniu-se neste",
    "participou da sessao", "participou do evento", "foi apresentada", "foi apresentado",
    "foi entregue", "foi assinado nesta", "foi assinada nesta", "destacou avancos",
    "reuniu instituicoes",
)

_TIPOS_EVENTO_SETOR = (
    ("Leilão", ("leilao", "leiloes", "certame", "arrendamento", "licitacao de concessao")),
    ("Reunião de Diretoria", ("reuniao de diretoria", "reuniao deliberativa", "reuniao ordinaria da diretoria", "diretoria colegiada", "pauta da reuniao")),
    ("Audiência / Sessão Pública", ("audiencia publica", "sessao publica", "consulta publica", "tomada de subsidio", "tomada de subsidios")),
    ("Assinatura / Acordo", ("assinatura", "acordo de cooperacao", "celebra acordo", "celebram acordo", "cerimonia da agenda", "cerimonia de assinatura")),
    ("Seminário / Evento", ("seminario", "forum", "workshop", "apresenta estudos", "agenda conectar", "congresso", "lancamento", "sera apresentado", "sera apresentada", "apresentacao do diagnostico")),
)

_EXCLUSOES_EVENTO_SETOR = (
    "reuniao interna", "despacho interno", "audiencia privada", "viagem sem evento",
    "homenagem", "selo ouro", "selo prata", "premio", "premiacao",
    "concurso publico", "processo seletivo", "estagio", "natal", "recesso",
    "feriado", "expediente", "campanha de vacinacao", "extrato de contrato",
    "extrato de termo aditivo", "extrato de apostilamento", "aviso de dispensa",
    "aviso de inexigibilidade",
)

_GOVBR_ULTIMO_ACESSO = 0.0


def _esperar_govbr(min_seg: float = 3.5) -> None:
    global _GOVBR_ULTIMO_ACESSO
    agora = time.monotonic()
    if _GOVBR_ULTIMO_ACESSO > 0:
        falta = min_seg - (agora - _GOVBR_ULTIMO_ACESSO)
        if falta > 0:
            time.sleep(falta)
    _GOVBR_ULTIMO_ACESSO = time.monotonic()


def _extrair_hora_texto(texto_norm: str) -> str:
    m = re.search(r"\b(?:as|a partir das|das)\s+(\d{1,2})\s*(?:h|:)\s*(\d{2})?\b", texto_norm)
    if not m:
        m = re.search(r"\b(\d{1,2})h(\d{2})?\b", texto_norm)
    if m:
        hh = int(m.group(1))
        mm = int(m.group(2) or 0)
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}"
    return ""


def _resolver_dia_mes_proximo(dia: int, ref: datetime.date) -> datetime.date | None:
    """Resolve um numero de dia (ex.: '(11)') para o mes de referencia ou mes seguinte."""
    candidatos = []
    for delta_m in (0, 1):
        ano = ref.year + ((ref.month - 1 + delta_m) // 12)
        mes = ((ref.month - 1 + delta_m) % 12) + 1
        try:
            d_cand = datetime.date(ano, mes, dia)
            candidatos.append(d_cand)
        except ValueError:
            continue
    for d_cand in candidatos:
        if d_cand >= ref - datetime.timedelta(days=2) and d_cand <= ref + datetime.timedelta(days=35):
            return d_cand
    return candidatos[0] if candidatos else None


def extrair_data_evento_texto(texto: str, data_ref_iso: str, permitir_passado: bool = False) -> tuple[str | None, str, str]:
    """
    Extrai a data (YYYY-MM-DD) e hora (HH:MM) de um evento a partir do título e descrição,
    usando `data_ref_iso` (data de publicação) como referência (A-087, rodada 2).

    Trata:
      1) 'nesta/neste/na próxima <dia da semana> (<dia>)' (valida compatibilidade dia da semana vs dia);
      2) 'amanhã' e 'hoje';
      3) 'dia <d> de <mês> [de <ano>]' ou '<d> de <mês> [de <ano>]';
      4) '<d>/<m>[/<ano>]';
      5) hora ('às 17h', 'às 9h30').

    Retorna (data_iso | None, hora_str, detalhe_ou_motivo).
    Sem data identificável ou com dia da semana incompatível -> (None, '', motivo).
    """
    if not texto or not data_ref_iso:
        return None, "", "sem_data_evento"
    try:
        ref = datetime.date.fromisoformat(str(data_ref_iso)[:10])
    except Exception:
        return None, "", "data_ref_invalida"

    tn = cl.normalizar_texto(texto)
    hora = _extrair_hora_texto(tn)

    # Descarta relatos retrospectivos de fatos já ocorridos (salvo se explicitamente permitido)
    if not permitir_passado and any(m in tn for m in _MARCADORES_PASSADO_EVENTO):
        return None, "", "fato_ja_ocorrido"

    # 1. 'nesta/neste/na proxima/na/no <dia da semana> (<dia>)' ou '<dia da semana>, dia <dia>'
    pat_sem_dia = re.search(
        r"\b(?:nesta|neste|na proxima|no proximo|proxima|proximo|na|no)?\s*"
        r"(segunda(?:-feira)?|terca(?:-feira)?|quarta(?:-feira)?|quinta(?:-feira)?|sexta(?:-feira)?|sabado|domingo)"
        r"\s*(?:\(\s*(\d{1,2})(?:/\d{1,2})?\s*\)|,?\s*dia\s+(\d{1,2})\b)",
        tn,
    )
    if pat_sem_dia:
        wd_nome = pat_sem_dia.group(1)
        dia_num = int(pat_sem_dia.group(2) or pat_sem_dia.group(3))
        wd_esperado = _DIAS_SEMANA_PT_MAP.get(wd_nome)
        d_res = _resolver_dia_mes_proximo(dia_num, ref)
        if d_res is None or d_res.weekday() != wd_esperado:
            print(f"   [Aviso Agenda] Dia da semana incompatível ({wd_nome} vs dia {dia_num}, ref={data_ref_iso}); evento descartado.")
            return None, "", "dia_semana_incompativel"
        return d_res.isoformat(), hora, "relativa_semana_dia"

    # 1b. intervalo '<d1> a <d2> de <mes> [de <ano>]' ou 'entre os dias <d1> e <d2> de <mes>'
    pat_interv = re.search(
        r"\b(?:entre os dias\s+|dias?\s+)?(\d{1,2})\s*(?:a|e)\s*\d{1,2}\s+de\s+"
        r"(janeiro|fevereiro|marco|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro)"
        r"(?:\s+de\s+(202\d))?\b",
        tn,
    )
    if pat_interv:
        dia_num = int(pat_interv.group(1))
        mes_num = _MESES_PT_MAP[pat_interv.group(2)]
        ano_num = int(pat_interv.group(3)) if pat_interv.group(3) else (ref.year + 1 if mes_num < ref.month - 6 else ref.year)
        try:
            d_res = datetime.date(ano_num, mes_num, dia_num)
            return d_res.isoformat(), hora, "data_intervalo"
        except ValueError:
            pass

    # 2. 'dia <d> de <mes> [de <ano>]' ou '<d> de <mes> [de <ano>]'
    pat_mes = re.search(
        r"\b(?:dia\s+)?(\d{1,2})\s+de\s+(janeiro|fevereiro|marco|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro)"
        r"(?:\s+de\s+(202\d))?\b",
        tn,
    )
    if pat_mes:
        dia_num = int(pat_mes.group(1))
        mes_num = _MESES_PT_MAP[pat_mes.group(2)]
        ano_num = int(pat_mes.group(3)) if pat_mes.group(3) else (ref.year + 1 if mes_num < ref.month - 6 else ref.year)
        try:
            d_res = datetime.date(ano_num, mes_num, dia_num)
            return d_res.isoformat(), hora, "data_extenso"
        except ValueError:
            return None, "", "data_extenso_invalida"

    # 3. '<d>/<m>[/<ano>]' (ex.: 14/12 ou 14/12/2026)
    pat_barra = re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(202\d))?\b", tn)
    if pat_barra:
        dia_num = int(pat_barra.group(1))
        mes_num = int(pat_barra.group(2))
        ano_num = int(pat_barra.group(3)) if pat_barra.group(3) else (ref.year + 1 if mes_num < ref.month - 6 else ref.year)
        if 1 <= mes_num <= 12 and 1 <= dia_num <= 31:
            try:
                d_res = datetime.date(ano_num, mes_num, dia_num)
                return d_res.isoformat(), hora, "data_barra"
            except ValueError:
                pass

    # 4. 'amanha' e 'hoje' (somente com verbo/contexto de evento futuro ou agendado)
    if re.search(r"\bamanha\b", tn):
        return (ref + datetime.timedelta(days=1)).isoformat(), hora, "relativa_amanha"
    if re.search(r"\bhoje\b", tn) and any(
        k in tn for k in ("acontece", "sera realizad", "ocorre", "vai a leilao", "comeca", "inicia", "as ")
    ):
        return ref.isoformat(), hora, "relativa_hoje"

    return None, "", "sem_data_evento"


def _http_get_govbr_json(url: str, sess: requests.Session | None = None, timeout: int = 18) -> tuple[int | None, str, str]:
    """GET JSON em gov.br respeitando >=3,5s de espaçamento, sem verify=False e parando em 429."""
    _esperar_govbr(3.5)
    headers = {
        "User-Agent": HEADERS_WEB["User-Agent"],
        "Accept": "application/json",
        "Accept-Language": "pt-BR,pt;q=0.9",
    }
    try:
        s = sess or cl._criar_sessao()
        r = s.get(url, headers=headers, timeout=timeout, verify=True)
        if r.status_code == 429 or "acesso temporariamente interrompido" in (r.text[:2000].lower()):
            return 429, "", "HTTP 429 (limite de acesso gov.br — parado sem contorno)"
        if r.status_code != 200:
            return r.status_code, "", f"HTTP {r.status_code}"
        return 200, r.text, ""
    except requests.exceptions.SSLError:
        try:
            ctx = ssl.create_default_context()
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                st = getattr(resp, "status", 200)
                try:
                    raw = resp.read()
                except http.client.IncompleteRead as ir:
                    raw = ir.partial
                txt = raw.decode("utf-8", errors="replace")
                if "acesso temporariamente interrompido" in txt[:2000].lower():
                    return 429, "", "HTTP 429 (limite de acesso gov.br — parado sem contorno)"
                return st, txt, ""
        except urllib.error.HTTPError as he:
            if he.code == 429:
                return 429, "", "HTTP 429 (limite de acesso gov.br — parado sem contorno)"
            return he.code, "", f"HTTP {he.code}"
        except Exception as e2:
            return None, "", f"{type(e2).__name__}: {str(e2)[:120]}"
    except Exception as e:
        return None, "", f"{type(e).__name__}: {str(e)[:120]}"


def _classificar_tipo_evento_setor(titulo: str, descricao: str = "") -> tuple[str | None, str]:
    tn = cl.normalizar_texto(f"{titulo} {descricao}")
    for exc in _EXCLUSOES_EVENTO_SETOR:
        if exc in tn:
            return None, f"excluido_ruido:{exc}"
    for tipo_nome, termos in _TIPOS_EVENTO_SETOR:
        if any(t in tn for t in termos):
            return tipo_nome, "ok"
    return None, "sem_tipo_evento"


_ALVOS_ANTAQ_LEITURA_CORPO = (
    "/antaq/++api++/pt-br/assuntos/leiloes",
    "/antaq/++api++/pt-br/acesso-a-informacao/participacao-social/audiencias-e-consultas-publicas/audiencias-publicas-em-andamento",
)
MAX_PAGINAS_ANTAQ_CORPO = 12
MAX_PAGINAS_MPOR_CORPO = 4
_GATILHOS_CORPO_MPOR = ("evento vai reunir", "lancamento", "forum")


def _url_api_antaq(url_item: str) -> str:
    if not url_item or "/++api++/" in url_item:
        return url_item
    return url_item.replace("/antaq/pt-br/", "/antaq/++api++/pt-br/", 1)


def _extrair_texto_celula_volto(celula: Any) -> str:
    partes: list[str] = []

    def _walk(obj: Any) -> None:
        if isinstance(obj, dict):
            if "text" in obj and isinstance(obj["text"], str):
                partes.append(obj["text"])
            for k, v in obj.items():
                if k != "text":
                    _walk(v)
        elif isinstance(obj, list):
            for el in obj:
                _walk(el)

    _walk(celula)
    return " ".join(" ".join(partes).split())


def _extrair_linhas_corpo_govbr_json(obj: dict[str, Any]) -> list[str]:
    """Extrai texto puro (sem HTML) de páginas Plone/Volto do gov.br (text.data, blocks, tabelas de cronograma)."""
    linhas: list[str] = []

    txt = obj.get("text")
    if isinstance(txt, dict) and isinstance(txt.get("data"), str):
        limpo = _limpar_html(txt["data"])
        if limpo:
            linhas.extend(limpo.splitlines())
    elif isinstance(txt, str) and txt.strip():
        limpo = _limpar_html(txt)
        if limpo:
            linhas.extend(limpo.splitlines())

    def _walk_blocks(bloco_map: Any) -> None:
        if not isinstance(bloco_map, dict):
            return
        for bval in bloco_map.values():
            if not isinstance(bval, dict):
                continue
            # Tabela de cronograma (mantém rótulo + data na mesma linha)
            tab = bval.get("table")
            if isinstance(tab, dict) and isinstance(tab.get("rows"), list):
                for row in tab["rows"]:
                    if not isinstance(row, dict) or not isinstance(row.get("cells"), list):
                        continue
                    cols = [_extrair_texto_celula_volto(c) for c in row["cells"]]
                    cols = [c for c in cols if c]
                    if cols:
                        linhas.append(" | ".join(cols))
            # Bloco HTML bruto
            if isinstance(bval.get("html"), str) and bval["html"].strip():
                limpo = _limpar_html(bval["html"])
                if limpo:
                    linhas.extend(limpo.splitlines())
            # Bloco Slate plaintext
            if isinstance(bval.get("plaintext"), str) and bval["plaintext"].strip():
                linhas.extend(_limpar_html(bval["plaintext"]).splitlines())
            # Sub-blocos (abas, colunas, acordeões)
            if isinstance(bval.get("blocks"), dict):
                _walk_blocks(bval["blocks"])
            if isinstance(bval.get("data"), dict) and isinstance(bval["data"].get("blocks"), dict):
                _walk_blocks(bval["data"]["blocks"])

    _walk_blocks(obj.get("blocks"))
    # Remove duplicatas preservando ordem
    return list(dict.fromkeys(ln.strip() for ln in linhas if ln and ln.strip()))


def _extrair_data_evento_corpo_antaq(
    linhas_corpo: list[str],
    dt_pub: str,
) -> tuple[str | None, str, str]:
    """
    Extrai a data do EVENTO (sessão pública de leilão ou audiência pública) do corpo da página
    da ANTAQ, distinguindo-a de prazos de contribuição, obtenção de edital ou entrega de propostas
    (Decisão 91, A-092).
    """
    if not linhas_corpo:
        return None, "", "sem_data_evento_corpo"

    termos_prazo = (
        "periodo de recebimento",
        "recebimento de contribuic",
        "contribuicoes poderao ser dirigidas",
        "periodo de contribuic",
        "obtencao do edital",
        "entrega de propostas",
        "entrega dos envelopes",
        "pedidos de esclarecimento",
        "impugnacao",
        "publicacao do edital",
        "inscric",
        "credenciamento",
        "apresentacao realizada",
        "apresentacao ",
        "despacho selc",
        "deliberacao-dg",
        "reuniao ordinaria",
    )
    termos_evento = (
        "realizara leilao no dia",
        "sessao publica do leilao",
        "sessao publica",
        "leilao na b3",
        "audiencia publica presencial",
        "audiencia publica virtual",
        "realizacao da audiencia",
        "data da audiencia",
    )

    so_prazo = False
    candidatos_evento: list[tuple[str, str, str]] = []

    for ln in linhas_corpo:
        ln_norm = cl.normalizar_texto(ln)
        if not ln_norm:
            continue
        eh_prazo = any(p in ln_norm for p in termos_prazo) or bool(
            re.search(r"\bno periodo de\s+\d{1,2}/\d{1,2}", ln_norm)
        )
        eh_evento = any(e in ln_norm for e in termos_evento)
        if eh_prazo and not eh_evento:
            if re.search(r"\b\d{1,2}/\d{1,2}(?:/202\d)?\b", ln_norm):
                so_prazo = True
            continue
        if eh_evento:
            d_ev, h_ev, m_dt = extrair_data_evento_texto(ln, dt_pub or datetime.date.today().isoformat(), permitir_passado=True)
            if d_ev:
                candidatos_evento.append((d_ev, h_ev, f"corpo_antaq:{m_dt}"))

    if candidatos_evento:
        # Se houver mais de uma sessão (ex.: virtual + presencial), escolhe a mais próxima/futura ou a última cronológica
        hoje_iso = datetime.date.today().isoformat()
        futuros = [c for c in candidatos_evento if c[0] >= hoje_iso]
        escolhido = min(futuros, key=lambda c: c[0]) if futuros else max(candidatos_evento, key=lambda c: c[0])
        return escolhido

    if so_prazo:
        return None, "", "somente_prazo_contribuicoes"
    return None, "", "sem_data_evento_corpo"


def coletar_eventos_govbr_setor(
    data_inicio: str,
    data_fim: str,
    cfg: dict[str, Any] | None = None,
    sess: requests.Session | None = None,
) -> dict[str, Any]:
    """
    Coleta eventos públicos futuros (leilões, assinaturas, seminários, audiências e reuniões de diretoria)
    das buscas JSON oficiais do gov.br (MPOR, MT, ANTAQ, ANAC) e das páginas de leilões/audiências da ANTAQ
    (A-087, Decisões 80 e 88; leitura do corpo ANTAQ pela A-092, Decisão 91).
    Espaçamento >= 3,5 s em gov.br; para imediatamente em HTTP 429 naquela fonte.
    """
    cfg = cfg or cl.carregar_termos()
    sess = sess or cl._criar_sessao()
    alvos = [
        ("MPOR", "Ministério de Portos e Aeroportos", "https://www.gov.br/portos-e-aeroportos/++api++/pt-br/@search?portal_type=News+Item&sort_on=effective&sort_order=descending&b_size=60"),
        ("MT", "Ministério dos Transportes", "https://www.gov.br/transportes/++api++/pt-br/@search?portal_type=News+Item&sort_on=effective&sort_order=descending&b_size=40"),
        ("ANTAQ", "Agência Nacional de Transportes Aquaviários", "https://www.gov.br/antaq/++api++/pt-br/@search?portal_type=News+Item&sort_on=effective&sort_order=descending&b_size=40"),
        ("ANAC", "Agência Nacional de Aviação Civil", "https://www.gov.br/anac/++api++/pt-br/@search?portal_type=News+Item&sort_on=effective&sort_order=descending&b_size=40"),
        ("ANTAQ", "ANTAQ — Leilões e Arrendamentos", "https://www.gov.br/antaq/++api++/pt-br/assuntos/leiloes"),
        ("ANTAQ", "ANTAQ — Audiências Públicas em Andamento", "https://www.gov.br/antaq/++api++/pt-br/acesso-a-informacao/participacao-social/audiencias-e-consultas-publicas/audiencias-publicas-em-andamento"),
    ]

    aprovados: list[dict[str, Any]] = []
    descartados: list[dict[str, Any]] = []
    avisos: list[str] = []
    siglas_avisadas: set[str] = set()
    erros_tecnicos: list[str] = []
    total_lidos = 0
    sem_data_count = 0
    orgaos_ok = 0
    paginas_antaq_abertas = 0
    paginas_mpor_abertas = 0
    parou_por_429 = False

    def _registrar_falha_govbr(sigla_org: str, detalhe_tec: str) -> None:
        erros_tecnicos.append(detalhe_tec)
        print(f"   [AGENDA] Falha técnica {sigla_org}: {detalhe_tec}", flush=True)
        if sigla_org not in siglas_avisadas:
            siglas_avisadas.add(sigla_org)
            avisos.append(f"Agenda de {sigla_org} indisponível às {_hora_brt()}")

    for sigla, nome_org, url_api in alvos:
        if parou_por_429:
            break
        st, txt, err = _http_get_govbr_json(url_api, sess=sess, timeout=18)
        if st == 429:
            parou_por_429 = True
            _registrar_falha_govbr(sigla, f"{sigla} ({url_api.split('/')[-1].split('?')[0]}): {err}")
            break
        if err or st != 200 or not txt:
            _registrar_falha_govbr(sigla, f"{sigla} ({url_api.split('/')[-1].split('?')[0]}): {err or f'HTTP {st}'}")
            continue
        try:
            data = json.loads(txt)
        except Exception as e:
            _registrar_falha_govbr(sigla, f"{sigla}: JSON inválido ({type(e).__name__})")
            continue

        orgaos_ok += 1
        eh_alvo_antaq_corpo = any(suf in url_api for suf in _ALVOS_ANTAQ_LEITURA_CORPO)
        items = data.get("items") or []
        for it in items:
            if not isinstance(it, dict):
                continue
            tit = (it.get("title") or "").strip()
            desc = (it.get("description") or "").strip()
            aid_bruto = (it.get("@id") or "").strip()
            lk = aid_bruto.replace("/++api++", "")
            dt_pub = (it.get("effective") or it.get("created") or it.get("modified") or "")[:10]
            if not tit or not dt_pub:
                continue
            total_lidos += 1

            tipo_ev, mot_tipo = _classificar_tipo_evento_setor(tit, desc)
            gatilho_corpo_mpor = (
                sigla == "MPOR"
                and any(k in cl.normalizar_texto(f"{tit} {desc}") for k in _GATILHOS_CORPO_MPOR)
            )
            if not tipo_ev and not (mot_tipo == "sem_tipo_evento" and gatilho_corpo_mpor):
                descartados.append({"orgao": sigla, "titulo": tit, "motivo": mot_tipo})
                continue

            data_ev, hora_ev, mot_dt = extrair_data_evento_texto(f"{tit}. {desc}", dt_pub)
            if (
                not data_ev
                and eh_alvo_antaq_corpo
                and not parou_por_429
                and (it.get("@type") or "") != "File"
                and aid_bruto
                and paginas_antaq_abertas < MAX_PAGINAS_ANTAQ_CORPO
            ):
                url_item_api = _url_api_antaq(aid_bruto)
                paginas_antaq_abertas += 1
                st_p, txt_p, err_p = _http_get_govbr_json(url_item_api, sess=sess, timeout=18)
                if st_p == 429:
                    parou_por_429 = True
                    _registrar_falha_govbr(sigla, f"{sigla} (corpo ANTAQ): {err_p}")
                elif st_p == 200 and txt_p:
                    try:
                        obj_p = json.loads(txt_p)
                        linhas_p = _extrair_linhas_corpo_govbr_json(obj_p)
                        data_ev, hora_ev, mot_dt = _extrair_data_evento_corpo_antaq(linhas_p, dt_pub)
                    except Exception:
                        mot_dt = "sem_data_evento_corpo"
                else:
                    mot_dt = "sem_data_evento_corpo"
            elif (
                (not data_ev or not tipo_ev)
                and gatilho_corpo_mpor
                and ((not data_ev and mot_dt == "sem_data_evento") or (data_ev and data_inicio <= data_ev <= data_fim))
                and not parou_por_429
                and aid_bruto
                and paginas_mpor_abertas < MAX_PAGINAS_MPOR_CORPO
            ):
                paginas_mpor_abertas += 1
                url_mpor_api = (
                    aid_bruto
                    if "/++api++/" in aid_bruto
                    else aid_bruto.replace("/portos-e-aeroportos/pt-br/", "/portos-e-aeroportos/++api++/pt-br/", 1)
                )
                st_p, txt_p, err_p = _http_get_govbr_json(url_mpor_api, sess=sess, timeout=18)
                if st_p == 429:
                    parou_por_429 = True
                    _registrar_falha_govbr(sigla, f"{sigla} (corpo MPOR): {err_p}")
                elif st_p == 200 and txt_p:
                    try:
                        obj_p = json.loads(txt_p)
                        linhas_p = _extrair_linhas_corpo_govbr_json(obj_p)
                        texto_corpo = " ".join(linhas_p[:12])
                        if not tipo_ev:
                            tipo_ev, mot_tipo = _classificar_tipo_evento_setor(tit, f"{desc} {texto_corpo}")
                        if not data_ev:
                            data_ev, hora_ev, mot_dt_c = extrair_data_evento_texto(texto_corpo, dt_pub)
                            if data_ev:
                                mot_dt = f"corpo_mpor:{mot_dt_c}"
                    except Exception:
                        pass

            if not tipo_ev:
                descartados.append({"orgao": sigla, "titulo": tit, "motivo": mot_tipo})
                continue

            if not data_ev:
                if mot_dt in ("sem_data_evento", "sem_data_evento_corpo", "somente_prazo_contribuicoes"):
                    sem_data_count += 1
                descartados.append({"orgao": sigla, "titulo": tit, "motivo": mot_dt})
                continue

            if not (data_inicio <= data_ev <= data_fim):
                descartados.append({"orgao": sigla, "titulo": tit, "data_evento": data_ev, "motivo": "fora_da_janela"})
                continue

            # Aplica classificação temática de termos_legislativo.json (permite eventos institucionais de MPOR/MT/ANTAQ/ANAC mesmo quando o título usa "conectividade aérea" ou "estudos aquaviários")
            cls_t = cl.classificar_temas(f"{tit} {desc}", config=cfg)
            temas, termos = cls_t.get("temas") or [], cls_t.get("termos") or []
            eh_setorial_direto = any(
                k in cl.normalizar_texto(f"{tit} {desc}")
                for k in ("leilao", "concessao", "arrendamento", "portuari", "aquaviari", "aeroport", "aerea", "rodovia", "ferrovia", "hidrovia", "diretoria colegiada", "agenda conectar")
            )
            if not temas and not eh_setorial_direto:
                descartados.append({"orgao": sigla, "titulo": tit, "data_evento": data_ev, "motivo": "sem_termo_legislativo"})
                continue

            hid = hashlib.sha1(f"{sigla}|{data_ev}|{cl.normalizar_texto(tit)[:90]}".encode("utf-8")).hexdigest()[:12]
            assunto_fmt = tit if not desc else f"{tit} — {desc}"
            aprovados.append({
                "id_evento": f"GOVBR-{sigla}-{hid}",
                "casa": sigla,
                "bloco": "Executivo",
                "orgao_sigla": sigla,
                "orgao_nome": nome_org,
                "data": data_ev,
                "hora": hora_ev,
                "data_hora": f"{data_ev}T{hora_ev}" if hora_ev else data_ev,
                "tipo": tipo_ev,
                "assunto": cl.truncar_ementa(assunto_fmt, 240),
                "processos": [],
                "convidados": [],
                "link": lk,
                "temas": temas or ["infraestrutura_setorial"],
                "termos_casados": list(dict.fromkeys(termos)),
                "novo": False,
                "data_publicacao_origem": dt_pub,
                "padrao_data": mot_dt,
            })

    return {
        "fonte": "Executivo/Agências (gov.br)",
        "disponivel": orgaos_ok > 0,
        "aviso_falha": " | ".join(avisos),
        "siglas_falha": sorted(siglas_avisadas),
        "erro_tecnico": " | ".join(erros_tecnicos),
        "eventos": aprovados,
        "descartados": descartados,
        "fora_por_comissao": [],
        "total_lidos": total_lidos,
        "sem_data_count": sem_data_count,
        "paginas_antaq_abertas": paginas_antaq_abertas,
    }


def _identificar_sigla_orgao_dou(org_str: str, texto_norm: str) -> str:
    on = cl.normalizar_texto(org_str)
    if "antaq" in on or "transportes aquaviarios" in on:
        return "ANTAQ"
    if "antt" in on or "transportes terrestres" in on:
        return "ANTT"
    if "anac" in on or "aviacao civil" in on:
        return "ANAC"
    if "portos e aeroportos" in on:
        return "MPOR"
    if "ministerio dos transportes" in on:
        return "MT"
    if "ppi" in on or "parcerias de investimentos" in on:
        return "PPI"
    for sg in ("ANTAQ", "ANTT", "ANAC", "MPOR"):
        if sg.lower() in texto_norm:
            return sg
    return "DOU"


def coletar_sessoes_dou_agenda(
    data_inicio: str,
    data_fim: str,
    cfg: dict[str, Any] | None = None,
    atos_do_dia: dict[str, Any] | None = None,
    pasta_cache_dou: Path | str | None = None,
) -> dict[str, Any]:
    """
    Extrai avisos de sessão pública, audiência pública e leilão com data futura dos JSONs do DOU
    já coletados no fluxo (zero requisição extra ao INLABS; A-087, Decisão 88a/c).
    Inclui Comunicados Relevantes da ANTT apenas quando tiverem data futura de sessão/leilão e tema.
    """
    cfg = cfg or cl.carregar_termos()
    pasta_dou = Path(pasta_cache_dou) if pasta_cache_dou else (Path(__file__).resolve().parent.parent / "radar_participativo" / "cache_dou")

    registros_dou: list[dict[str, Any]] = []
    arquivos_lidos: list[str] = []

    if pasta_dou.is_dir():
        # Lê apenas os arquivos de cache mais recentes (por mtime) correspondentes aos últimos dias úteis
        arqs = sorted(pasta_dou.glob("dou_??-??-????_do*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:6]
        for arq in arqs:
            try:
                d = json.loads(arq.read_text(encoding="utf-8", errors="ignore"))
                if isinstance(d, dict) and isinstance(d.get("itens"), list):
                    arquivos_lidos.append(arq.name)
                    registros_dou.extend(d["itens"])
            except Exception:
                continue

    # Fallback: se o cache_dou não estiver disponível, aproveita atos já carregados em atos_do_dia
    origem_fallback = False
    if not registros_dou and isinstance(atos_do_dia, dict) and atos_do_dia.get("atos"):
        origem_fallback = True
        for ato in atos_do_dia.get("atos") or []:
            registros_dou.append({
                "hierarchyStr": ato.get("orgao") or "",
                "title": ato.get("titulo") or "",
                "content": ato.get("ementa") or "",
                "pubDate": atos_do_dia.get("data_br") or "",
                "url_oficial": ato.get("link") or "",
            })

    if not registros_dou:
        return {
            "fonte": "DOU (Sessões/Leilões)",
            "disponivel": False,
            "aviso_falha": "Atos do DOU indisponíveis localmente para extração de sessões futuras (sem nova requisição ao INLABS)",
            "eventos": [],
            "descartados": [],
            "fora_por_comissao": [],
            "total_lidos": 0,
            "sem_data_count": 0,
            "arquivos_lidos": [],
        }

    # Links já presentes em "Atos do dia" (para evitar repetir no mesmo dia sem data futura)
    links_atos_dia = {
        (a.get("link") or "").strip()
        for a in ((atos_do_dia or {}).get("atos") or [])
        if isinstance(a, dict) and a.get("link")
    }

    aprovados: list[dict[str, Any]] = []
    descartados: list[dict[str, Any]] = []
    sem_data_count = 0
    total_lidos = 0

    for it in registros_dou:
        if not isinstance(it, dict):
            continue
        org_raw = str(it.get("hierarchyStr") or "")
        tit = str(it.get("title") or it.get("titulo") or "").strip()
        cont = str(it.get("content") or it.get("texto_integral") or "").strip()
        pub_br = str(it.get("pubDate") or "").strip()
        link = str(it.get("url_oficial") or "").strip()
        if not tit:
            continue

        txt = f"{org_raw} {tit} {cont[:1000]}"
        tn = cl.normalizar_texto(txt)
        org_ok = any(
            k in tn
            for k in ("antaq", "antt", "anac", "portos e aeroportos", "ministerio dos transportes", "infra s.a", "programa de parcerias")
        )
        if not org_ok:
            continue

        eh_aviso_evento = any(
            k in tn
            for k in ("audiencia publica", "sessao publica", "aviso de leilao", "leilao", "reuniao de diretoria", "reuniao deliberativa", "tomada de subsidio", "comunicado relevante")
        )
        if not eh_aviso_evento:
            continue
        if any(k in cl.normalizar_texto(tit) for k in ("extrato de contrato", "extrato de termo", "extrato de apostilamento", "aviso de dispensa", "aviso de inexigibilidade")):
            continue
        # Decisao de Marcos (11/12/2026): pregao e outras compras comuns nao entram na agenda
        if any(k in cl.normalizar_texto(f"{tit} {cont[:300]}") for k in ("pregao", "registro de precos", "dispensa eletronica")):
            descartados.append({"orgao": org_raw[:60], "titulo": tit, "motivo": "compra_comum_pregao"})
            continue

        total_lidos += 1
        # Converte pubDate DD/MM/AAAA -> YYYY-MM-DD
        m_pub = re.match(r"(\d{2})/(\d{2})/(\d{4})", pub_br)
        pub_iso = f"{m_pub.group(3)}-{m_pub.group(2)}-{m_pub.group(1)}" if m_pub else data_inicio

        # Procura todas as datas futuras no texto do aviso (priorizando datas estritamente > pub_iso)
        data_ev = None
        hora_ev = _extrair_hora_texto(cl.normalizar_texto(cont[:1200]))
        datas_futuras = []
        for d_s, m_s, a_s in re.findall(r"\b(\d{2})/(\d{2})/(202\d)\b", cont[:1500]):
            try:
                iso_c = datetime.date(int(a_s), int(m_s), int(d_s)).isoformat()
                if iso_c > pub_iso and data_inicio <= iso_c <= data_fim:
                    datas_futuras.append(iso_c)
            except ValueError:
                pass
        if not datas_futuras:
            dt_ex, hr_ex, mot_ex = extrair_data_evento_texto(f"{tit}. {cont[:1000]}", pub_iso)
            if dt_ex and dt_ex > pub_iso and data_inicio <= dt_ex <= data_fim:
                datas_futuras.append(dt_ex)
                hora_ev = hora_ev or hr_ex

        if not datas_futuras:
            sem_data_count += 1
            descartados.append({"orgao": org_raw[:60], "titulo": tit, "motivo": "sem_data_futura_na_janela"})
            continue

        data_ev = sorted(datas_futuras)[0]
        # Se for exatamente o mesmo link de Atos do dia e data_ev == pub_iso (já protegido acima por > pub_iso), pula
        if link and link in links_atos_dia and data_ev <= pub_iso:
            continue

        cls_t = cl.classificar_temas(txt, config=cfg)
        temas, termos = cls_t.get("temas") or [], cls_t.get("termos") or []
        if not temas:
            descartados.append({"orgao": org_raw[:60], "titulo": tit, "data_evento": data_ev, "motivo": "sem_termo_legislativo"})
            continue

        sigla = _identificar_sigla_orgao_dou(org_raw, tn)
        eh_com_antt = "comunicado relevante" in cl.normalizar_texto(tit)
        if eh_com_antt:
            # Regra 88(c): Comunicado Relevante da ANTT entra só se trouxer sessão pública ou leilão futuro
            if not any(k in tn for k in ("sessao publica", "audiencia publica", "leilao")):
                descartados.append({"orgao": sigla, "titulo": tit, "data_evento": data_ev, "motivo": "comunicado_antt_sem_sessao_ou_leilao"})
                continue

        tipo_ev = "Leilão" if "leilao" in tn else ("Audiência / Sessão Pública" if ("audiencia" in tn or "sessao" in tn) else "Reunião / Aviso DOU")
        resumo_limpo = " ".join(cont[:220].split())
        assunto = f"{tit} — {resumo_limpo}" if resumo_limpo else tit
        hid = hashlib.sha1(f"DOU|{sigla}|{data_ev}|{cl.normalizar_texto(tit)[:80]}".encode("utf-8")).hexdigest()[:12]

        aprovados.append({
            "id_evento": f"DOU-{sigla}-{hid}",
            "casa": sigla,
            "bloco": "DOU",
            "orgao_sigla": f"{sigla} (DOU)",
            "orgao_nome": org_raw[:100] or sigla,
            "data": data_ev,
            "hora": hora_ev,
            "data_hora": f"{data_ev}T{hora_ev}" if hora_ev else data_ev,
            "tipo": tipo_ev,
            "assunto": cl.truncar_ementa(assunto, 240),
            "processos": [],
            "convidados": [],
            "link": link or "https://www.in.gov.br/servicos/diario-oficial-da-uniao",
            "temas": temas,
            "termos_casados": list(dict.fromkeys(termos)),
            "novo": False,
        })

    return {
        "fonte": "DOU (Sessões/Leilões)",
        "disponivel": True,
        "aviso_falha": "",
        "erro_tecnico": "",
        "eventos": aprovados,
        "descartados": descartados,
        "fora_por_comissao": [],
        "total_lidos": total_lidos,
        "sem_data_count": sem_data_count,
        "arquivos_lidos": arquivos_lidos,
        "usou_fallback_atos": origem_fallback,
    }


def _carregar_ids_agenda_edicao_anterior(
    pastas_historico: list[Path | str] | None,
    hoje_iso: str,
) -> set[str]:
    """Lê os data-agenda-id da edição anterior mais recente do clipping no histórico (para marcar 'novo')."""
    if not pastas_historico:
        return set()
    candidatos: list[tuple[str, Path]] = []
    for p in pastas_historico:
        pasta = Path(p)
        if not pasta.is_dir():
            continue
        for arq in pasta.glob("clipping_????-??-??.html"):
            dt = arq.stem.replace("clipping_", "")
            if dt < hoje_iso:
                candidatos.append((dt, arq))
    if not candidatos:
        return set()
    candidatos.sort(key=lambda x: x[0], reverse=True)
    try:
        conteudo = candidatos[0][1].read_text(encoding="utf-8", errors="ignore")
        return set(re.findall(r'data-agenda-id="([^"]+)"', conteudo))
    except Exception:
        return set()


def _resumir_descartados_por_motivo(fontes: dict[str, Any]) -> dict[str, Any]:
    """Resume a contagem de descartados por motivo em cada fonte (sem dados pessoais)."""
    resumo: dict[str, Any] = {}
    for nome_f, dados_f in (fontes or {}).items():
        if not isinstance(dados_f, dict):
            continue
        desc = dados_f.get("descartados") or []
        cont_mot: dict[str, int] = {}
        por_org: dict[str, dict[str, int]] = {}
        for d in desc:
            if not isinstance(d, dict):
                continue
            mot = str(d.get("motivo") or "outro").strip() or "outro"
            cont_mot[mot] = cont_mot.get(mot, 0) + 1
            if nome_f == "govbr_setor":
                org = str(d.get("orgao") or "OUTRO").strip() or "OUTRO"
                por_org.setdefault(org, {})
                por_org[org][mot] = por_org[org].get(mot, 0) + 1
        bloco_res: dict[str, Any] = {"total": len(desc), "motivos": cont_mot}
        if por_org:
            bloco_res["por_orgao"] = por_org
        resumo[nome_f] = bloco_res
    return resumo


def coletar_agenda_proximos_dias(
    data_inicio: str | None = None,
    data_fim: str | None = None,
    dias_frente: int = 7,
    pastas_historico: list[Path | str] | None = None,
    ids_anteriores: set[str] | None = None,
    caminho_termos: Path | None = None,
    atos_do_dia: dict[str, Any] | None = None,
    incluir_executivo_agencias: bool = True,
    pasta_cache_dou: Path | str | None = None,
) -> dict[str, Any]:
    """Coleta a agenda unificada (STF, TCU, Câmara, Senado, Executivo/Agências gov.br e DOU sessões) sem IA."""
    hoje = datetime.date.today()
    d_ini_obj = datetime.date.fromisoformat(data_inicio) if data_inicio else hoje
    d_fim_obj = datetime.date.fromisoformat(data_fim) if data_fim else (d_ini_obj + datetime.timedelta(days=dias_frente))
    d_ini = d_ini_obj.isoformat()
    d_fim = d_fim_obj.isoformat()
    janela_br = f"{d_ini_obj.strftime('%d/%m/%Y')} a {d_fim_obj.strftime('%d/%m/%Y')}"

    cfg = cl.carregar_termos(caminho_termos)
    sess = cl._criar_sessao()

    res_camara = coletar_agenda_camara(d_ini, d_fim, cfg=cfg, sess=sess)
    res_senado = coletar_agenda_senado(d_ini, d_fim, cfg=cfg, sess=sess)
    time.sleep(1.0)
    res_senado_plen = coletar_agenda_senado_plenario(d_ini, d_fim, cfg=cfg, sess=sess)
    res_tcu = coletar_agenda_tcu(d_ini, d_fim, cfg=cfg, sess=sess)
    res_stf = coletar_agenda_stf(d_ini, d_fim, cfg=cfg, sess=sess)

    fontes: dict[str, Any] = {
        "camara": res_camara,
        "senado": res_senado,
        "senado_plenario": res_senado_plen,
        "tcu": res_tcu,
        "stf": res_stf,
    }
    lista_fontes_ordem = [res_stf, res_tcu, res_camara, res_senado, res_senado_plen]

    res_govbr = None
    res_dou = None
    if incluir_executivo_agencias:
        res_govbr = coletar_eventos_govbr_setor(d_ini, d_fim, cfg=cfg, sess=sess)
        res_dou = coletar_sessoes_dou_agenda(d_ini, d_fim, cfg=cfg, atos_do_dia=atos_do_dia, pasta_cache_dou=pasta_cache_dou)
        fontes["govbr_setor"] = res_govbr
        fontes["dou_sessoes"] = res_dou
        lista_fontes_ordem.extend([res_govbr, res_dou])

    # Marcos, 29/12/2026: um único aviso curto com os nomes das fontes; motivo e erro ficam em por_fonte e erro_tecnico
    nomes_fonte = {"camara": "Câmara", "senado": "Senado", "senado_plenario": "Senado", "tcu": "TCU", "stf": "STF", "dou_sessoes": "Diário Oficial"}
    nomes_falha = [nomes_fonte[k] for k, r in fontes.items() if k in nomes_fonte and not r.get("disponivel") and r.get("aviso_falha")]
    # Inclui avisos parciais do gov.br (ex.: um órgão deu 429 mas outros funcionaram)
    if res_govbr and res_govbr.get("aviso_falha"):
        nomes_falha.extend(res_govbr.get("siglas_falha") or ["Órgãos do Executivo"])
    avisos_falha = [cl.aviso_indisponivel(nomes_falha)] if nomes_falha else []
    alguma_disponivel = any(r.get("disponivel") for r in fontes.values())

    # Deduplicação interna da agenda (exata + similaridade >= 0,75 para mesmo órgão e mesma data)
    ids_vistos: set[str] = set()
    chaves_vistas: set[tuple[str, str, str, str]] = set()
    eventos: list[dict[str, Any]] = []
    for r in lista_fontes_ordem:
        for ev in r.get("eventos") or []:
            assunto_norm = cl.normalizar_texto(ev["assunto"])
            chave_alt = (
                ev["casa"],
                ev["orgao_sigla"],
                ev["data"],
                assunto_norm[:80],
            )
            if ev["id_evento"] in ids_vistos or chave_alt in chaves_vistas:
                continue
            # Deduplicação por similaridade (>= 0,75) aplicada apenas entre Executivo (gov.br) e DOU (mesmo órgão e mesma data)
            if ev.get("bloco") in ("Executivo", "DOU"):
                dup_sim = any(
                    e.get("bloco") in ("Executivo", "DOU")
                    and e["casa"] == ev["casa"]
                    and e["data"] == ev["data"]
                    and SequenceMatcher(None, assunto_norm[:120], cl.normalizar_texto(e["assunto"])[:120]).ratio() >= 0.75
                    for e in eventos
                )
                if dup_sim:
                    continue
            ids_vistos.add(ev["id_evento"])
            chaves_vistas.add(chave_alt)
            eventos.append(ev)

    eventos.sort(key=lambda e: (e.get("data") or "9999-99-99", e.get("hora") or "99:99", e.get("bloco") or "", e.get("orgao_sigla") or ""))

    prev_ids = ids_anteriores if ids_anteriores is not None else _carregar_ids_agenda_edicao_anterior(pastas_historico, d_ini)
    for ev in eventos:
        ev["novo"] = ev["id_evento"] not in prev_ids

    fora_por_comissao = (res_camara.get("fora_por_comissao") or []) + (res_senado.get("fora_por_comissao") or [])

    # Decisão 92 (A-093): contagem de eventos do Executivo por órgão (MPOR, MT, ANTAQ, ANAC e demais)
    executivo_por_orgao: dict[str, int] = {"MPOR": 0, "MT": 0, "ANTAQ": 0, "ANAC": 0}
    if res_govbr:
        for ev_g in res_govbr.get("eventos") or []:
            sig = str(ev_g.get("orgao_sigla") or ev_g.get("casa") or "OUTRO").strip() or "OUTRO"
            executivo_por_orgao[sig] = executivo_por_orgao.get(sig, 0) + 1

    descartados_por_motivo = _resumir_descartados_por_motivo(fontes)
    erros_tecnicos = {
        k: str(r["erro_tecnico"])
        for k, r in fontes.items()
        if isinstance(r, dict) and r.get("erro_tecnico")
    }

    return {
        "disponivel": alguma_disponivel,
        "parcial": alguma_disponivel and bool(avisos_falha),
        "data_inicio": d_ini,
        "data_fim": d_fim,
        "janela_br": janela_br,
        "avisos_falha": avisos_falha,
        "aviso_falha": " | ".join(avisos_falha),
        "erro_tecnico": erros_tecnicos,
        "eventos": eventos,
        "fora_por_comissao": fora_por_comissao,
        "descartados_por_motivo": descartados_por_motivo,
        "por_fonte": fontes,
        "metricas": {
            "total_eventos": len(eventos),
            "novos": sum(1 for e in eventos if e.get("novo")),
            "camara": len(res_camara.get("eventos") or []),
            "senado": len(res_senado.get("eventos") or []) + len(res_senado_plen.get("eventos") or []),
            "senado_comissoes": len(res_senado.get("eventos") or []),
            "senado_plenario": len(res_senado_plen.get("eventos") or []),
            "tcu": len(res_tcu.get("eventos") or []),
            "stf": len(res_stf.get("eventos") or []),
            "govbr_setor": len(res_govbr.get("eventos") or []) if res_govbr else 0,
            "executivo_por_orgao": executivo_por_orgao,
            "dou_sessoes": len(res_dou.get("eventos") or []) if res_dou else 0,
            "fora_por_comissao": len(fora_por_comissao),
            "paginas_antaq_abertas": int(res_govbr.get("paginas_antaq_abertas") or 0) if res_govbr else 0,
        },
    }


def anexar_agenda_no_diagnostico(caminho_diag: Path | str, agenda: dict[str, Any]) -> bool:
    """Atualiza a chave 'agenda' em diagnostico_AAAA-MM-DD.json (se o arquivo existir; Decisão 92, A-093)."""
    try:
        arq = Path(caminho_diag)
        if not arq.is_file():
            return False
        dados = json.loads(arq.read_text(encoding="utf-8"))
        m = (agenda or {}).get("metricas") or {}
        avisos_brutos = (agenda or {}).get("avisos_falha") or []
        if not avisos_brutos and (agenda or {}).get("aviso_falha"):
            avisos_brutos = [str(agenda["aviso_falha"])]
        avisos_limpos = [
            re.sub(r"[\w.+-]+@[\w.-]+", "[redigido]", str(a)).strip()[:240]
            for a in avisos_brutos
            if str(a).strip()
        ]
        erros_tec_raw = (agenda or {}).get("erro_tecnico")
        if not erros_tec_raw:
            por_fonte = (agenda or {}).get("por_fonte") or {}
            erros_tec_raw = {
                str(k): str(v.get("erro_tecnico"))
                for k, v in por_fonte.items()
                if isinstance(v, dict) and v.get("erro_tecnico")
            }
        erros_tec_limpos: dict[str, str] = {}
        if isinstance(erros_tec_raw, dict):
            for k, v in erros_tec_raw.items():
                txt_e = re.sub(r"[\w.+-]+@[\w.-]+", "[redigido]", str(v or "")).strip()
                if txt_e:
                    erros_tec_limpos[str(k)] = txt_e
        elif isinstance(erros_tec_raw, str) and erros_tec_raw.strip():
            erros_tec_limpos["geral"] = re.sub(r"[\w.+-]+@[\w.-]+", "[redigido]", erros_tec_raw).strip()
        exec_org_raw = m.get("executivo_por_orgao") or {}
        exec_org = {str(k): int(v or 0) for k, v in exec_org_raw.items()}
        dados["agenda"] = {
            "disponivel": bool((agenda or {}).get("disponivel")),
            "parcial": bool((agenda or {}).get("parcial")),
            "janela_br": str((agenda or {}).get("janela_br") or ""),
            "total_eventos": int(m.get("total_eventos") or 0),
            "novos": int(m.get("novos") or 0),
            "por_bloco": {
                "stf": int(m.get("stf") or 0),
                "tcu": int(m.get("tcu") or 0),
                "camara": int(m.get("camara") or 0),
                "senado": int(m.get("senado") or 0),
                "executivo": int(m.get("govbr_setor") or 0),
                "dou": int(m.get("dou_sessoes") or 0),
            },
            "executivo_por_orgao": exec_org,
            "dou_sessoes": int(m.get("dou_sessoes") or 0),
            "fora_por_comissao": int(m.get("fora_por_comissao") or 0),
            "paginas_antaq_abertas": int(m.get("paginas_antaq_abertas") or 0),
            "avisos": avisos_limpos,
            "erro_tecnico": erros_tec_limpos,
            "descartados_por_motivo": (agenda or {}).get("descartados_por_motivo") or {},
        }
        arq.write_bytes((json.dumps(dados, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        return True
    except Exception:
        return False
