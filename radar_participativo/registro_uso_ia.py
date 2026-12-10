"""
registro_uso_ia.py — Medição neutra de tokens das chamadas à API do Gemini (A-084).

Regras:
  - Extrai de response.usage_metadata apenas contagens oficiais (campo ausente -> None/null, nunca estimado).
  - Nunca grava texto de prompt, resposta, chave de API, caminho local ou valores em reais.
  - Falha no registro nunca derruba a curadoria.
  - No PC (rotinas do radar): acrescenta linha JSON em radar_participativo/uso_ia/uso_ia_AAAA-MM.jsonl.
  - Na nuvem (e diagnóstico do clipping): fornece payload para a chave "uso_ia" do diagnostico_AAAA-MM-DD.json.
"""

import json
import os
import re
from datetime import datetime
from pathlib import Path

PASTA_RADAR = Path(__file__).parent.resolve()
PASTA_USO_IA = PASTA_RADAR / "uso_ia"

CAMPOS_TOKENS = (
    "prompt_token_count",
    "candidates_token_count",
    "thoughts_token_count",
    "cached_content_token_count",
    "total_token_count",
)

ROTINAS_JSONL_PC = frozenset({"participativo_pc", "estruturacao", "sfn"})

_REGISTROS_EXECUCAO: list[dict] = []


def eh_github_actions() -> bool:
    return os.getenv("GITHUB_ACTIONS", "").lower() == "true"


def rotina_participativo() -> str:
    return "participativo_nuvem" if eh_github_actions() else "participativo_pc"


def limpar_registros() -> None:
    _REGISTROS_EXECUCAO.clear()


def obter_registros() -> list[dict]:
    return [dict(r) for r in _REGISTROS_EXECUCAO]


def _extrair_int_ou_none(meta, campo: str):
    if meta is None:
        return None
    if isinstance(meta, dict):
        val = meta.get(campo)
    else:
        val = getattr(meta, campo, None)
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _extrair_codigo_erro(exc: Exception) -> str:
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code is not None:
        return str(code)
    msg = str(exc)
    m = re.search(r"\b(400|401|402|403|404|408|429|500|502|503|504)\b", msg)
    if m:
        return m.group(1)
    if isinstance(exc, TimeoutError) or "timeout" in msg.lower() or "deadline" in msg.lower():
        return "timeout"
    return type(exc).__name__


def registrar_uso(
    rotina: str,
    modelo: str,
    tentativa: int,
    resposta_ou_erro,
    n_itens: int,
    tamanho_prompt_chars: int,
) -> dict | None:
    """Registra uma chamada (sucesso ou erro) à API do Gemini sem gravar conteúdo nem derrubar a curadoria."""
    try:
        em_nuvem = eh_github_actions()
        agora = datetime.now()
        eh_erro = isinstance(resposta_ou_erro, BaseException)

        if eh_erro:
            status = "erro"
            codigo_erro = _extrair_codigo_erro(resposta_ou_erro)
            tokens = {c: None for c in CAMPOS_TOKENS}
        else:
            status = "ok"
            codigo_erro = None
            meta = getattr(resposta_ou_erro, "usage_metadata", None)
            if meta is None and isinstance(resposta_ou_erro, dict):
                meta = resposta_ou_erro.get("usage_metadata")
            tokens = {c: _extrair_int_ou_none(meta, c) for c in CAMPOS_TOKENS}

        registro = {
            "timestamp": agora.strftime("%Y-%m-%dT%H:%M:%S"),
            "ambiente": "nuvem" if em_nuvem else "pc",
            "rotina": str(rotina),
            "modelo": str(modelo) if modelo is not None else None,
            "tentativa": int(tentativa) if tentativa is not None else None,
            "status": status,
            "erro": codigo_erro,
            "n_itens": int(n_itens) if n_itens is not None else None,
            "tamanho_prompt_chars": int(tamanho_prompt_chars) if tamanho_prompt_chars is not None else None,
            **tokens,
        }
        _REGISTROS_EXECUCAO.append(registro)

        if not em_nuvem and registro["rotina"] in ROTINAS_JSONL_PC:
            PASTA_USO_IA.mkdir(parents=True, exist_ok=True)
            arq_jsonl = PASTA_USO_IA / f"uso_ia_{agora.strftime('%Y-%m')}.jsonl"
            linha = json.dumps(registro, ensure_ascii=False) + "\n"
            with arq_jsonl.open("a", encoding="utf-8", newline="\n") as f:
                f.write(linha)

        return registro
    except Exception:
        return None


def calcular_totais_por_rotina(registros: list[dict] | None = None) -> dict:
    fonte = _REGISTROS_EXECUCAO if registros is None else registros
    totais: dict[str, dict] = {}
    for r in fonte:
        rot = r.get("rotina") or "desconhecida"
        if rot not in totais:
            totais[rot] = {
                "chamadas": 0,
                "chamadas_ok": 0,
                "chamadas_erro": 0,
                **{c: None for c in CAMPOS_TOKENS},
            }
        acc = totais[rot]
        acc["chamadas"] += 1
        if r.get("status") == "ok":
            acc["chamadas_ok"] += 1
        else:
            acc["chamadas_erro"] += 1
        for c in CAMPOS_TOKENS:
            val = r.get(c)
            if val is not None:
                acc[c] = (acc[c] or 0) + int(val)
    return totais


def obter_payload_diagnostico() -> dict:
    registros = obter_registros()
    return {
        "registros": registros,
        "totais_por_rotina": calcular_totais_por_rotina(registros),
    }


def anexar_uso_ia_no_diagnostico(caminho_diag: Path) -> bool:
    """Atualiza a chave 'uso_ia' em diagnostico_AAAA-MM-DD.json (se o arquivo existir)."""
    try:
        arq = Path(caminho_diag)
        if not arq.is_file():
            return False
        dados = json.loads(arq.read_text(encoding="utf-8"))
        dados["uso_ia"] = obter_payload_diagnostico()
        arq.write_bytes((json.dumps(dados, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        return True
    except Exception:
        return False


def _fmt_tok(val) -> str:
    return "null" if val is None else str(val)


def imprimir_resumo_uso_ia(rotinas: list[str] | None = None) -> list[str]:
    """Imprime uma linha [USO IA] por rotina registrada na execução."""
    linhas = []
    try:
        totais = calcular_totais_por_rotina()
        chaves = list(totais.keys()) if rotinas is None else [r for r in rotinas if r in totais]
        for rot in chaves:
            t = totais[rot]
            linha = (
                f"[USO IA] {rot}: {t['chamadas']} chamadas, "
                f"entrada {_fmt_tok(t['prompt_token_count'])}, "
                f"saída {_fmt_tok(t['candidates_token_count'])}, "
                f"raciocínio {_fmt_tok(t['thoughts_token_count'])}, "
                f"cache {_fmt_tok(t['cached_content_token_count'])}"
            )
            print(linha)
            linhas.append(linha)
    except Exception:
        pass
    return linhas
