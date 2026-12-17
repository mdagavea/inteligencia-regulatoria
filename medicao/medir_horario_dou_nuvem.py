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
import json
import os
import sys
import time
import urllib.request
from pathlib import Path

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
    registro = {
        "acao": "A-109",
        "ambiente": "nuvem" if os.environ.get("GITHUB_ACTIONS", "").lower() == "true" else "local",
        "data": data.isoformat(),
        "dia_da_semana": ["seg", "ter", "qua", "qui", "sex", "sab", "dom"][data.weekday()],
        "inicio": inicio.isoformat(timespec="seconds"),
        "fim": None,
        "intervalo_s": INTERVALO_S,
        "hora_limite": f"{LIMITE:%H:%M}",
        "primeira_hora": {"inlabs": None, "leiturajornal": None},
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
    fontes = {
        "inlabs": lambda: verificar_inlabs(data.isoformat()),
        "leiturajornal": lambda: verificar_leiturajornal(data),
    }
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
