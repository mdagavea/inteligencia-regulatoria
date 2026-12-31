import datetime
import html
import json
import os
import re
import sys
import webbrowser
from pathlib import Path
from dotenv import load_dotenv

PASTA_PROJETO = Path(__file__).parent.resolve()
load_dotenv(PASTA_PROJETO / ".env")

import coletor_participativo
import coletor_estruturacao_leiloes
import coletor_sfn
import coletor_dou
import curador_participativo
import renderizador_participativo
import publicador_web
import validador_publicacao


def publicar_historico_processos():
    """Envia radar_participativo/historico_processos.json pelo push protegido (dono único: Radar no PC)."""
    try:
        raiz_codigo = str(PASTA_PROJETO.parent)
        if raiz_codigo not in sys.path:
            sys.path.insert(0, raiz_codigo)
        import sincronizar_nuvem

        res = sincronizar_nuvem.push_para_nuvem(
            "Atualiza memória da IA do Radar (historico_processos.json)",
            ["radar_participativo/historico_processos.json"],
        )
        if res.get("ok"):
            commit = res.get("commit")
            if commit:
                print(f"[HISTORICO] enviado commit {commit[:8]}")
            else:
                print("[HISTORICO] sem alterações (já sincronizado)")
        else:
            conflitos = ", ".join(res.get("conflitos", [])) or "erro desconhecido"
            print(f"[HISTORICO] não enviado: conflito ({conflitos})")
        return res
    except Exception as exc:
        print(f"[HISTORICO] não enviado: {exc}")
        return {"ok": False, "erro": str(exc), "conflitos": [], "enviados": [], "commit": None}


def _normalizar_url_dedup(url: str) -> str:
    if not url:
        return ""
    return url.strip().split("?", 1)[0].split("#", 1)[0].rstrip("/").lower()


_RE_DIAG_CNPJ = re.compile(r"\b\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}\b|\b\d{14}\b")
_RE_DIAG_CPF = re.compile(r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b")
_RE_DIAG_SEI = re.compile(r"\b\d{5}\.\d{6}/\d{4}-\d{2}\b")
_RE_DIAG_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_RE_DIAG_KEY = re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")


def _sanitizar_texto_diagnostico(texto: str) -> str:
    s = str(texto or "")
    s = _RE_DIAG_SEI.sub("[SEI_REMOVIDO]", s)
    s = _RE_DIAG_CNPJ.sub("[CNPJ_REMOVIDO]", s)
    s = _RE_DIAG_CPF.sub("[CPF_REMOVIDO]", s)
    s = _RE_DIAG_EMAIL.sub("[EMAIL_REMOVIDO]", s)
    s = _RE_DIAG_KEY.sub("[CHAVE_REMOVIDA]", s)
    return s


def _sanitizar_obj_diagnostico(obj):
    if isinstance(obj, str):
        return _sanitizar_texto_diagnostico(obj)
    if isinstance(obj, list):
        return [_sanitizar_obj_diagnostico(x) for x in obj]
    if isinstance(obj, dict):
        return {str(k): _sanitizar_obj_diagnostico(v) for k, v in obj.items()}
    return obj


def _inferir_fonte_cartao(aba: str, item: dict) -> str:
    cid = str(item.get("id") or "")
    orig = str(item.get("origem") or item.get("orgao_sigla") or "").upper()
    if cid.startswith("DOU_") or "DOU" in orig:
        return "dou"
    if aba == "participativo":
        url_l = str(item.get("url") or item.get("url_principal") or "").lower()
        if cid.startswith("ANTT_") or "participantt.antt.gov.br" in url_l:
            return "antt"
        if cid.startswith("ANTAQ_TS_") or ("gov.br/antaq" in url_l and "tomada" in url_l):
            return "antaq_tomadas_subsidios"
        if cid.startswith("ANTAQ_AP_") or "gov.br/antaq" in url_l:
            return "antaq_audiencias"
        return "brasil_participativo"
    if aba == "estruturacao":
        if cid.startswith("BNDES_") or "BNDES" in orig:
            return "bndes"
        if cid.startswith("INFRASA_") or "INFRA S.A" in orig:
            return "infra_sa"
        if cid.startswith("PNCP_") or "PNCP" in orig:
            return "pncp"
        if cid.startswith("TCU_") or "TCU" in orig:
            return "tcu"
        return "estruturacao_outros"
    if aba == "leiloes":
        return "leiloes_carteira"
    if aba == "sfn":
        if cid.startswith("SUSEP_") or "SUSEP" in orig:
            return "susep"
        if cid.startswith("CVM_") or "CVM" in orig:
            return "cvm"
        return "sfn_outros"
    return aba


def _montar_catalogo_cartoes(dossies: list, itens_estruturacao: list, itens_leiloes: list, dados_sfn: dict) -> dict:
    def _resumir(aba: str, lista: list) -> list:
        out = []
        for it in (lista or []):
            out.append({
                "id": str(it.get("id") or ""),
                "titulo": str(it.get("titulo_executivo") or it.get("titulo") or "")[:160],
                "fonte": _inferir_fonte_cartao(aba, it),
                "status_ciclo": str(it.get("status_ciclo") or it.get("fase_leilao") or ""),
                "data_fim_iso": str(it.get("data_fim_iso") or it.get("data_evento_iso") or "")[:10],
            })
        return out

    return {
        "participativo": _resumir("participativo", dossies),
        "estruturacao": _resumir("estruturacao", itens_estruturacao),
        "leiloes": _resumir("leiloes", itens_leiloes),
        "sfn": _resumir("sfn", (dados_sfn or {}).get("aprovados") or []),
    }


def _carregar_diagnostico_vespera(pasta_diag: Path, hoje_iso: str) -> dict | None:
    if not pasta_diag.is_dir():
        return None
    candidatos = []
    for arq in pasta_diag.glob("diagnostico_radar_????-??-??.json"):
        dt = arq.stem.replace("diagnostico_radar_", "")
        if dt < hoje_iso:
            candidatos.append((dt, arq))
    if not candidatos:
        return None
    candidatos.sort(key=lambda x: x[0], reverse=True)
    try:
        return json.loads(candidatos[0][1].read_text(encoding="utf-8"))
    except Exception:
        return None


def _comparar_com_vespera(
    catalogo_atual: dict,
    diag_vespera: dict | None,
    fontes_atual: dict,
    reprovados_ia: list,
    filtrados_detalhe: dict,
    hoje_iso: str,
) -> dict:
    if not diag_vespera:
        return {"data_vespera": None, "entraram": [], "sairam": [], "resumo": "sem diagnóstico anterior para comparação"}

    cat_ant = diag_vespera.get("cartoes_publicados") or {}
    mapa_ia = {str(r.get("id") or ""): str(r.get("motivo") or "fora_do_escopo") for r in (reprovados_ia or [])}

    entraram = []
    sairam = []
    for aba in ("participativo", "estruturacao", "leiloes", "sfn"):
        ant_por_id = {c["id"]: c for c in (cat_ant.get(aba) or []) if c.get("id")}
        atu_por_id = {c["id"]: c for c in (catalogo_atual.get(aba) or []) if c.get("id")}

        for cid, c in atu_por_id.items():
            if cid not in ant_por_id:
                entraram.append({
                    "aba": aba,
                    "id": cid,
                    "titulo": c.get("titulo", ""),
                    "fonte": c.get("fonte", ""),
                    "motivo": "novo_na_fonte",
                })

        for cid, c in ant_por_id.items():
            if cid not in atu_por_id:
                fonte_k = c.get("fonte", "")
                st_fonte = (fontes_atual.get(fonte_k) or {}).get("estado", "")
                dfim = str(c.get("data_fim_iso") or "")[:10]
                if st_fonte == "falhou":
                    motivo = f"fonte_falhou ({fonte_k}: {(fontes_atual.get(fonte_k) or {}).get('erro', '')[:80]})"
                elif cid in mapa_ia:
                    motivo = f"reprovado_pela_ia ({mapa_ia[cid][:100]})"
                elif cid in filtrados_detalhe:
                    motivo = f"filtrado_por_regra ({filtrados_detalhe[cid][:100]})"
                elif dfim and dfim < hoje_iso:
                    motivo = f"prazo_venceu (fim em {dfim})"
                else:
                    motivo = "nao_veio_mais_da_fonte"
                sairam.append({
                    "aba": aba,
                    "id": cid,
                    "titulo": c.get("titulo", ""),
                    "fonte": fonte_k,
                    "motivo": motivo,
                })

    return {
        "data_vespera": diag_vespera.get("data"),
        "entraram": entraram,
        "sairam": sairam,
        "resumo": f"+{len(entraram)} entraram, -{len(sairam)} saíram em relação a {diag_vespera.get('data')}",
    }


def gravar_diagnostico_radar(
    pasta_diag: Path,
    hoje_iso: str,
    hora_local: str,
    fontes: dict,
    cartoes_publicados: dict,
    cards_dou_por_aba: dict,
    reprovados_ia: list,
    filtrados_detalhe: dict,
    historico_envio: dict,
    uso_ia: dict,
) -> Path:
    """Grava radar_participativo/diagnostico/diagnostico_radar_AAAA-MM-DD.json preservando múltiplas execuções no dia."""
    pasta_diag = Path(pasta_diag)
    pasta_diag.mkdir(parents=True, exist_ok=True)
    arq = pasta_diag / f"diagnostico_radar_{hoje_iso}.json"

    diag_vespera = _carregar_diagnostico_vespera(pasta_diag, hoje_iso)
    comparacao = _comparar_com_vespera(
        cartoes_publicados, diag_vespera, fontes, reprovados_ia, filtrados_detalhe, hoje_iso
    )

    cartoes_por_aba = {aba: len(lst) for aba, lst in cartoes_publicados.items()}
    exec_atual = _sanitizar_obj_diagnostico({
        "hora": hora_local,
        "fontes": fontes,
        "cartoes_por_aba": cartoes_por_aba,
        "cartoes_dou_por_aba": {
            "participativo": int(cards_dou_por_aba.get("participativo", 0)),
            "estruturacao": int(cards_dou_por_aba.get("estruturacao", 0)),
            "leiloes": int(cards_dou_por_aba.get("leiloes", 0)),
            "sfn": int(cards_dou_por_aba.get("sfn", 0)),
        },
        "reprovados_ia": reprovados_ia,
        "historico_envio": historico_envio,
        "uso_ia": uso_ia,
        "comparacao_vespera": comparacao,
    })

    execucoes_previas = []
    if arq.exists():
        try:
            prev = json.loads(arq.read_text(encoding="utf-8"))
            if isinstance(prev, dict) and isinstance(prev.get("execucoes"), list):
                execucoes_previas = prev["execucoes"]
        except Exception:
            execucoes_previas = []

    execucoes_previas.append(exec_atual)

    payload = _sanitizar_obj_diagnostico({
        "data": hoje_iso,
        "hora": hora_local,
        "fontes": exec_atual["fontes"],
        "cartoes_por_aba": exec_atual["cartoes_por_aba"],
        "cartoes_dou_por_aba": exec_atual["cartoes_dou_por_aba"],
        "reprovados_ia": exec_atual["reprovados_ia"],
        "historico_envio": exec_atual["historico_envio"],
        "uso_ia": exec_atual["uso_ia"],
        "comparacao_vespera": exec_atual["comparacao_vespera"],
        "cartoes_publicados": cartoes_publicados,
        "execucoes": execucoes_previas,
    })
    arq.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    return arq


def _inserir_aviso_falha_dou_html(caminho_html, falhas_dou: list) -> bool:
    """Insere banner visível de aviso de falha na leitura do DOU logo após o cabeçalho do Radar."""
    if not falhas_dou:
        return False
    arq = Path(caminho_html)
    if not arq.exists():
        return False
    conteudo = arq.read_text(encoding="utf-8")
    if "</header>" not in conteudo:
        return False

    itens_li = []
    for f_dou in falhas_dou:
        data_br = str(f_dou.get("data", "")).replace("-", "/")
        secao = html.escape(str(f_dou.get("secao", "DO1")))
        nome_secao = {"DO1": "Seção 1", "DO1E": "edição extra", "DO3": "Seção 3"}.get(secao.upper(), secao)
        # Erro técnico só no registro e no diagnóstico (mesma regra da A-118)
        itens_li.append(f"<li><strong>{html.escape(data_br)}</strong> ({nome_secao}): indisponível</li>")

    bloco_aviso = (
        '\n    <div class="context-banner" id="aviso-falha-dou" role="alert" '
        'style="background:#fef2f2;border:1px solid #fecaca;border-left:5px solid #dc2626;margin-bottom:14px;">\n'
        '      <div class="context-banner-text" style="color:#7f1d1d;">\n'
        '        <strong>⚠️ Aviso de Leitura do Diário Oficial (DOU):</strong> '
        'Não foi possível ler a edição oficial do DOU na última tentativa:\n'
        '        <ul style="margin:6px 0 0 18px;padding:0;">\n'
        + "\n".join(f"          {li}" for li in itens_li)
        + '\n        </ul>\n'
        '        <div style="margin-top:4px;font-size:0.8rem;">'
        'O radar voltará a tentar ler automaticamente esses dias nas próximas execuções. '
        'Os demais painéis e atos já coletados seguem exibidos normalmente.</div>\n'
        '      </div>\n'
        '    </div>'
    )

    novo_conteudo = conteudo.replace("</header>", "</header>" + bloco_aviso, 1)
    arq.write_text(novo_conteudo, encoding="utf-8")
    return True


def executar_radar(abrir_navegador=True, publicar=True, pasta_saida=None, pasta_diagnostico=None, data_referencia=None):
    sys.stdout.reconfigure(encoding="utf-8")
    pasta_base = Path(pasta_saida) if pasta_saida else PASTA_PROJETO
    pasta_diag = Path(pasta_diagnostico) if pasta_diagnostico else (PASTA_PROJETO / "diagnostico")
    agora = datetime.datetime.now()
    if isinstance(data_referencia, datetime.date) and not isinstance(data_referencia, datetime.datetime):
        dt_ref = data_referencia
        hoje_iso = dt_ref.isoformat()
    elif data_referencia:
        hoje_iso = str(data_referencia)
        try:
            dt_ref = datetime.date.fromisoformat(hoje_iso[:10])
        except ValueError:
            dt_ref = agora.date()
    else:
        dt_ref = agora.date()
        hoje_iso = dt_ref.isoformat()
    hora_local = agora.strftime("%H:%M:%S")
    print("=" * 72)
    print("INICIANDO RADAR DE INTELIGÊNCIA REGULATÓRIA — 5 ABAS (PARTICIPAÇÃO, EVTEAS, LEILÕES, SFN & TRIBUTOS)")
    print("=" * 72)

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key or api_key.strip() == "":
        print("\n[Aviso] GEMINI_API_KEY não definida — executando o Radar em modo factual sem IA.")
        api_key = None

    print("\n[1/6] Aba 1: Consultando Brasil Participativo + Portais Próprios (ANTT e ANTAQ)...")
    candidatos = coletor_participativo.coletar_processos_brasil_participativo(data_referencia=dt_ref)
    aviso_bp_indisponivel = ""
    diag_bp = (getattr(coletor_participativo, "ULTIMO_DIAGNOSTICO", None) or {}).get("brasil_participativo") or {}
    if diag_bp.get("estado") == "falhou" and diag_bp.get("usando_cache"):
        data_cache_br = (diag_bp.get("cache_coletado_em_br") or "").strip()
        if data_cache_br:
            aviso_bp_indisponivel = (
                f"Brasil Participativo indisponível. Dados de {data_cache_br[:10]}; confirme o prazo no órgão."
            )
        else:
            aviso_bp_indisponivel = (
                "Brasil Participativo indisponível."
            )
    # Portais das agências que não responderam (A-128); erro técnico só no diagnóstico
    diag_ap = (getattr(coletor_participativo, "ULTIMO_DIAGNOSTICO", None) or {}).get("antaq_audiencias") or {}
    aviso_ap = ""
    if diag_ap.get("estado") == "falhou":
        aviso_ap = "ANTAQ indisponível: audiências públicas podem faltar aqui; confira no portal do órgão."
    elif diag_ap.get("erro"):
        aviso_ap = "ANTAQ com leitura incompleta: confira as audiências públicas no portal do órgão."
    aviso_bp_indisponivel = " ".join(x for x in (aviso_bp_indisponivel, aviso_ap) if x)
    dossies = curador_participativo.curar_processos_participativos(candidatos, pasta_base, api_key=api_key)
    print(f"   -> {len(dossies)} processos participativos estratégicos aprovados.")

    print("\n[2/6] Aba 2: Coletando e curando Estruturação, EVTEAs & Contratações (Infra S.A., PNCP, BNDES, LabTrans)...")
    brutos_est = coletor_estruturacao_leiloes.coletar_tudo_aba_estruturacao()
    itens_estruturacao = curador_participativo.curar_estruturacao_e_licitacoes(brutos_est, pasta_base, api_key=api_key)
    print(f"   -> {len(itens_estruturacao)} itens de estruturação/contratação analisados.")

    print("\n[3/6] Aba 3: Atualizando Radar de Leilões & Outorgas (ANTAQ, ANAC, ANTT, B3 & Nacionais)...")
    itens_leiloes = coletor_estruturacao_leiloes.coletar_radar_leiloes()
    print(f"   -> {len(itens_leiloes)} leilões estratégicos monitorados na carteira.")

    print("\n[4/6] Aba 4: Coletando e filtrando SFN, Seguros & Capitais (SUSEP e CVM via termos_filtro.json)...")
    dados_sfn = coletor_sfn.coletar_tudo_aba_sfn()
    dados_sfn = curador_participativo.enriquecer_sfn_com_ia_lote(dados_sfn, pasta_base, api_key=api_key)
    print(f"   -> {len(dados_sfn['aprovados'])} processos no filtro temático (+ {len(dados_sfn['fora_do_filtro'])} retidos fora do filtro e gravados em log).")
    uso_ia_payload = {"registros": [], "totais_por_rotina": {}}
    try:
        import registro_uso_ia
        registro_uso_ia.imprimir_resumo_uso_ia()
        uso_ia_payload = registro_uso_ia.obter_payload_diagnostico()
    except Exception:
        pass

    print("\n[4.5/6] Integrando Atos Oficiais do DOU (PPI, CMN, Debêntures, FMM & Deliberações ANTAQ)...")
    falhas_dou = []
    cards_dou = {}
    erro_dou_integracao = ""
    try:
        cands_sombra = coletor_dou.executar_varredura_consultas_modo_sombra()
        falhas_dou = coletor_dou.obter_falhas_leitura_dou()
        print(f"   -> Varredura de consultas de ministérios no DOU: {len(cands_sombra)} novo(s) candidato(s) hoje.")
        if falhas_dou:
            print(f"   [Aviso DOU] {len(falhas_dou)} dia(s) com falha na leitura do DOU nesta execução:")
            for f_dou in falhas_dou:
                print(f"      - {f_dou.get('data', '')} ({f_dou.get('secao', 'DO1')}): {f_dou.get('erro', '')}")
    except Exception as e:
        falhas_dou.append({
            "data": datetime.date.today().strftime("%d-%m-%Y"),
            "secao": "DO1",
            "erro": str(e),
        })
        print(f"   [Aviso Consultas DOU] Falha na varredura diária (seguindo com lista acumulada existente): {e}")

    try:
        cards_dou = coletor_dou.obter_cards_dou_por_aba(usar_cache_se_disponivel=True) or {}
        # A-120: inclui as edições extras que não puderam ser lidas
        for f_dou in coletor_dou.obter_falhas_leitura_dou():
            if f_dou not in falhas_dou:
                falhas_dou.append(f_dou)
        if cards_dou.get("participativo"):
            urls_bp = {}
            for d_bp in dossies:
                pid_bp = str(d_bp.get("id", ""))
                for u_cand in [d_bp.get("url", ""), d_bp.get("url_principal", "")] + [
                    doc.get("url", "") for doc in (d_bp.get("documentos") or [])
                ]:
                    u_norm = _normalizar_url_dedup(u_cand)
                    if u_norm and u_norm not in urls_bp:
                        urls_bp[u_norm] = pid_bp

            for card_dou in cards_dou["participativo"]:
                if str(card_dou.get("id", "")).startswith("DOU_MIN_"):
                    urls_dou = [
                        _normalizar_url_dedup(u)
                        for u in ([card_dou.get("url", ""), card_dou.get("url_principal", "")] + [
                            doc.get("url", "") for doc in (card_dou.get("documentos") or [])
                        ])
                    ]
                    pid_dup = next((urls_bp[u] for u in urls_dou if u and u in urls_bp), None)
                    if pid_dup is not None:
                        print(f"   -> cartão DOU omitido: já no Brasil Participativo #{pid_dup}")
                        continue
                dossies.append(card_dou)
        if cards_dou.get("estruturacao"):
            itens_estruturacao = cards_dou["estruturacao"] + itens_estruturacao
        if cards_dou.get("leiloes"):
            itens_leiloes.extend(cards_dou["leiloes"])
        if cards_dou.get("sfn"):
            dados_sfn["aprovados"] = cards_dou["sfn"] + dados_sfn["aprovados"]
        print(f"   -> {len(cards_dou.get('estruturacao', []))} atos na Estruturação, {len(cards_dou.get('sfn', []))} atos no SFN integrados.")
    except Exception as e:
        erro_dou_integracao = str(e)[:240]
        print(f"   [Aviso DOU] Falha ao integrar atos do DOU: {e}")

    avisos_dou3 = []
    falha_dou3 = False
    try:
        res_dou3 = coletor_dou.executar_varredura_consultas_dou3(data_referencia=dt_ref)
        falha_dou3 = bool(res_dou3.get("falhas"))
        avisos_dou3_brutos = res_dou3.get("itens") or []
        avisos_dou3, removidos_dou3 = coletor_dou.deduplicar_avisos_dou3_contra_aba1(avisos_dou3_brutos, dossies)
        _, cancelados_aba1 = coletor_dou.deduplicar_avisos_dou3_contra_aba1(res_dou3.get("cancelados") or [], dossies)
        ids_cancelados = {str(r["cartao_aba1_id"]) for r in cancelados_aba1}
        if ids_cancelados:
            dossies = [d for d in dossies if str(d.get("id") or "") not in ids_cancelados]
            print(f"   -> Cartões retirados por cancelamento publicado no DOU: {sorted(ids_cancelados)}")
        if coletor_dou.aplicar_prorrogacoes_dou3_na_aba1(removidos_dou3, dossies, dt_ref):
            dossies.sort(key=lambda d: (d.get("status_ciclo") == "ENCERRADO_RECENTE", d.get("data_fim_iso") or "9999"))
        print(
            f"   -> Avisos no DOU Seção 3: {len(avisos_dou3)} exibido(s) "
            f"({len(removidos_dou3)} deduplicado(s) contra a Aba 1)."
        )
    except Exception as e_dou3:
        falha_dou3 = True
        print(f"   [Aviso DOU Seção 3] Falha ao coletar avisos da Seção 3 (seguindo sem o bloco): {e_dou3}")

    import leiloes_dou
    itens_leiloes = leiloes_dou.atualizar_leiloes(itens_leiloes, data_ref=dt_ref)
    _dl = leiloes_dou.ULTIMO_DIAGNOSTICO
    print(f"   -> Leilões: {len(itens_leiloes)} projeto(s); {_dl.get('eventos', 0)} fato(s) do Diário Oficial; {_dl.get('rotina', 0)} aviso(s) de rotina fora; {_dl.get('etapas_antaq', 0)} etapa(s) lida(s) na ANTAQ.")

    dados_tributos = {}
    try:
        import coletor_tributos
        dados_tributos = coletor_tributos.obter_aba_tributos(data_ref=dt_ref)
        print(f"   -> Tributos e Contas Públicas: {len(dados_tributos.get('atos') or [])} ato(s).")
    except Exception as e_trib:
        dados_tributos = {"atos": [], "aviso": "Diário Oficial indisponível."}
        print(f"   [Aviso Tributos] Aba sem dados nesta rodada: {e_trib}")

    print("\n[5/6] Renderizando Painel Executivo Unificado em 5 Abas (radar_atual.html)...")
    _, caminho_atual = renderizador_participativo.gerar_painel_radar_html(
        dossies,
        pasta_base,
        itens_estruturacao=itens_estruturacao,
        itens_leiloes=itens_leiloes,
        dados_sfn=dados_sfn,
        aviso_bp_indisponivel=aviso_bp_indisponivel,
        avisos_dou3=avisos_dou3,
        falha_dou3=falha_dou3,
        dados_tributos=dados_tributos,
    )
    if falhas_dou and _inserir_aviso_falha_dou_html(caminho_atual, falhas_dou):
        print(f"   -> Aviso de falha do DOU inserido no topo do painel ({len(falhas_dou)} dia(s)).")
    print(f"   -> Painel contínuo atualizado: {caminho_atual}")

    print("\n[6/6] Publicando versão Web no GitHub Pages (Link Contínuo)...")
    bloqueado_trava = False
    historico_envio = {"status": "nao_publicado", "motivo": "--no-publish", "commit": None}
    if publicar:
        url_web = publicador_web.publicar_arquivo_html(caminho_atual, "radar.html", "Radar de Inteligência Regulatória — 5 Abas")
        if url_web:
            print(f"   -> Link Web atualizado: {url_web}")
            res_hist = publicar_historico_processos()
            if res_hist.get("ok"):
                historico_envio = {
                    "status": "enviado" if res_hist.get("commit") else "sem_alteracoes",
                    "commit": res_hist.get("commit"),
                    "motivo": "",
                }
            else:
                historico_envio = {
                    "status": "nao_enviado",
                    "commit": None,
                    "motivo": str(res_hist.get("erro") or (", ".join(res_hist.get("conflitos") or [])) or "erro desconhecido")[:200],
                }
        elif publicador_web.ULTIMO_BLOQUEIO_OCORREU:
            bloqueado_trava = True
            historico_envio = {"status": "nao_enviado", "commit": None, "motivo": "bloqueado_trava_editorial"}
    else:
        aprovado, violacoes, avisos = validador_publicacao.validar_arquivo_html(caminho_atual)
        validador_publicacao.emitir_relatorio_validacao(aprovado, violacoes, avisos, Path(caminho_atual).name)
        if not aprovado:
            publicador_web.registrar_status_bloqueio_radar(False, violacoes)
            bloqueado_trava = True
            historico_envio = {"status": "nao_enviado", "commit": None, "motivo": "bloqueado_trava_editorial_no_publish"}
            print("   [BLOQUEIO] Validação reprovada pela trava de segurança editorial (--no-publish).")
        else:
            print("   [--no-publish] Validação aprovada; publicação web desativada nesta execução.")

    # Gravação do diagnóstico diário (A-061) — falha no diagnóstico nunca derruba o radar
    try:
        cards_dou_por_aba = {
            "participativo": len(cards_dou.get("participativo") or []),
            "estruturacao": len(cards_dou.get("estruturacao") or []),
            "leiloes": len(cards_dou.get("leiloes") or []),
            "sfn": len(cards_dou.get("sfn") or []),
        }
        total_dou_cards = sum(cards_dou_por_aba.values())
        erros_dou_txt = " | ".join(
            [f"{f.get('data', '')} ({f.get('secao', 'DO1')}): {f.get('erro', '')}" for f in falhas_dou]
            + ([erro_dou_integracao] if erro_dou_integracao else [])
        )[:240]

        fontes_diag = {}
        for k_p in ("brasil_participativo", "antt", "antaq_audiencias", "antaq_tomadas_subsidios"):
            d_p = dict((getattr(coletor_participativo, "ULTIMO_DIAGNOSTICO", None) or {}).get(k_p) or {})
            det = d_p.pop("filtrados_detalhe", [])
            fontes_diag[k_p] = d_p or {"estado": "sem_item", "erro": "", "coletados": 0, "aprovados": 0, "filtrados_por_regra": {}}
        for k_e in ("infra_sa", "pncp", "bndes", "leiloes_carteira"):
            d_e = dict((getattr(coletor_estruturacao_leiloes, "ULTIMO_DIAGNOSTICO", None) or {}).get(k_e) or {})
            fontes_diag[k_e] = d_e or {"estado": "sem_item", "erro": "", "coletados": 0, "aprovados": 0, "filtrados_por_regra": {}}
        for k_s in ("susep", "cvm"):
            d_s = dict((getattr(coletor_sfn, "ULTIMO_DIAGNOSTICO", None) or {}).get(k_s) or {})
            d_s.pop("filtrados_detalhe", None)
            fontes_diag[k_s] = d_s or {"estado": "sem_item", "erro": "", "coletados": 0, "aprovados": 0, "filtrados_por_regra": {}}
        fontes_diag["dou"] = {
            "estado": "falhou" if (falhas_dou or erro_dou_integracao) else ("respondeu" if total_dou_cards > 0 else "sem_item"),
            "erro": erros_dou_txt,
            "coletados": total_dou_cards,
            "aprovados": total_dou_cards,
            "filtrados_por_regra": {},
        }
        # TCU (cache / status consultivo)
        try:
            import coletor_tcu
            cache_tcu = coletor_tcu.carregar_cache_tcu() or {}
            n_tcu = len(cache_tcu.get("acordaos") or {}) if isinstance(cache_tcu, dict) else 0
            fontes_diag["tcu"] = {
                "estado": "respondeu" if n_tcu > 0 else "sem_item",
                "erro": "",
                "coletados": n_tcu,
                "aprovados": sum(1 for x in itens_estruturacao if "TCU" in str(x.get("origem") or "").upper()),
                "filtrados_por_regra": {},
            }
        except Exception as e_tcu:
            fontes_diag["tcu"] = {"estado": "falhou", "erro": str(e_tcu)[:200], "coletados": 0, "aprovados": 0, "filtrados_por_regra": {}}

        filtrados_detalhe = {}
        for d_mod in (
            (getattr(coletor_participativo, "ULTIMO_DIAGNOSTICO", None) or {}).values(),
            (getattr(coletor_sfn, "ULTIMO_DIAGNOSTICO", None) or {}).values(),
        ):
            for info_f in d_mod:
                for fd in (info_f.get("filtrados_detalhe") or []):
                    if fd.get("id"):
                        filtrados_detalhe[str(fd["id"])] = str(fd.get("regra") or "filtrado_por_regra")

        reprovados_ia = list((getattr(curador_participativo, "ULTIMO_DIAGNOSTICO_IA", None) or {}).get("reprovados_ia") or [])
        catalogo_atual = _montar_catalogo_cartoes(dossies, itens_estruturacao, itens_leiloes, dados_sfn)
        arq_diag = gravar_diagnostico_radar(
            pasta_diag=pasta_diag,
            hoje_iso=hoje_iso,
            hora_local=hora_local,
            fontes=fontes_diag,
            cartoes_publicados=catalogo_atual,
            cards_dou_por_aba=cards_dou_por_aba,
            reprovados_ia=reprovados_ia,
            filtrados_detalhe=filtrados_detalhe,
            historico_envio=historico_envio,
            uso_ia=uso_ia_payload,
        )
        print(f"   -> Diagnóstico diário do radar gravado: {arq_diag.name}")
    except Exception as e_diag:
        print(f"   [Aviso Diagnóstico Radar] Falha ao gravar diagnóstico (radar não afetado): {e_diag}")

    if abrir_navegador:
        print("\n[+] Abrindo painel no navegador padrão...")
        try:
            os.startfile(caminho_atual)
        except Exception:
            webbrowser.open(Path(caminho_atual).as_uri())

    if bloqueado_trava:
        print("\n[ENCERRADO COM ERRO] Publicação bloqueada pela trava editorial. Verifique ULTIMO_BLOQUEIO_RADAR.txt.")
        sys.exit(1)

    print("\n[CONCLUÍDO COM SUCESSO]")
    return dossies


if __name__ == "__main__":
    abrir = "--no-browser" not in sys.argv
    publicar = "--no-publish" not in sys.argv
    executar_radar(abrir_navegador=abrir, publicar=publicar)
