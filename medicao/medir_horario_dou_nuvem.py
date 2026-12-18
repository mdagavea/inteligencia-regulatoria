"""
A-109 (versao da nuvem): mede, nos dias uteis, a que horas a edicao do dia do Diario Oficial
(secao 1) fica disponivel no INLABS e na pagina publica antiga, a partir da rede do GitHub,
que e de onde o clipping roda.

Do que se trata: o clipping sai as 08:10, mas o INLABS so garante a edicao a partir das 10h
(pagina de acesso do INLABS, conferida em 17/12/2026). A medicao mostra a hora normal de
chegada e com que frequencia e de quanto ha atraso, para decidir os tetos da A-107.

Como funciona: a cada MEDICAO_INTERVALO_S segundos (padrao 600), ate as 12:00 de Brasilia ou
ate MEDICAO_MAX_MIN minutos depois do inicio (padrao 340, para caber no limite de 6 h do
GitHub), verifica as duas fontes. Cada fonte deixa de ser consultada quando a edicao aparece.
So mede: nao grava cache do Diario Oficial, nao mexe no clipping, nao envia e-mail.

Saida: medicao/saida/medicao_horario_dou_AAAA-MM-DD.json e .csv (anexados a execucao pelo
fluxo medicao_horario_dou.yml). Sem senha, e-mail ou caminho local.
"""
import csv
import datetime
import html as html_lib
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import requests

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "radar_participativo"))
import fonte_inlabs  # noqa: E402  (so leitura: coletar_secao_inlabs)

try:
    from zoneinfo import ZoneInfo
    FUSO = ZoneInfo("America/Sao_Paulo")
except Exception:  # pragma: no cover
    FUSO = datetime.timezone(datetime.timedelta(hours=-3))

_ATE = os.environ.get("MEDICAO_ATE", "12:00") or "12:00"  # so para teste; padrao 12:00
LIMITE = datetime.time(int(_ATE.split(":")[0]), int(_ATE.split(":")[1]))
INTERVALO_S = int(os.environ.get("MEDICAO_INTERVALO_S", "600"))
MAX_MIN = int(os.environ.get("MEDICAO_MAX_MIN", "340"))
PASTA_SAIDA = Path(__file__).resolve().parent / "saida"

URL_LISTA_PDF_DOU = "https://pesquisa.in.gov.br/imprensa/core/jornalList.action"
HEADERS_PDF_DOU = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8",
}


def agora():
    return datetime.datetime.now(FUSO)


def curto(txt, limite=90):
    return " ".join(str(txt or "").replace("\\n", " ").split())[:limite]


def verificar_inlabs(data_iso):
    t0 = time.monotonic()
    try:
        res = fonte_inlabs.coletar_secao_inlabs(data_iso, "do1", timeout_login=60, timeout_download=180)
    except Exception as e:
        return False, f"erro: {type(e).__name__}: {curto(e, 60)}", None, round(time.monotonic() - t0, 1)
    dur = round(time.monotonic() - t0, 1)
    if res.get("sucesso"):
        return True, "disponivel", len(res.get("itens") or []), dur
    if res.get("credencial_ausente"):
        return False, "credencial ausente", None, dur
    return False, curto(res.get("erro") or "indisponivel"), None, dur


def verificar_leiturajornal(data):
    t0 = time.monotonic()
    url = f"https://www.in.gov.br/leiturajornal?data={data.strftime('%d-%m-%Y')}&secao=do1"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=40) as r:
            html = r.read().decode("utf-8", errors="replace")
            status = r.status
        ok = 'id="params"' in html or "id='params'" in html
        return ok, ("disponivel" if ok else f"HTTP {status}, sem dados"), None, round(time.monotonic() - t0, 1)
    except Exception as e:
        return False, f"falha: {curto(e, 60)}", None, round(time.monotonic() - t0, 1)


def _extrair_do1_da_lista_pdf(html_texto):
    """Retorna (url_pdf_do1, total_paginas_ou_None) a partir do HTML de jornalList.action, sem dependencias externas."""
    rgx_redir = re.compile(r"redirecionaSelect\(\s*['\"]([^'\"]+\.pdf[^'\"]*)['\"]\s*\)", re.I)
    for m_tr in re.finditer(r"<tr\b[^>]*>(.*?)</tr>", html_texto or "", re.S | re.I):
        bloco = m_tr.group(1)
        m_url = rgx_redir.search(bloco)
        if not m_url:
            continue
        url_raw = html_lib.unescape(m_url.group(1).strip())
        url_l = url_raw.lower()
        if "_do1.pdf" in url_l or ("/secao1/" in url_l and "extra" not in url_l and "_do1e" not in url_l):
            url_abs = urllib.parse.urljoin(URL_LISTA_PDF_DOU, url_raw)
            txt = re.sub(r"<[^>]+>", " ", bloco)
            txt = " ".join(txt.split())
            paginas = None
            m_pag = re.search(r"(\d{1,5})\s*p[áa]gina", txt, re.I)
            if m_pag:
                paginas = int(m_pag.group(1))
            else:
                cels = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td\b[^>]*>(.*?)</td>", bloco, re.S | re.I)]
                for cel in reversed(cels):
                    if re.fullmatch(r"\d{1,5}", cel) and int(cel) > 0:
                        paginas = int(cel)
                        break
            return url_abs, paginas
    # Fallback fora de <tr>
    for m_url in rgx_redir.finditer(html_texto or ""):
        url_raw = html_lib.unescape(m_url.group(1).strip())
        url_l = url_raw.lower()
        if "_do1.pdf" in url_l or ("/secao1/" in url_l and "extra" not in url_l and "_do1e" not in url_l):
            return urllib.parse.urljoin(URL_LISTA_PDF_DOU, url_raw), None
    return None, None


def verificar_pdf(data):
    """Verifica na lista do dia se a Secao 1 (do1) aparece, quantas paginas tem e se o link comeca por %PDF (sem baixar o PDF)."""
    t0 = time.monotonic()
    params = {
        "edicao.dtInicio": data.strftime("%d/%m"),
        "edicao.ano": data.strftime("%Y"),
        "edicao.dtFim": data.strftime("%d/%m"),
        "d-7825134-p": "1",
    }
    try:
        resp_lista = requests.get(URL_LISTA_PDF_DOU, params=params, headers=HEADERS_PDF_DOU, timeout=30)
    except Exception as e:
        return False, f"falha_lista: {curto(e, 60)}", None, round(time.monotonic() - t0, 1)

    if resp_lista.status_code != 200:
        return False, f"lista HTTP {resp_lista.status_code}", None, round(time.monotonic() - t0, 1)

    url_pdf, paginas = _extrair_do1_da_lista_pdf(resp_lista.text)
    if not url_pdf:
        return False, "edicao_ausente na lista", None, round(time.monotonic() - t0, 1)

    # Le apenas os primeiros bytes do link do PDF para confirmar assinatura %PDF (sem baixar o arquivo inteiro)
    headers_probe = dict(HEADERS_PDF_DOU)
    headers_probe["Range"] = "bytes=0-15"
    try:
        with requests.get(url_pdf, headers=headers_probe, timeout=30, stream=True) as resp_pdf:
            status_pdf = resp_pdf.status_code
            primeiros = b""
            if status_pdf in (200, 206):
                for bloco in resp_pdf.iter_content(chunk_size=16):
                    if bloco:
                        primeiros += bloco
                        if len(primeiros) >= 16:
                            break
    except Exception as e:
        return False, f"lista ok ({paginas or '?'} pags), falha_probe: {curto(e, 45)}", None, round(time.monotonic() - t0, 1)

    dur = round(time.monotonic() - t0, 1)
    eh_pdf = status_pdf in (200, 206) and primeiros.lstrip().startswith(b"%PDF")
    pag_txt = f"{paginas} pags" if paginas is not None else "pags n/d"
    if eh_pdf:
        return True, f"disponivel ({pag_txt}, %PDF HTTP {status_pdf})", None, dur
    return False, f"lista ok ({pag_txt}), pdf HTTP {status_pdf} nao_%PDF", None, dur


def _obter_fontes_solicitadas():
    bruto = os.environ.get("MEDICAO_FONTES", "inlabs,leiturajornal,pdf") or "inlabs,leiturajornal,pdf"
    validas = ("inlabs", "leiturajornal", "pdf")
    pedidas = [p.strip().lower() for p in bruto.split(",") if p.strip().lower() in validas]
    return list(dict.fromkeys(pedidas)) or list(validas)


def gravar(registro):
    PASTA_SAIDA.mkdir(parents=True, exist_ok=True)
    base = PASTA_SAIDA / f"medicao_horario_dou_{registro['data']}"
    tmp = base.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(registro, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, base.with_suffix(".json"))
    with base.with_suffix(".csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["data", "hora", "fonte", "situacao", "atos", "duracao_s"])
        for v in registro["verificacoes"]:
            w.writerow([registro["data"], v["hora"], v["fonte"], v["situacao"], v["atos"] if v["atos"] is not None else "", v["duracao_s"]])


def main():
    inicio = agora()
    data = inicio.date()
    fontes_pedidas = _obter_fontes_solicitadas()
    registro = {
        "acao": "A-109",
        "ambiente": "nuvem" if os.environ.get("GITHUB_ACTIONS", "").lower() == "true" else "local",
        "data": data.isoformat(),
        "dia_da_semana": ["seg", "ter", "qua", "qui", "sex", "sab", "dom"][data.weekday()],
        "inicio": inicio.isoformat(timespec="seconds"),
        "fim": None,
        "intervalo_s": INTERVALO_S,
        "hora_limite": f"{LIMITE:%H:%M}",
        "fontes_solicitadas": fontes_pedidas,
        "primeira_hora": {nome: None for nome in fontes_pedidas},
        "verificacoes": [],
        "observacao": None,
    }
    if inicio.time() >= LIMITE:
        registro["observacao"] = f"execucao iniciada depois das {LIMITE:%H:%M}; sem medicao"
        registro["fim"] = inicio.isoformat(timespec="seconds")
        gravar(registro)
        print(f"[A-109] {registro['observacao']}", flush=True)
        return
    prazo = inicio + datetime.timedelta(minutes=MAX_MIN)
    todas_fontes = {
        "inlabs": lambda: verificar_inlabs(data.isoformat()),
        "leiturajornal": lambda: verificar_leiturajornal(data),
        "pdf": lambda: verificar_pdf(data),
    }
    fontes = {nome: todas_fontes[nome] for nome in fontes_pedidas}
    while True:
        momento = agora()
        hora = momento.strftime("%H:%M")
        for nome, funcao in fontes.items():
            if registro["primeira_hora"][nome]:
                continue
            ok, situacao, atos, dur = funcao()
            registro["verificacoes"].append({"hora": hora, "fonte": nome, "situacao": situacao, "atos": atos, "duracao_s": dur})
            if ok:
                registro["primeira_hora"][nome] = hora
            print(f"[A-109] {hora} {nome}: {situacao}" + (f" ({atos} atos)" if atos is not None else "") + f" [{dur}s]", flush=True)
        gravar(registro)
        momento = agora()
        if all(registro["primeira_hora"].values()) or momento.time() >= LIMITE or momento >= prazo:
            break
        time.sleep(INTERVALO_S)
    fim = agora()
    registro["fim"] = fim.isoformat(timespec="seconds")
    if not all(registro["primeira_hora"].values()):
        corte = f"{LIMITE:%H:%M}" if fim.time() >= LIMITE else f"limite de {MAX_MIN} min"
        registro["observacao"] = f"medicao encerrada por {corte}"
    gravar(registro)
    print(f"[A-109] fim {fim:%H:%M}; primeira hora: {registro['primeira_hora']}", flush=True)


if __name__ == "__main__":
    main()
