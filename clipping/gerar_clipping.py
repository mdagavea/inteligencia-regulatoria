import json
import os
import sys
import time
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path
from dotenv import load_dotenv

# Carrega variáveis do arquivo .env
PASTA_PROJETO = Path(__file__).parent.resolve()
PASTA_RADAR = PASTA_PROJETO.parent / "radar_participativo"
load_dotenv(PASTA_PROJETO / ".env")

import coletor
import curador
import renderizador


def _agora_brt():
    """Retorna data/hora atual em America/Sao_Paulo (fallback UTC-3)."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/Sao_Paulo"))
    except Exception:
        return datetime.now(timezone(timedelta(hours=-3)))


def _salvar_tempos_atomico(caminho: Path, payload: dict):
    """Grava o arquivo de tempos de forma atômica em UTF-8; falhas nunca derrubam a edição."""
    try:
        caminho.parent.mkdir(parents=True, exist_ok=True)
        tmp = caminho.parent / f".{caminho.name}.{os.getpid()}.tmp"
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, caminho)
    except Exception as e:
        print(f"   [Aviso tempos] Falha ao gravar arquivo de tempos: {e}", flush=True)

def obter_novos_processos_participativos_48h(api_key, em_github_actions=False):
    """Atualiza o Radar Participativo em modo contínuo (incluindo encerrados 72h e contadores) e retorna os lançamentos 48h."""
    try:
        if not PASTA_RADAR.exists():
            return [], None
        if str(PASTA_RADAR) not in sys.path:
            sys.path.insert(0, str(PASTA_RADAR))
        import coletor_participativo
        import curador_participativo
        import renderizador_participativo
        import publicador_web

        candidatos = coletor_participativo.coletar_processos_brasil_participativo()
        caminho_hist = PASTA_RADAR / "historico_processos.json"
        cache_antes = set(curador_participativo.carregar_historico(caminho_hist).get("analises_ia", {}).keys())
        status_ativos = ("LANCADO_48H", "PRAZO_URGENTE", "ABERTO", "PRAZO_NO_ATO", "PRE_PUBLICACAO", "ENCERRADO_RECENTE")
        do_cache = sum(
            1
            for c in candidatos
            if c.get("status_ciclo") in status_ativos and curador_participativo._chave_cache(c) in cache_antes
        )
        dossies = curador_participativo.curar_processos_participativos(candidatos, PASTA_RADAR, api_key=api_key)
        cache_depois = set(curador_participativo.carregar_historico(caminho_hist).get("analises_ia", {}).keys())
        novas_ia = len(cache_depois - cache_antes)
        print(f"[PARTICIPATIVO] {do_cache} processos do cache, {novas_ia} novas análises de IA")

        recentes = [
            d for d in dossies
            if d.get("status_ciclo") == "LANCADO_48H"
            or (d.get("status_ciclo") == "PRE_PUBLICACAO" and d.get("data_atualizacao_iso", "")[:10] >= coletor.datetime.now().strftime("%Y-%m-%d"))
        ]
        caminho_radar_uri = "https://mdagavea.github.io/inteligencia-regulatoria/radar.html"
        return recentes, caminho_radar_uri
    except Exception as e:
        print(f"   [Aviso] Não foi possível consultar/atualizar o Radar Participativo: {e}")
        return [], "https://mdagavea.github.io/inteligencia-regulatoria/radar.html"


def _calcular_vespera_util(data_ref):
    """Retorna a véspera útil (sexta quando hoje é segunda, sábado ou domingo; dia anterior nos demais)."""
    wd = data_ref.weekday()
    if wd == 0:
        return data_ref - timedelta(days=3)
    if wd == 6:
        return data_ref - timedelta(days=2)
    return data_ref - timedelta(days=1)


def _edicao_vespera_dou_indisponivel(vespera_iso: str, pastas_historico=None) -> bool:
    """Abre historico/clipping_<vespera_iso>.html e retorna True se a seção de Atos tiver aviso de indisponível."""
    import re
    nome_arq = f"clipping_{vespera_iso}.html"
    pastas = pastas_historico if pastas_historico is not None else [PASTA_PROJETO / "historico", PASTA_PROJETO.parent / "historico"]
    for pasta in pastas:
        try:
            arq = Path(pasta) / nome_arq
            if not arq.is_file():
                continue
            html = arq.read_text(encoding="utf-8", errors="replace")
            m = re.search(r'<section\s+id="atos-do-dia".*?</section>', html, re.S | re.I)
            if not m:
                return False
            bloco = m.group(0).lower()
            return (
                "dou indisponível" in bloco
                or "diário oficial ainda não disponível" in bloco
                or "diário oficial indisponível" in bloco
            )
        except Exception:
            continue
    return False


def _anexar_atos_vespera_no_diagnostico(caminho_diag: Path, info_vespera: dict) -> bool:
    """Registra atos_vespera em diagnostico_AAAA-MM-DD.json, se o arquivo já existir."""
    try:
        arq = Path(caminho_diag)
        if not arq.is_file():
            return False
        dados = json.loads(arq.read_text(encoding="utf-8"))
        if isinstance(dados, dict):
            dados["atos_vespera"] = dict(info_vespera)
            _salvar_tempos_atomico(arq, dados)
            return True
    except Exception:
        pass
    return False


def coletar_atos_dou_do_dia(
    aguardar_disponibilidade=True,
    data_str=None,
    on_tentativa_cb=None,
    pastas_historico=None,
    ids_ja_publicados=None,
    sleep_fn=None,
):
    """Coleta os atos do DOU (Seção 1, edição extra DO1E e Seção 3) conforme lista fechada (A-077), sem IA, via INLABS."""
    hoje_dou = data_str or coletor.datetime.now().strftime("%d-%m-%Y")
    pastas = pastas_historico if pastas_historico is not None else [PASTA_PROJETO / "historico", PASTA_PROJETO.parent / "historico"]
    try:
        if not PASTA_RADAR.exists():
            return {"disponivel": False, "data": hoje_dou, "data_br": hoje_dou.replace("-", "/"), "erro": "Pasta do coletor DOU não encontrada", "aviso": "Diário Oficial indisponível hoje.", "atos": []}
        if str(PASTA_RADAR) not in sys.path:
            sys.path.insert(0, str(PASTA_RADAR))
        import coletor_dou
        return coletor_dou.coletar_atos_do_dia(
            data_str=hoje_dou,
            secao="do1",
            aguardar_disponibilidade=aguardar_disponibilidade,
            sleep_fn=sleep_fn,
            incluir_edicao_extra=True,
            incluir_secao3=True,
            pastas_historico=pastas,
            ids_ja_publicados=ids_ja_publicados,
            on_tentativa_cb=on_tentativa_cb,
        )
    except Exception as e:
        print(f"   [Aviso] Falha ao coletar Atos do dia no DOU: {e}")
        return {"disponivel": False, "data": hoje_dou, "data_br": hoje_dou.replace("-", "/"), "erro": str(e), "aviso": "Diário Oficial ainda não disponível", "atos": []}


def coletar_atos_dou_com_vespera(
    data_hoje=None,
    pastas_historico=None,
    on_tentativa_cb=None,
    aguardar_disponibilidade=True,
    sleep_fn=None,
):
    """Fase 3.5 (A-104/C1): coleta hoje e, se a véspera útil saiu indisponível e hoje não houve falha de acesso, faz 1 coleta da véspera."""
    hoje_dt = data_hoje or coletor.datetime.now().date()
    hoje_dou = hoje_dt.strftime("%d-%m-%Y")
    vesp_dt = _calcular_vespera_util(hoje_dt)
    vesp_iso = vesp_dt.strftime("%Y-%m-%d")
    vesp_dou = vesp_dt.strftime("%d-%m-%Y")
    vesp_br = vesp_dt.strftime("%d/%m/%Y")
    vesp_curta = vesp_dt.strftime("%d/%m")
    pastas = pastas_historico if pastas_historico is not None else [PASTA_PROJETO / "historico", PASTA_PROJETO.parent / "historico"]

    vespera_indisponivel = _edicao_vespera_dou_indisponivel(vesp_iso, pastas_historico=pastas)
    atos_do_dia = coletar_atos_dou_do_dia(
        aguardar_disponibilidade=aguardar_disponibilidade,
        data_str=hoje_dou,
        on_tentativa_cb=on_tentativa_cb,
        pastas_historico=pastas,
        sleep_fn=sleep_fn,
    )

    info_vespera = {
        "data": vesp_iso,
        "disponivel": None,
        "atos": 0,
        "tipo_falha": None,
    }
    if vespera_indisponivel:
        if atos_do_dia.get("falha_acesso") or atos_do_dia.get("credencial_ausente"):
            info_vespera = {
                "data": vesp_iso,
                "disponivel": False,
                "atos": 0,
                "tipo_falha": atos_do_dia.get("tipo_falha") or "acesso",
            }
        else:
            ids_hoje = {a.get("id_ato") for a in (atos_do_dia.get("atos") or []) if a.get("id_ato")}
            res_vesp = coletar_atos_dou_do_dia(
                aguardar_disponibilidade=False,
                data_str=vesp_dou,
                pastas_historico=pastas,
                ids_ja_publicados=ids_hoje or None,
                sleep_fn=sleep_fn,
            )
            atos_v = res_vesp.get("atos") or []
            disp_v = bool(res_vesp.get("disponivel"))
            info_vespera = {
                "data": vesp_iso,
                "disponivel": disp_v,
                "atos": len(atos_v),
                "tipo_falha": None if disp_v else res_vesp.get("tipo_falha"),
            }
            if disp_v and atos_v:
                atos_do_dia["atos_vespera"] = {
                    "data": vesp_iso,
                    "data_br": vesp_br,
                    "data_curta": vesp_curta,
                    "disponivel": True,
                    "atos": atos_v,
                }

    return atos_do_dia, info_vespera


def edicao_de_hoje_ja_existe(hoje_iso: str) -> bool:
    """Verifica se a edição de hoje já foi gerada (localmente, na raiz do repositório ou no GitHub Pages)."""
    nome_arq = f"clipping_{hoje_iso}.html"
    if (PASTA_PROJETO / "historico" / nome_arq).exists():
        return True
    if (PASTA_PROJETO.parent / "historico" / nome_arq).exists():
        return True
    try:
        if str(PASTA_RADAR) not in sys.path:
            sys.path.insert(0, str(PASTA_RADAR))
        import publicador_web
        code, _, _ = publicador_web._gh_api("GET", f"repos/{publicador_web.REPO}/contents/historico/{nome_arq}")
        if code == 0:
            return True
    except Exception:
        pass
    return False


def executar_fluxo(abrir_navegador=True, destinatarios_override=None, skip_if_exists=False):
    em_github_actions = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    if em_github_actions:
        abrir_navegador = False

    hoje_iso = coletor.datetime.now().strftime("%Y-%m-%d")
    if skip_if_exists and edicao_de_hoje_ja_existe(hoje_iso):
        print(f"[INFO] A edição de hoje (clipping_{hoje_iso}.html) já foi gerada e publicada. Encerrando sem duplicidade.")
        return

    print("=" * 60)
    print("INICIANDO GERADOR DE CLIPPING REGULATORIO & FINANCEIRO")
    print("=" * 60)

    caminho_tempos = PASTA_PROJETO / "diagnostico" / f"tempos_{hoje_iso}.json"
    t_fluxo_ini = time.monotonic()
    registro_tempos = {
        "data": hoje_iso,
        "ambiente": "nuvem" if em_github_actions else "local",
        "inicio": _agora_brt().isoformat(timespec="seconds"),
        "fases": [],
    }
    _salvar_tempos_atomico(caminho_tempos, registro_tempos)

    def _iniciar_fase(fase_id: str, nome: str):
        agora = _agora_brt()
        reg = {
            "fase": fase_id,
            "nome": nome,
            "inicio": agora.isoformat(timespec="seconds"),
            "fim": None,
            "duracao_s": 0.0,
            "situacao": "em_andamento",
            "detalhe": {},
        }
        registro_tempos["fases"].append(reg)
        _salvar_tempos_atomico(caminho_tempos, registro_tempos)
        return reg, time.monotonic(), agora.strftime("%H:%M:%S")

    def _atualizar_fase_detalhe(reg: dict, detalhe: dict):
        reg["detalhe"] = detalhe
        _salvar_tempos_atomico(caminho_tempos, registro_tempos)

    def _finalizar_fase(reg: dict, t0: float, situacao: str = "ok", detalhe: dict = None):
        reg["fim"] = _agora_brt().isoformat(timespec="seconds")
        reg["duracao_s"] = round(time.monotonic() - t0, 3)
        reg["situacao"] = situacao
        if detalhe is not None:
            reg["detalhe"] = detalhe
        _salvar_tempos_atomico(caminho_tempos, registro_tempos)

    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key or api_key.strip() == "":
        print("\n[Aviso] GEMINI_API_KEY não encontrada — executando em modo de contingência determinístico (sem IA).")
        api_key = None

    # Na segunda-feira (weekday == 0), acumula as últimas 72h (sexta, sábado e domingo)
    eh_segunda = coletor.datetime.now().weekday() == 0
    janela_tempo = "72h" if eh_segunda else "24h"
    reg_f1, t0_f1, hora_f1 = _iniciar_fase("1", "Coleta")
    print(f"\n[{hora_f1}] [1/5] Coletando matérias e newsletters nas 5 verticais (janela: {janela_tempo})...", flush=True)
    try:
        noticias_brutas = coletor.fetch_all_raw_news(when=janela_tempo)
        print(f"   -> {len(noticias_brutas)} materias brutas encontradas.")
        _finalizar_fase(
            reg_f1,
            t0_f1,
            situacao="ok",
            detalhe={
                "materias_brutas": len(noticias_brutas),
                "google_news": coletor.obter_metricas_google_news(),
            },
        )
    except Exception:
        _finalizar_fase(
            reg_f1,
            t0_f1,
            situacao="falha",
            detalhe={"google_news": coletor.obter_metricas_google_news()},
        )
        raise

    reg_f2, t0_f2, hora_f2 = _iniciar_fase("2", "Curadoria")
    print(f"\n[{hora_f2}] [2/5] Processando curadoria e deduplicação com a IA (Gemini)...", flush=True)
    try:
        dados_curados = curador.curar_noticias_com_gemini(noticias_brutas, api_key=api_key)
        total_curadas = sum(len(itens) for itens in dados_curados.values())
        print(f"   -> Curadoria concluida: {total_curadas} fatos de impacto selecionados.")
        _finalizar_fase(
            reg_f2,
            t0_f2,
            situacao="ok",
            detalhe={
                "fatos_selecionados": total_curadas,
                "modo": "ia" if api_key else "contingencia",
            },
        )
    except Exception:
        _finalizar_fase(reg_f2, t0_f2, situacao="falha")
        raise

    reg_f3, t0_f3, hora_f3 = _iniciar_fase("3", "Brasil Participativo")
    print(f"\n[{hora_f3}] [3/5] Verificando lançamentos de hoje/véspera no Brasil Participativo...", flush=True)
    try:
        processos_48h, caminho_radar_uri = obter_novos_processos_participativos_48h(api_key, em_github_actions=em_github_actions)
        print(f"   -> {len(processos_48h)} processo(s) participativo(s) relevante(s) nas últimas 48h.")
        try:
            if str(PASTA_RADAR) not in sys.path:
                sys.path.insert(0, str(PASTA_RADAR))
            import registro_uso_ia
            registro_uso_ia.anexar_uso_ia_no_diagnostico(PASTA_PROJETO / "diagnostico" / f"diagnostico_{hoje_iso}.json")
            registro_uso_ia.imprimir_resumo_uso_ia()
        except Exception:
            pass
        _finalizar_fase(reg_f3, t0_f3, situacao="ok", detalhe={"processos_48h": len(processos_48h)})
    except Exception:
        _finalizar_fase(reg_f3, t0_f3, situacao="falha")
        raise

    reg_f35, t0_f35, hora_f35 = _iniciar_fase("3.5", "Diario Oficial")
    print(f"\n[{hora_f35}] [3.5/5] Coletando Atos do dia no Diário Oficial da União (Seção 1, edição extra e Seção 3, lista fechada)...", flush=True)
    try:
        atos_do_dia, info_vespera = coletar_atos_dou_com_vespera(
            on_tentativa_cb=lambda lista: _atualizar_fase_detalhe(reg_f35, {"tempos_tentativas": lista})
        )
        if atos_do_dia.get("disponivel"):
            print(f"   -> {len(atos_do_dia.get('atos', []))} ato(s) da lista fechada encontrados no DOU (fonte: {atos_do_dia.get('fonte', 'desconhecida')}).")
        else:
            print(f"   [Aviso DOU] {atos_do_dia.get('aviso') or 'Diário Oficial indisponível hoje'}: {atos_do_dia.get('erro', '')}")
        if info_vespera.get("disponivel") is True:
            print(f"   -> Véspera ({info_vespera['data']}): {info_vespera['atos']} ato(s) atrasado(s) recuperado(s).")
        elif info_vespera.get("disponivel") is False:
            print(f"   [Aviso DOU véspera] {info_vespera['data']} indisponível (tipo_falha={info_vespera.get('tipo_falha')}).")
        _anexar_atos_vespera_no_diagnostico(
            PASTA_PROJETO / "diagnostico" / f"diagnostico_{hoje_iso}.json",
            info_vespera,
        )
        _finalizar_fase(
            reg_f35,
            t0_f35,
            situacao="ok",
            detalhe={
                "disponivel": bool(atos_do_dia.get("disponivel")),
                "fonte": atos_do_dia.get("fonte"),
                "atos": len(atos_do_dia.get("atos", [])),
                "tentativas": atos_do_dia.get("tentativas", 0),
                "tempos_tentativas": atos_do_dia.get("tempos_tentativas", []),
                "atos_vespera": info_vespera,
            },
        )
    except Exception:
        _finalizar_fase(reg_f35, t0_f35, situacao="falha")
        raise

    reg_f36, t0_f36, hora_f36 = _iniciar_fase("3.6", "Congresso")
    print(f"\n[{hora_f36}] [3.6/5] Coletando movimentação legislativa no Congresso (Câmara e Senado, sem IA)...", flush=True)
    try:
        import coletor_legislativo
        congresso = coletor_legislativo.coletar_congresso_do_dia()
        m_cong = congresso.get("metricas") or {}
        print(
            f"   -> Congresso ({congresso.get('janela_br', '')}): "
            f"{m_cong.get('tramitacao', 0)} tramitação, {m_cong.get('novas', 0)} novas, "
            f"{m_cong.get('requerimentos', 0)} requerimentos."
        )
        if congresso.get("aviso_falha"):
            print(f"   [Aviso Congresso] {congresso['aviso_falha']}")
        _finalizar_fase(
            reg_f36,
            t0_f36,
            situacao="ok",
            detalhe={
                "disponivel": bool(congresso.get("disponivel")),
                "tramitacao": m_cong.get("tramitacao", 0),
                "novas": m_cong.get("novas", 0),
                "requerimentos": m_cong.get("requerimentos", 0),
            },
        )
    except Exception as e:
        print(f"   [Aviso Congresso] Falha ao coletar Congresso: {e}")
        congresso = {
            "disponivel": False,
            "parcial": False,
            "janela_br": "",
            "aviso_falha": f"Falha na consulta ao Congresso ({e})",
            "tramitacao": [],
            "novas": [],
            "requerimentos": [],
        }
        _finalizar_fase(reg_f36, t0_f36, situacao="falha", detalhe={"disponivel": False})

    reg_f37, t0_f37, hora_f37 = _iniciar_fase("3.7", "Agenda")
    print(f"\n[{hora_f37}] [3.7/5] Coletando Agenda dos próximos 7 dias (STF, TCU, Congresso, Executivo e DOU, sem IA)...", flush=True)
    try:
        import coletor_agenda
        agenda = coletor_agenda.coletar_agenda_proximos_dias(
            pastas_historico=[PASTA_PROJETO / "historico", PASTA_PROJETO.parent / "historico"],
            atos_do_dia=atos_do_dia,
        )
        m_ag = agenda.get("metricas") or {}
        exec_org = m_ag.get("executivo_por_orgao") or {}
        exec_det = ", ".join(f"{k} {v}" for k, v in exec_org.items())
        exec_bloco = f"Executivo {m_ag.get('govbr_setor', 0)}" + (f" [{exec_det}]" if exec_det else "")
        print(
            f"   -> Agenda ({agenda.get('janela_br', '')}): {m_ag.get('total_eventos', 0)} evento(s) "
            f"(STF {m_ag.get('stf', 0)}, TCU {m_ag.get('tcu', 0)}, Câmara {m_ag.get('camara', 0)}, "
            f"Senado {m_ag.get('senado', 0)}, {exec_bloco}, DOU {m_ag.get('dou_sessoes', 0)})."
        )
        if agenda.get("aviso_falha"):
            print(f"   [Aviso Agenda] {agenda['aviso_falha']}")
        coletor_agenda.anexar_agenda_no_diagnostico(
            PASTA_PROJETO / "diagnostico" / f"diagnostico_{hoje_iso}.json",
            agenda,
        )
        _finalizar_fase(
            reg_f37,
            t0_f37,
            situacao="ok",
            detalhe={
                "disponivel": bool(agenda.get("disponivel")),
                "total_eventos": m_ag.get("total_eventos", 0),
            },
        )
    except Exception as e:
        print(f"   [Aviso Agenda] Falha ao coletar Agenda dos próximos dias: {e}")
        agenda = {
            "disponivel": False,
            "parcial": False,
            "janela_br": "",
            "avisos_falha": [f"Falha na consulta à Agenda dos próximos dias ({e})"],
            "aviso_falha": f"Falha na consulta à Agenda dos próximos dias ({e})",
            "eventos": [],
        }
        try:
            import coletor_agenda as _ca_err
            _ca_err.anexar_agenda_no_diagnostico(
                PASTA_PROJETO / "diagnostico" / f"diagnostico_{hoje_iso}.json",
                agenda,
            )
        except Exception:
            pass
        _finalizar_fase(reg_f37, t0_f37, situacao="falha", detalhe={"disponivel": False})

    reg_f4, t0_f4, hora_f4 = _iniciar_fase("4", "HTML")
    print(f"\n[{hora_f4}] [4/5] Gerando Dashboard HTML 2x2...", flush=True)
    try:
        caminho_data, caminho_atual = renderizador.gerar_html_dashboard(
            dados_curados,
            PASTA_PROJETO,
            processos_recentes=processos_48h,
            caminho_radar_html=caminho_radar_uri,
            atos_do_dia=atos_do_dia,
            congresso=congresso,
            agenda=agenda,
        )
        print(f"   -> Arquivo salvo: {caminho_data}")
        print(f"   -> Versão atualizada: {caminho_atual}")
        _finalizar_fase(reg_f4, t0_f4, situacao="ok", detalhe={})
    except Exception:
        _finalizar_fase(reg_f4, t0_f4, situacao="falha")
        raise

    reg_f5, t0_f5, hora_f5 = _iniciar_fase("5", "Publicacao")
    print(f"\n[{hora_f5}] [5/5] Publicando versão Web e Repositório Histórico no GitHub Pages...", flush=True)
    try:
        import shutil
        hoje = coletor.datetime.now()
        data_fmt = hoje.strftime("%d/%m/%Y")
        dest_env = os.getenv("EMAIL_DESTINATARIOS", "")
        lista_dest = destinatarios_override if destinatarios_override is not None else [
            e.strip() for e in dest_env.split(",") if e.strip()
        ]
        payload_email = None
        if lista_dest:
            corpo_email = renderizador.gerar_html_email_resumo(dados_curados, data_fmt, processos_recentes=processos_48h, atos_do_dia=atos_do_dia, congresso=congresso, agenda=agenda)
            payload_email = {
                "assunto": f"🧭 Clipping Diário Executivo DECON/MPOR — {data_fmt}",
                "destinatarios": lista_dest,
                "corpo_html": corpo_email,
                "timestamp": hoje.isoformat(),
            }

        nome_arq_hist = Path(caminho_data).name
        caminho_cat_hist = Path(caminho_data).parent / "index.html"

        # Se estiver rodando dentro do checkout do repositório no GitHub Actions, grava direto na árvore do repo
        if em_github_actions:
            raiz_repo = PASTA_PROJETO.parent
            (raiz_repo / "historico").mkdir(parents=True, exist_ok=True)
            shutil.copyfile(caminho_atual, raiz_repo / "clipping.html")
            shutil.copyfile(caminho_data, raiz_repo / "historico" / nome_arq_hist)
            if caminho_cat_hist.exists():
                shutil.copyfile(caminho_cat_hist, raiz_repo / "historico" / "index.html")
            if payload_email:
                (raiz_repo / "email_dispatch.json").write_text(
                    json.dumps(payload_email, ensure_ascii=False, indent=2),
                    encoding="utf-8"
                )
            print("   -> Arquivos preparados na raiz do repositório para commit e envio em nuvem.")
        else:
            if str(PASTA_RADAR) not in sys.path:
                sys.path.insert(0, str(PASTA_RADAR))
            import publicador_web
            url_web = publicador_web.publicar_arquivo_html(caminho_atual, "clipping.html", "Clipping Diário Atual")
            conteudo_hist = Path(caminho_data).read_text(encoding="utf-8")
            publicador_web.enviar_arquivo_github(f"historico/{nome_arq_hist}", conteudo_hist, f"Arquiva {nome_arq_hist} no histórico")

            if caminho_cat_hist.exists():
                conteudo_cat = caminho_cat_hist.read_text(encoding="utf-8")
                publicador_web.enviar_arquivo_github("historico/index.html", conteudo_cat, "Atualiza catálogo histórico de clippings")
                publicador_web.garantir_github_pages_ativo()

            if url_web:
                print(f"   -> Link Web Atual: {url_web}")
                print(f"   -> Link Histórico do Dia: https://mdagavea.github.io/inteligencia-regulatoria/historico/{nome_arq_hist}")
                print(f"   -> Catálogo de Edições: https://mdagavea.github.io/inteligencia-regulatoria/historico/index.html")

            if payload_email:
                # O e-mail NAO e mais disparado publicando email_dispatch.json no repositorio publico
                # (o arquivo expunha os destinatarios). O envio oficial ocorre so na nuvem (GitHub Actions).
                # Para reenviar: Actions > "Clipping Diario e Radar na Nuvem" > Run workflow (forcar = true).
                print("   -> E-mail nao enviado em execucao local: o envio ocorre apenas no workflow da nuvem.")
        _finalizar_fase(reg_f5, t0_f5, situacao="ok", detalhe={"em_github_actions": em_github_actions})
    except Exception as e:
        print(f"   [Aviso] Falha ao publicar no GitHub Pages / E-mail: {e}")
        _finalizar_fase(reg_f5, t0_f5, situacao="falha", detalhe={"em_github_actions": em_github_actions})

    registro_tempos["fim"] = _agora_brt().isoformat(timespec="seconds")
    registro_tempos["duracao_total_s"] = round(time.monotonic() - t_fluxo_ini, 3)
    _salvar_tempos_atomico(caminho_tempos, registro_tempos)

    if abrir_navegador:
        print("\n[+] Abrindo dashboard no seu navegador padrao...")
        try:
            os.startfile(caminho_atual)
        except Exception:
            webbrowser.open(Path(caminho_atual).as_uri())

    print("\n[CONCLUIDO COM SUCESSO]")

if __name__ == '__main__':
    headless = ("--headless" in sys.argv) or ("--no-browser" in sys.argv)
    skip_existing = ("--skip-if-exists" in sys.argv) and ("--force" not in sys.argv)
    executar_fluxo(abrir_navegador=not headless, skip_if_exists=skip_existing)
