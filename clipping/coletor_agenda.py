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
import html
import io
import re
import time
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
                return {
                    "fonte": "Câmara",
                    "disponivel": False,
                    "aviso_falha": f"Câmara (/api/v2/eventos) respondeu HTTP {resp.status_code}",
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
                            prop = item.get("proposicao_") or item.get("proposicaoRelacionada_") or {}
                            sig_p = str(prop.get("siglaTipo") or "").strip()
                            num_p = prop.get("numero")
                            ano_p = prop.get("ano")
                            ementa_p = str(prop.get("ementa") or item.get("titulo") or "").strip()
                            ident_p = f"{sig_p} {num_p}/{ano_p}".strip() if (sig_p and num_p and ano_p) else str(item.get("titulo") or "").strip()
                            cls_p = cl.classificar_temas(ementa_p, config=cfg, sigla=sig_p)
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
            "eventos": aprovados,
            "descartados": descartados,
            "fora_por_comissao": fora_por_comissao,
            "brutos": brutos,
            "total_lidos": len(eventos),
        }
    except Exception as e:
        return {
            "fonte": "Câmara",
            "disponivel": False,
            "aviso_falha": f"Falha na consulta à agenda da Câmara ({e})",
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
            return {
                "fonte": "Senado",
                "disponivel": False,
                "aviso_falha": f"Senado (/comissao/agenda) respondeu HTTP {resp.status_code}",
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
                    mat = it.get("materia") or it
                    ident_m = str(mat.get("descricaoIdentificacao") or it.get("identificacao") or "").strip()
                    em_m = str(mat.get("ementa") or it.get("ementa") or it.get("descricao") or "").strip()
                    sig_m = ident_m.split()[0] if ident_m else ""
                    cls_m = cl.classificar_temas(em_m, config=cfg, sigla=sig_m)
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
            "eventos": aprovados,
            "descartados": descartados,
            "fora_por_comissao": fora_por_comissao,
            "brutos": brutos,
            "total_lidos": len(reunioes),
        }
    except Exception as e:
        return {
            "fonte": "Senado",
            "disponivel": False,
            "aviso_falha": f"Falha na consulta à agenda do Senado ({e})",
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
            return {
                "fonte": "TCU",
                "disponivel": False,
                "aviso_falha": f"Portal de Sessões do TCU respondeu HTTP {resp.status_code}",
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
            "eventos": aprovados,
            "descartados": descartados,
            "fora_por_comissao": [],
            "brutos": brutos,
            "trechos_pauta": trechos_pauta,
            "total_lidos": sessoes_lidas,
        }
    except Exception as e:
        return {
            "fonte": "TCU",
            "disponivel": False,
            "aviso_falha": f"Falha na consulta às sessões do Plenário do TCU ({e})",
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
            return {
                "fonte": "STF",
                "disponivel": False,
                "aviso_falha": (
                    f"STF bloqueia acesso automatizado (HTTP {resp.status_code}) em {STF_PAUTA_URL}; "
                    "pautas do Plenário e do Plenário Virtual indisponíveis automaticamente"
                ),
                "eventos": [],
                "descartados": [],
                "fora_por_comissao": [],
                "brutos": [],
                "trechos_pauta": [],
                "total_lidos": 0,
            }
        if resp.status_code != 200:
            return {
                "fonte": "STF",
                "disponivel": False,
                "aviso_falha": f"Portal do STF ({STF_PAUTA_URL}) respondeu HTTP {resp.status_code}",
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
            return {
                "fonte": "STF",
                "disponivel": False,
                "aviso_falha": f"STF não retornou conteúdo de pauta legível em {STF_PAUTA_URL}",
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
            "eventos": [],
            "descartados": [],
            "fora_por_comissao": [],
            "brutos": [],
            "trechos_pauta": [{"link": STF_PAUTA_URL, "trecho": texto_limpo[:500]}],
            "total_lidos": 0,
        }
    except Exception as e:
        return {
            "fonte": "STF",
            "disponivel": False,
            "aviso_falha": f"Falha na consulta à pauta do STF ({e})",
            "eventos": [],
            "descartados": [],
            "fora_por_comissao": [],
            "brutos": [],
            "trechos_pauta": [],
            "total_lidos": 0,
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


def coletar_agenda_proximos_dias(
    data_inicio: str | None = None,
    data_fim: str | None = None,
    dias_frente: int = 7,
    pastas_historico: list[Path | str] | None = None,
    ids_anteriores: set[str] | None = None,
    caminho_termos: Path | None = None,
) -> dict[str, Any]:
    """Coleta a agenda unificada (STF, TCU, Câmara e Senado) de hoje até +7 dias corridos, sem IA."""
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
    res_tcu = coletar_agenda_tcu(d_ini, d_fim, cfg=cfg, sess=sess)
    res_stf = coletar_agenda_stf(d_ini, d_fim, cfg=cfg, sess=sess)

    fontes = {
        "camara": res_camara,
        "senado": res_senado,
        "tcu": res_tcu,
        "stf": res_stf,
    }
    avisos_falha = [r["aviso_falha"] for r in fontes.values() if not r.get("disponivel") and r.get("aviso_falha")]
    alguma_disponivel = any(r.get("disponivel") for r in fontes.values())

    # Deduplicação interna da agenda
    ids_vistos: set[str] = set()
    chaves_vistas: set[tuple[str, str, str, str]] = set()
    eventos: list[dict[str, Any]] = []
    for r in (res_stf, res_tcu, res_camara, res_senado):
        for ev in r.get("eventos") or []:
            chave_alt = (
                ev["casa"],
                ev["orgao_sigla"],
                ev["data"],
                cl.normalizar_texto(ev["assunto"])[:80],
            )
            if ev["id_evento"] in ids_vistos or chave_alt in chaves_vistas:
                continue
            ids_vistos.add(ev["id_evento"])
            chaves_vistas.add(chave_alt)
            eventos.append(ev)

    eventos.sort(key=lambda e: (e.get("data") or "9999-99-99", e.get("hora") or "99:99", e.get("bloco") or "", e.get("orgao_sigla") or ""))

    prev_ids = ids_anteriores if ids_anteriores is not None else _carregar_ids_agenda_edicao_anterior(pastas_historico, d_ini)
    for ev in eventos:
        ev["novo"] = ev["id_evento"] not in prev_ids

    fora_por_comissao = (res_camara.get("fora_por_comissao") or []) + (res_senado.get("fora_por_comissao") or [])

    return {
        "disponivel": alguma_disponivel,
        "parcial": alguma_disponivel and bool(avisos_falha),
        "data_inicio": d_ini,
        "data_fim": d_fim,
        "janela_br": janela_br,
        "avisos_falha": avisos_falha,
        "aviso_falha": " | ".join(avisos_falha),
        "eventos": eventos,
        "fora_por_comissao": fora_por_comissao,
        "por_fonte": fontes,
        "metricas": {
            "total_eventos": len(eventos),
            "novos": sum(1 for e in eventos if e.get("novo")),
            "camara": len(res_camara.get("eventos") or []),
            "senado": len(res_senado.get("eventos") or []),
            "tcu": len(res_tcu.get("eventos") or []),
            "stf": len(res_stf.get("eventos") or []),
            "fora_por_comissao": len(fora_por_comissao),
        },
    }
