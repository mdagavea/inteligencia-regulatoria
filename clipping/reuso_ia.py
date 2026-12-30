"""
Reaproveita, no mesmo dia, as decisões da IA já pagas pelo clipping (A-123).
Guarda por notícia (fonte + título + resumo enviado) se foi selecionada, com o texto da IA, ou descartada, com o motivo.
Em rodada repetida, só as notícias novas vão à IA. Vale apenas para o mesmo dia, a mesma instrução e os mesmos modelos.
Qualquer defeito aqui devolve o caminho normal: todas as notícias vão à IA.
Para desligar: variável de ambiente CLIPPING_REFAZER_IA=true.
"""
import copy
import hashlib
import json
import os
from datetime import date
from pathlib import Path

PASTA = Path(__file__).parent / "reuso_ia"
VERTICAIS = ("infra", "estatais", "internacional", "energia", "seguros", "carbono", "divida", "politica", "economia", "tech")
MAX_DESTAQUES = 4
SO_SE_IRMA_SUMIU = "duplicada_mesmo_dia"


def _arquivo() -> Path:
    return PASTA / f"decisoes_{date.today().isoformat()}.json"


def desligado() -> bool:
    return os.getenv("CLIPPING_REFAZER_IA", "").strip().lower() in ("1", "true", "sim")


def assinatura(instrucao: str, modelos: list, temperatura: float) -> str:
    return hashlib.sha256(json.dumps([instrucao, modelos, temperatura], ensure_ascii=False).encode("utf-8")).hexdigest()


def chave(n: dict) -> str:
    base = [(n.get("source") or "").strip().lower(), " ".join((n.get("title") or "").lower().split()), (n.get("summary") or "")[:280],
            sorted(n.get("empresa_candidatas") or [])]
    return hashlib.sha256(json.dumps(base, ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


def carregar(assin: str) -> dict:
    """Decisões de hoje, ou vazio (sem arquivo, arquivo estragado, outra instrução ou desligado)."""
    if desligado():
        return {}
    try:
        d = json.loads(_arquivo().read_text(encoding="utf-8"))
        ok = d.get("data") == date.today().isoformat() and d.get("assinatura") == assin and isinstance(d.get("decisoes"), dict)
        return d["decisoes"] if ok else {}
    except Exception:
        return {}


def separar(noticias: list, decisoes: dict) -> tuple:
    """Devolve (IDs a enviar, resposta já paga no formato da IA). IDs são as posições no lote de hoje, a partir de 1."""
    pago = {"descartados": []}
    chaves = [chave(n) for n in noticias]
    # Se uma notícia selecionada antes não veio nesta coleta, as "duplicadas" voltam à IA: uma delas pode ser a única que restou do fato.
    sumiu = any("item" in d and k not in chaves for k, d in decisoes.items())
    enviar, usadas = [], set()
    for i, k in enumerate(chaves, 1):
        d = decisoes.get(k)
        if d is None or (sumiu and d.get("motivo") == SO_SE_IRMA_SUMIU):
            enviar.append(i)
        elif "item" in d and k not in usadas:
            usadas.add(k)
            pago.setdefault(d["vertical"], []).append({**copy.deepcopy(d["item"]), "id": i})
        else:
            pago["descartados"].append({"id": i, "motivo": d.get("motivo") or SO_SE_IRMA_SUMIU})
    return enviar, pago


def bloco_ja_selecionadas(pago: dict) -> str:
    linhas = [f"- {it.get('titulo', '')}" for v in VERTICAIS for it in pago.get(v, [])]
    if not linhas:
        return ""
    return ("\n\nFATOS JÁ SELECIONADOS PARA A EDIÇÃO DE HOJE (não selecione de novo o mesmo fato; use o motivo \"duplicada_mesmo_dia\"):\n"
            + "\n".join(linhas))


def juntar(pago: dict, novo: dict, enviados: list, extrair_id) -> dict:
    """Soma a resposta nova à já paga. IDs fora do que foi enviado são ignorados; no máximo 4 destaques por vertical."""
    validos = set(enviados)
    saida = copy.deepcopy(pago)
    for v in VERTICAIS:
        lista = saida.setdefault(v, [])
        for it in novo.get(v) or []:
            if isinstance(it, dict) and extrair_id(it.get("id")) in validos:
                lista.append(it)
        destaques = 0
        for it in lista:
            if it.get("camada") == "destaque":
                destaques += 1
                if destaques > MAX_DESTAQUES:
                    it["camada"] = "complementar"
        lista.sort(key=lambda it: it.get("camada") != "destaque")
    for e in novo.get("descartados") or []:
        if isinstance(e, dict) and extrair_id(e.get("id")) in validos:
            saida["descartados"].append(e)
    return saida


def guardar(noticias: list, resposta: dict, assin: str, anteriores: dict, extrair_id, id_confere) -> None:
    """Grava as decisões logo após a resposta. Notícia sem resposta da IA não é guardada e volta a ser enviada."""
    try:
        dec = dict(anteriores)
        for e in resposta.get("descartados") or []:
            i = extrair_id(e.get("id")) if isinstance(e, dict) else None
            if i and 1 <= i <= len(noticias):
                dec[chave(noticias[i - 1])] = {"motivo": str(e.get("motivo") or "")}
        for v in VERTICAIS:
            for it in resposta.get(v) or []:
                i = extrair_id(it.get("id")) if isinstance(it, dict) else None
                # Só guarda quando o número informado pela IA aponta mesmo para a notícia
                if i and 1 <= i <= len(noticias) and id_confere(it, noticias) is noticias[i - 1]:
                    dec[chave(noticias[i - 1])] = {"vertical": v, "item": it}
        PASTA.mkdir(parents=True, exist_ok=True)
        tmp = _arquivo().with_suffix(".tmp")
        tmp.write_text(json.dumps({"data": date.today().isoformat(), "assinatura": assin, "decisoes": dec}, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, _arquivo())
    except Exception as e:
        print(f"   [Reuso IA] Decisões não guardadas ({type(e).__name__}); a edição segue normalmente.")
