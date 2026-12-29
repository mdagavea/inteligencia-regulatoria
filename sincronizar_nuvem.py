"""
Utilitário de Sincronização Bidirecional com a Nuvem (GitHub REST API via `gh api`)
Permite fazer PUSH (subir códigos e memórias para a nuvem), PULL (baixar atualizações da nuvem),
STATUS (simular sem gravar nada) e INICIALIZAR (registrar estado base seguro)
sem depender do executável `git.exe` instalado localmente.

Proteção A-082 (10/12/2026):
  - Compara local (L), nuvem (N) e última sincronização (B, em `.estado_sincronizacao.json`)
    usando o SHA de blob do Git sobre os bytes exatos do arquivo.
  - Pull nunca sobrescreve mudança local não enviada nem conflito (salva N em `_conflitos_sincronizacao/`).
  - Push envia apenas arquivos alterados e aborta se algum deles mudou na nuvem desde B.

Uso:
  python3.12 sincronizar_nuvem.py push ["Mensagem de commit"] [arq1 arq2 ...]
  python3.12 sincronizar_nuvem.py pull
  python3.12 sincronizar_nuvem.py status
  python3.12 sincronizar_nuvem.py inicializar
"""

import base64
import hashlib
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

REPO = "mdagavea/inteligencia-regulatoria"
BRANCH = "main"
RAIZ_LOCAL = Path(__file__).parent.resolve()
ARQUIVO_ESTADO = ".estado_sincronizacao.json"
PASTA_CONFLITOS = "_conflitos_sincronizacao"

# Lista explícita de arquivos do projeto que devem ser sincronizados com o GitHub
ARQUIVOS_SINCRONIZADOS = [
    ".gitignore",
    "CLAUDE.md",
    "GEMINI.md",
    "requirements.txt",
    "parametros_ia.json",
    "sincronizar_nuvem.py",
    ".github/copilot-instructions.md",
    ".github/workflows/disparo_email.yml",
    ".github/workflows/clipping_diario_nuvem.yml",
    "clipping/coletor.py",
    "clipping/coletor_legislativo.py",
    "clipping/coletor_agenda.py",
    "clipping/curador.py",
    "clipping/renderizador.py",
    "clipping/gerar_clipping.py",
    "clipping/termos_legislativo.json",
    "clipping/executar_clipping.bat",
    "clipping/executar_automatico.bat",
    "clipping/INSTRUCOES.md",
    "clipping/MEMORIA_PROJETO.md",
    "clipping/HISTORICO_PROJETO.md",
    "clipping/2026-11-05_Passagem_Envio_Email_Clipping_para_Gemini.md",
    "clipping/termos_filtro.json",
    "clipping/termos_estatais.json",  # A-076 (decisoes 57 e 64): lista das estatais lida pelo coletor
    "clipping/empresas_monitoradas.csv",  # A-080 (decisoes 64, 67 e 105): lista enxuta de empresas da vertical infra
    "radar_participativo/coletor_participativo.py",
    "radar_participativo/coletor_estruturacao_leiloes.py",
    "radar_participativo/coletor_sfn.py",
    "radar_participativo/curador_participativo.py",
    "radar_participativo/renderizador_participativo.py",
    "radar_participativo/publicador_web.py",
    "radar_participativo/gerar_radar.py",
    "radar_participativo/executar_radar.bat",
    "radar_participativo/termos_filtro.json",
    "radar_participativo/historico_processos.json",
    "radar_participativo/INSTRUCOES.md",
    "radar_participativo/MEMORIA_PROJETO.md",
    "radar_participativo/REGRAS_ABA_ESTRUTURACAO.md",
    "radar_participativo/REGRAS_ABA_LEILOES.md",
    "radar_participativo/termos_selos_estruturacao.json",
    "radar_participativo/coletor_tcu.py",
    "radar_participativo/coletor_dou.py",
    "radar_participativo/parametros_consultas_dou3.json",
    "radar_participativo/validador_radar.py",
    "radar_participativo/validador_publicacao.py",
    "radar_participativo/registro_uso_ia.py",
    "radar_participativo/testar_trava.py",
    "radar_participativo/HISTORICO_PROJETO.md",
    "radar_participativo/2026-10-28_Ajustes_Aba_Estruturacao_para_Gemini.md",
    "radar_participativo/2026-10-29_Passagem_Aba_SFN_e_Agencias_para_Gemini.md",
]


def gh_api(method: str, endpoint: str, payload: dict = None):
    cmd = ["gh", "api", "-X", method, endpoint]
    if payload is not None:
        cmd.extend(["--input", "-"])
        p = subprocess.run(cmd, input=json.dumps(payload).encode("utf-8"), capture_output=True)
    else:
        p = subprocess.run(cmd, capture_output=True)
    out = p.stdout.decode("utf-8", errors="replace")
    err = p.stderr.decode("utf-8", errors="replace")
    return p.returncode, out, err


def calcular_sha_blob(dados: bytes) -> str:
    """Calcula o SHA-1 de blob do Git sobre os bytes exatos (preserva CRLF vs LF)."""
    cabecalho = b"blob " + str(len(dados)).encode("ascii") + b"\0"
    return hashlib.sha1(cabecalho + dados).hexdigest()


def obter_sha_local(rel_path: str) -> str | None:
    arq = RAIZ_LOCAL / rel_path
    if not arq.is_file():
        return None
    return calcular_sha_blob(arq.read_bytes())


def deve_sincronizar_no_pull(path: str) -> bool:
    return (
        path in ARQUIVOS_SINCRONIZADOS
        or path.startswith("historico/")
        or path in ("clipping.html", "radar.html", "clipping/dados_legislativo/monitor_legislativo.json")
    )


def _caminho_estado() -> Path:
    return RAIZ_LOCAL / ARQUIVO_ESTADO


def carregar_estado() -> dict:
    arq = _caminho_estado()
    if not arq.is_file():
        return {"versao": 1, "arquivos": {}}
    dados = json.loads(arq.read_text(encoding="utf-8"))
    if "arquivos" not in dados or not isinstance(dados["arquivos"], dict):
        return {"versao": 1, "arquivos": {}}
    return dados


def salvar_estado(estado: dict) -> None:
    arq = _caminho_estado()
    conteudo = json.dumps(estado, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    arq.write_bytes(conteudo.encode("utf-8"))


def _sha_base(estado: dict, path: str) -> str | None:
    info = estado.get("arquivos", {}).get(path)
    if isinstance(info, dict):
        return info.get("sha")
    if isinstance(info, str):
        return info
    return None


def _registrar_base(estado: dict, path: str, sha: str, agora_iso: str) -> None:
    estado.setdefault("arquivos", {})[path] = {"sha": sha, "data": agora_iso}


def _obter_arvore_remota(ref: str = BRANCH) -> dict[str, str]:
    code, out, err = gh_api("GET", f"repos/{REPO}/git/trees/{ref}?recursive=1")
    if code != 0:
        raise RuntimeError(f"Falha ao listar árvore remota ({ref}): {err}")
    tree = json.loads(out).get("tree", [])
    return {
        item["path"]: item["sha"]
        for item in tree
        if item.get("type") == "blob" and "path" in item and "sha" in item
    }


def _baixar_blob(sha: str) -> bytes:
    code_b, out_b, err_b = gh_api("GET", f"repos/{REPO}/git/blobs/{sha}")
    if code_b != 0:
        raise RuntimeError(f"Falha ao baixar blob {sha}: {err_b}")
    blob_data = json.loads(out_b)
    return base64.b64decode(blob_data.get("content", ""))


def classificar_pull(sha_l: str | None, sha_n: str, sha_b: str | None) -> str:
    """Classifica um arquivo remoto para o pull comparando L, N e B."""
    if sha_l is None:
        return "novo"
    if sha_l == sha_n:
        return "igual"
    if sha_b is not None and sha_l == sha_b and sha_n != sha_b:
        return "atualizar"
    if sha_b is not None and sha_l != sha_b and sha_n == sha_b:
        return "pendente_local"
    return "conflito"


def classificar_push(sha_l: str | None, sha_n: str | None, sha_b: str | None) -> str:
    """Classifica um arquivo local para o push comparando L, N e B."""
    if sha_l is None:
        return "ausente_local"
    if sha_l == sha_n:
        return "igual"
    if sha_n is not None and sha_n != sha_b:
        return "conflito"
    return "enviar"


def _formatar_lista(itens: list[str]) -> str:
    return ", ".join(itens) if itens else "nenhum"


def inicializar_estado() -> dict:
    """Cria .estado_sincronizacao.json gravando B = N apenas para arquivos onde L == N."""
    print(f"[INICIALIZAR] Consultando árvore remota de {REPO} ({BRANCH})...")
    arvore = _obter_arvore_remota(BRANCH)
    agora_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")

    estado = {"versao": 1, "arquivos": {}}
    registrados = []
    sem_base = []

    for path in sorted(arvore):
        if not deve_sincronizar_no_pull(path):
            continue
        sha_n = arvore[path]
        sha_l = obter_sha_local(path)
        if sha_l is not None and sha_l == sha_n:
            _registrar_base(estado, path, sha_n, agora_iso)
            registrados.append(path)
        else:
            sem_base.append(path)

    salvar_estado(estado)
    print(
        f"[INICIALIZAR] Estado gravado em {ARQUIVO_ESTADO}: "
        f"{len(registrados)} arquivos com B=N, {len(sem_base)} sem B (divergentes ou ausentes)."
    )
    return {"registrados": registrados, "sem_base": sem_base}


def status_sincronizacao() -> dict:
    """Lista, sem gravar nada, o que o pull e o push fariam."""
    print(f"[STATUS] Consultando {REPO} ({BRANCH}) sem alterar arquivos locais...")
    arvore = _obter_arvore_remota(BRANCH)
    estado_existe = _caminho_estado().is_file()
    estado = carregar_estado()

    pull_atualizar = []
    pull_pendentes = []
    pull_conflitos = []
    pull_iguais = []

    for path in sorted(arvore):
        if not deve_sincronizar_no_pull(path):
            continue
        sha_n = arvore[path]
        sha_l = obter_sha_local(path)
        sha_b = _sha_base(estado, path)
        cat = classificar_pull(sha_l, sha_n, sha_b)
        if cat in ("novo", "atualizar"):
            pull_atualizar.append(path)
        elif cat == "pendente_local":
            pull_pendentes.append(path)
        elif cat == "conflito":
            pull_conflitos.append(path)
        else:
            pull_iguais.append(path)

    push_enviar = []
    push_conflitos = []
    push_iguais = []

    for rel_path in ARQUIVOS_SINCRONIZADOS:
        path = rel_path.replace("\\", "/")
        sha_l = obter_sha_local(path)
        sha_n = arvore.get(path)
        sha_b = _sha_base(estado, path)
        cat = classificar_push(sha_l, sha_n, sha_b)
        if cat == "enviar":
            push_enviar.append(path)
        elif cat == "conflito":
            push_conflitos.append(path)
        elif cat == "igual":
            push_iguais.append(path)

    if not estado_existe:
        print(f"[AVISO] {ARQUIVO_ESTADO} ainda não existe (sem base B; diferenças aparecem como conflito).")

    print(f"[STATUS PULL] {len(pull_atualizar)} atualizações, {len(pull_pendentes)} pendentes locais, {len(pull_conflitos)} conflitos, {len(pull_iguais)} iguais.")
    for p in pull_atualizar:
        print(f"  [ATUALIZAR] {p}")
    for p in pull_pendentes:
        print(f"  [PENDENTE LOCAL] {p}")
    for p in pull_conflitos:
        print(f"  [CONFLITO] {p}")

    print(f"[STATUS PUSH] {len(push_enviar)} prontos para enviar, {len(push_conflitos)} bloqueados por conflito, {len(push_iguais)} iguais.")
    for p in push_enviar:
        print(f"  [ENVIAR] {p}")
    for p in push_conflitos:
        print(f"  [CONFLITO PUSH] {p}")

    return {
        "estado_existe": estado_existe,
        "pull": {
            "atualizar": pull_atualizar,
            "pendentes_locais": pull_pendentes,
            "conflitos": pull_conflitos,
            "iguais": pull_iguais,
        },
        "push": {
            "enviar": push_enviar,
            "conflitos": push_conflitos,
            "iguais": push_iguais,
        },
    }


def pull_da_nuvem() -> dict:
    print(f"[PULL] Verificando arquivos atualizados de {REPO} ({BRANCH})...")
    arvore = _obter_arvore_remota(BRANCH)
    estado = carregar_estado()
    agora = datetime.now()
    agora_iso = agora.strftime("%Y-%m-%dT%H:%M:%S")
    hoje_iso = agora.strftime("%Y-%m-%d")

    atualizados = []
    pendentes_locais = []
    conflitos = []

    for path in sorted(arvore):
        if not deve_sincronizar_no_pull(path):
            continue
        sha_n = arvore[path]
        sha_l = obter_sha_local(path)
        sha_b = _sha_base(estado, path)
        cat = classificar_pull(sha_l, sha_n, sha_b)

        if cat == "igual":
            _registrar_base(estado, path, sha_n, agora_iso)
        elif cat in ("novo", "atualizar"):
            raw_bytes = _baixar_blob(sha_n)
            destino = RAIZ_LOCAL / path
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_bytes(raw_bytes)
            if path.startswith("historico/"):
                esp = RAIZ_LOCAL / "clipping" / path
                esp.parent.mkdir(parents=True, exist_ok=True)
                esp.write_bytes(raw_bytes)
            _registrar_base(estado, path, sha_n, agora_iso)
            atualizados.append(path)
        elif cat == "pendente_local":
            print(f"[PENDENTE LOCAL] {path}")
            pendentes_locais.append(path)
        else:  # conflito
            raw_bytes = _baixar_blob(sha_n)
            arq_conf = RAIZ_LOCAL / PASTA_CONFLITOS / hoje_iso / path
            arq_conf.parent.mkdir(parents=True, exist_ok=True)
            arq_conf.write_bytes(raw_bytes)
            print(f"[CONFLITO] {path} (nuvem salva em {PASTA_CONFLITOS}/{hoje_iso}/{path})")
            conflitos.append(path)

    salvar_estado(estado)
    print(
        f"[RESUMO] {len(atualizados)} atualizados, "
        f"{len(pendentes_locais)} pendentes locais ({_formatar_lista(pendentes_locais)}), "
        f"{len(conflitos)} conflitos ({_formatar_lista(conflitos)})"
    )
    return {
        "atualizados": atualizados,
        "pendentes_locais": pendentes_locais,
        "conflitos": conflitos,
    }


def push_para_nuvem(
    mensagem: str = "Sincroniza codigo-fonte e documentacao multi-agente com a nuvem",
    arquivos: list[str] | None = None,
) -> dict:
    print(f"[PUSH] Conectando ao repositório {REPO} ({BRANCH})...")
    code, out, err = gh_api("GET", f"repos/{REPO}/git/ref/heads/{BRANCH}")
    if code != 0:
        raise RuntimeError(f"Não foi possível obter a referência da branch {BRANCH}: {err}")
    commit_sha_atual = json.loads(out)["object"]["sha"]

    code, out, err = gh_api("GET", f"repos/{REPO}/git/commits/{commit_sha_atual}")
    if code != 0:
        raise RuntimeError(f"Não foi possível obter o commit base: {err}")
    base_tree_sha = json.loads(out)["tree"]["sha"]

    arvore = _obter_arvore_remota(base_tree_sha)
    estado = carregar_estado()

    lista_alvo = [a.replace("\\", "/") for a in arquivos] if arquivos else list(ARQUIVOS_SINCRONIZADOS)

    candidatos = []
    conflitos = []
    for path in lista_alvo:
        sha_l = obter_sha_local(path)
        sha_n = arvore.get(path)
        sha_b = _sha_base(estado, path)
        cat = classificar_push(sha_l, sha_n, sha_b)
        if cat == "conflito":
            conflitos.append(path)
        elif cat == "enviar":
            candidatos.append((path, sha_l))

    if conflitos:
        for path in conflitos:
            print(f"[CONFLITO] {path} (mudou na nuvem desde a última sincronização ou sem base B)")
        print(f"[ABORTADO] Push cancelado: {len(conflitos)} conflito(s) detectado(s). Nada foi enviado.")
        return {"ok": False, "conflitos": conflitos, "enviados": [], "commit": None}

    if not candidatos:
        print("[OK] Nenhuma alteração pendente — a nuvem já está 100% idêntica aos arquivos locais.")
        return {"ok": True, "conflitos": [], "enviados": [], "commit": None}

    tree_items = []
    enviados = []
    for path, _ in candidatos:
        raw_bytes = (RAIZ_LOCAL / path).read_bytes()
        conteudo = raw_bytes.decode("utf-8")
        tree_items.append({
            "path": path,
            "mode": "100644",
            "type": "blob",
            "content": conteudo,
        })
        enviados.append(path)

    print(f"[PUSH] Criando árvore Git na nuvem com {len(tree_items)} arquivo(s) alterado(s)...")
    code, out, err = gh_api("POST", f"repos/{REPO}/git/trees", {
        "base_tree": base_tree_sha,
        "tree": tree_items,
    })
    if code != 0:
        raise RuntimeError(f"Falha ao criar árvore Git: {err}")
    new_tree_sha = json.loads(out)["sha"]

    if new_tree_sha == base_tree_sha:
        print("[OK] Nenhuma alteração pendente — árvore resultante idêntica à base.")
        return {"ok": True, "conflitos": [], "enviados": [], "commit": None}

    code, out, err = gh_api("POST", f"repos/{REPO}/git/commits", {
        "message": mensagem,
        "tree": new_tree_sha,
        "parents": [commit_sha_atual],
    })
    if code != 0:
        raise RuntimeError(f"Falha ao criar commit na nuvem: {err}")
    new_commit_sha = json.loads(out)["sha"]

    code, out, err = gh_api("PATCH", f"repos/{REPO}/git/refs/heads/{BRANCH}", {
        "sha": new_commit_sha,
        "force": False,
    })
    if code != 0:
        raise RuntimeError(f"Falha ao atualizar branch {BRANCH}: {err}")

    agora_iso = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    for path, sha_l in candidatos:
        _registrar_base(estado, path, sha_l, agora_iso)
    salvar_estado(estado)

    print(f"[SUCESSO] Commit {new_commit_sha[:8]} publicado em https://github.com/{REPO}")
    print(f"          {len(enviados)} arquivo(s) enviado(s): {', '.join(enviados)}")
    return {"ok": True, "conflitos": [], "enviados": enviados, "commit": new_commit_sha}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    acao = (sys.argv[1] if len(sys.argv) > 1 else "push").lower()
    try:
        if acao == "push":
            msg = sys.argv[2] if len(sys.argv) > 2 else "Sincroniza codigo-fonte e documentacao multi-agente com a nuvem"
            arqs = sys.argv[3:] if len(sys.argv) > 3 else None
            res = push_para_nuvem(msg, arqs)
            if not res["ok"]:
                sys.exit(1)
        elif acao == "pull":
            pull_da_nuvem()
        elif acao == "status":
            status_sincronizacao()
        elif acao == "inicializar":
            inicializar_estado()
        else:
            print("Uso: python3.12 sincronizar_nuvem.py [push|pull|status|inicializar] [mensagem] [arq1 arq2 ...]")
            sys.exit(2)
    except Exception as exc:
        print(f"[ERRO] {exc}")
        sys.exit(1)
