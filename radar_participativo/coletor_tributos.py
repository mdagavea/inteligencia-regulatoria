"""
A-119: aba "Tributos e Contas Públicas" do radar (decisão 160). Regras fixas sobre o Diário Oficial, sem IA.
Lê os índices já guardados pelo coletor_dou (Seção 1 e edição extra) e as edições extras que saíram só em PDF.
"""
import datetime
import json
import re
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

import coletor_dou
import fonte_inlabs

def n(s): return ''.join(c for c in unicodedata.normalize('NFKD',s or '') if not unicodedata.combining(c)).lower()
SETOR=re.compile(r'\bport[oa]s?\b.{0,25}(organizad|maritim|terminal|aeroporto)|portuari|aeroport|\baere[oa]s?\b|aeronav|aviacao|navegacao|aquaviari|hidrovi|embarcac|concessao de servic|concessionari|arrendament|parceria publico|infraestrutura|\breidi\b|\breporto\b|debentur|\bsegur(o|os|ador|adora|adoras)\b|resseguro|fundo da marinha|afrmm|combustive|ferrovi|rodovi|transporte')
REFORMA=re.compile(r'\bibs\b|\bcbs\b|imposto sobre bens e servicos|contribuicao social sobre bens|cgibs|split payment|imposto seletivo|reforma tributaria')
TRIB=re.compile(r'tribut|imposto|contribuicao (social|de intervencao|para o pis)|\bcide\b|\bpis\b|cofins|\bipi\b|\biof\b|\bicms\b|\biss\b|\bcsll\b|\birpj\b|imposto de renda|aliquota|renuncia fiscal|beneficio fisca|incentivo fisca|regime especial|creditos? presumid|isencao|desoneracao|drawback|aduaneir')
FISCAL=re.compile(r'responsabilidade fiscal|meta fiscal|metas fiscais|resultado primario|arcabouco|regime fiscal|diretrizes orcamentarias|lei orcamentaria|orcamento fiscal|programacao orcamentaria|contingenciamento|divida publica|divida consolidada|operac(ao|oes) de credito|garantia da uniao|concessao de garantia|riscos fiscais|precatori|execucao orcamentaria|gestao fiscal|demonstrativos fiscais|capacidade de pagamento|equilibrio fiscal|recuperacao fiscal|contabilidade aplicada|lei complementar no? ?(101|200|178|159|212)\b|informacoes fiscais|estima a receita e fixa a despesa|depreciacao acelerada|dispendios globais')
ORCAM=re.compile(r'valores autorizados para pagamento|credito (suplementar|especial|extraordinario)|limites? de (movimentacao|pagamento)')
PASTA=re.compile(r'portos e aeroportos|companhia (das )?docas|infraero|autoridade portuaria|aviacao civil|marinha mercante')
FORTE=[('REIDI',r'\breidi\b|regime especial de incentivos para o desenvolvimento da infra'),('REPORTO',r'\breporto\b|modernizacao e a ampliacao da estrutura portuaria'),('portos',r'portuari[oa]s?\b|porto organizado|porto seco|recintos? alfandegad'),('aviação',r'aeroportuari|aeronave|transporte aereo|servicos aereos|aviacao'),('navegação',r'\bafrmm\b|marinha mercante|embarcac|navegacao de|aquaviari'),('seguros',r'seguradora|resseguro|operacoes de seguro|letras? de risco de seguro'),('concessões',r'concessionari|parcerias? publico-privad|concessao de servicos? public'),('debêntures',r'debentur')]
INTERNO=re.compile(r'delega|subdelega|remocao|tratamento de expedientes|compartilhamento de competencias|cargo comissionado|processo seletivo|viagens|plantao|regimento interno|gratificac|teletrabalho|programa de gestao|composicao d[oa]|transfere competenc|estagi|servidores|prova de conceito|jurisdicao fiscal|horario de (funcionamento|atendimento)|grupo de trabalho|comite interno|designa os membros|carreira de auditoria|concurso publico')
def ementa(t,x):
    x=re.sub(r'\s+',' ',x); x=x[len(t):].strip() if n(x).startswith(n(t)) else x
    m=re.search(r'\b(O\s+P\s*R\s*E\s*S\s*I\s*D|(O|A|OS|AS) (SECRET|PRESIDENT|SUBSECRET|MINISTR|COORDENADOR|DIRETOR|VICE-?PRESIDENT|SUPERINTEND|CHEFE)|FAÇO SABER|Faço saber)',x)
    e=x[:m.start()].strip() if m and m.start()>15 else ''
    if not e:
        m2=re.search(r'(resolve[mu]?|decreta)\s*:?\s*(.*)',x,re.I); e=(m2.group(2) if m2 else x)
    return e[:420].rstrip()+('...' if len(e)>420 else '')
def classificar(h,t,x):
    H,T=n(h),n(t); e=ementa(t,x); E=n(e); tudo=T+' '+E
    pres='atos do poder legislativo' in H or 'atos do poder executivo' in H
    if 'receita federal' in H:
        if re.match(r'(instrucao normativa|ato declaratorio interpretativo|ato( tecnico)? conjunto|portaria( conjunta)? (rfb|mf)|parecer normativo)',T):
            return ('interno',None,e) if INTERNO.search(E) else ('sim','cgibs' if 'cgibs' in T else 'rfb',e)
        if T.startswith('solucao de') and 'classificacao de mercadorias' in E: return ('solucao_consulta_fora_do_setor',None,e)
        if T.startswith('solucao de'): return ('sim','rfb',e) if SETOR.search(n(x)) else ('solucao_consulta_fora_do_setor',None,e)
        return ('ato_individual_ou_local',None,e)
    if 'cgibs' in T or 'comite gestor do imposto' in H: return ('sim','cgibs',e) if not INTERNO.search(E) else ('interno',None,e)
    if 'tesouro nacional' in H:
        if not T.startswith(('portaria','instrucao','resolucao')): return ('ato_individual_ou_local',None,e)
        return ('interno',None,e) if INTERNO.search(E) else ('sim','stn',e)
    if (pres or 'fazenda' in H) and ORCAM.search(E) and not 'tesouro' in H:
        return ('sim','orcamento_pasta',e) if PASTA.search(n(x)) and pres else ('movimentacao_orcamentaria',None,e)
    if pres:
        if INTERNO.search(E) and 'carreira' in E: return ('interno',None,e)
        if TRIB.search(E) or REFORMA.search(E) or FISCAL.search(E): return ('sim','presidencia',e)
        return ('presidencia_outro_tema',None,e)
    if h.strip() in('Ministério da Fazenda/Gabinete do Ministro',) and re.match(r'portaria( normativa| conjunta)? ',T) and (TRIB.search(E) or FISCAL.search(E) or REFORMA.search(E)) and not INTERNO.search(E): return ('sim','fazenda',e)
    return (None,None,e)


# Atos que só executam ou operacionalizam regra já existente: ficam num grupo recolhido.
OPERACIONAL = re.compile(
    r"homologar os resultados|resultados das ofertas de titulos|documentacao tecnica|relatorio resumido da execucao|"
    r"\bsiafi\b|sistema integrado de administracao financeira|cadastro de pessoas fisicas|transparencia ativa|"
    r"serao creditados aos beneficiarios|disponibilizar acesso|interoperabilidade de dados|maiores contribuintes|"
    r"mercadorias apreendidas|altera os anexos da portaria stn|funcionamento do contencioso"
)

GRUPOS = [
    ("setor", "Atos que tocam diretamente o setor (portos, aviação, navegação, concessões, seguros, debêntures)"),
    ("presidencia", "Leis, emendas, medidas provisórias e decretos sobre tributos e contas públicas"),
    ("cgibs", "Reforma tributária: atos conjuntos com o Comitê Gestor do Imposto sobre Bens e Serviços"),
    ("rfb", "Receita Federal"),
    ("fazenda", "Ministério da Fazenda"),
    ("stn", "Tesouro Nacional"),
    ("operacional", "Atos operacionais (documentação técnica, sistemas, homologações e rotinas)"),
]

_RE_EMENDA = re.compile(r"EMENDA CONSTITUCIONAL N[ºo°]\s*(\d+)\s*(.*?)\s*As Mesas da C[âa]mara", re.S)


def _ler_emendas_do_texto(texto: str, nome_pdf: str) -> List[Dict[str, Any]]:
    """O leitor de PDF não reconhece emenda constitucional (título sem data); aqui ela é lida pelo cabeçalho literal."""
    itens = []
    for m in _RE_EMENDA.finditer(texto):
        numero = m.group(1)
        ementa = re.sub(r"\s+", " ", m.group(2)).strip()
        itens.append({
            "title": f"EMENDA CONSTITUCIONAL Nº {numero}",
            "hierarchyStr": "Atos do Poder Legislativo",
            "texto_integral": f"EMENDA CONSTITUCIONAL Nº {numero} {ementa} As Mesas da Câmara dos Deputados e do Senado Federal",
            "ementa_literal": ementa,
            "origem_pdf": nome_pdf,
            "url_oficial": f"https://www.planalto.gov.br/ccivil_03/constituicao/emendas/emc/emc{numero}.htm",
        })
    return itens


def ler_pdf_extra(caminho: str, data_str: str) -> List[Dict[str, Any]]:
    """Atos de um PDF de edição extra da Seção 1. Sem link individual: aponta para a edição do dia no site oficial."""
    import logging

    import pypdf

    import fonte_pdf_dou

    logging.getLogger("pypdf").setLevel(logging.ERROR)
    itens = fonte_pdf_dou.extrair_atos_pdf(caminho, "do1e", data_str)
    for it in itens:
        it["url_oficial"] = f"https://www.in.gov.br/leiturajornal?data={data_str}&secao=do1e"
    texto = "\n".join((p.extract_text() or "") for p in pypdf.PdfReader(caminho).pages)
    return itens + _ler_emendas_do_texto(texto, Path(caminho).name)


def _baixar_extras_pdf(pendentes: List[Tuple[str, Optional[List[str]]]]) -> Dict[str, Dict[str, Any]]:
    """Baixa e lê, com um só login, as extras em PDF ainda não guardadas. Falha vira aviso, nunca silêncio."""
    res: Dict[str, Dict[str, Any]] = {}
    sessao = requests.Session()
    try:
        cookie = fonte_inlabs.entrar_inlabs(sessao, timeout=30)
    except Exception as e:
        return {d: {"sucesso": False, "erro": str(e)[:160], "itens": []} for d, _ in pendentes}
    for data_str, nomes in pendentes:
        iso = fonte_inlabs.normalizar_data_iso(data_str)
        itens: List[Dict[str, Any]] = []
        erro = ""
        if nomes is None:
            arquivos = fonte_inlabs.listar_arquivos_do_dia_inlabs(sessao, cookie, iso)
            if arquivos is None:
                res[data_str] = {"sucesso": False, "erro": "lista do dia não lida", "itens": []}
                continue
            nomes = fonte_inlabs._pdfs_extras_da_secao(arquivos, "DO1E")
        for nome in nomes:
            conteudo = b""
            for _ in range(2):
                try:
                    r = sessao.get(
                        f"{fonte_inlabs.URL_DOWNLOAD}{iso}&dl={nome}",
                        headers={"Cookie": "inlabs_session_cookie=" + cookie, "origem": fonte_inlabs.CABECALHO_ORIGEM},
                        timeout=60,
                    )
                    conteudo = r.content or b""
                    if conteudo.startswith(b"%PDF"):
                        break
                    # Outro login pode ter derrubado a sessão: entra de novo uma vez
                    time.sleep(3)
                    sessao = requests.Session()
                    cookie = fonte_inlabs.entrar_inlabs(sessao, timeout=30)
                except Exception as e:
                    erro = str(e)[:160]
            if not conteudo.startswith(b"%PDF"):
                erro = erro or f"{nome}: resposta não é PDF"
                continue
            with tempfile.TemporaryDirectory() as tmp:
                arq = Path(tmp) / "extra.pdf"
                arq.write_bytes(conteudo)
                try:
                    itens.extend(ler_pdf_extra(str(arq), data_str))
                except Exception as e:
                    erro = f"{nome}: {str(e)[:120]}"
        res[data_str] = {"sucesso": not erro, "erro": erro, "nomes": nomes, "itens": itens}
    return res


def _extras_pdf_da_janela(datas: List[str]) -> Tuple[Dict[str, List[Dict[str, Any]]], List[str]]:
    """Retorna ({data: itens}, [datas não lidas])."""
    prontos: Dict[str, List[Dict[str, Any]]] = {}
    pendentes = []
    for d in datas:
        idx = coletor_dou.PASTA_CACHE_DOU / f"dou_{d}_do1e.json"
        try:
            dados = json.loads(idx.read_text(encoding="utf-8"))
        except Exception:
            continue
        nomes = dados.get("pdfs_sem_xml")
        if nomes is None and dados.get("itens"):
            continue
        # Índice vazio e sem o campo foi gravado antes da A-120: nomes=None manda consultar a lista do dia
        if nomes == []:
            continue
        guardado = coletor_dou.PASTA_CACHE_DOU / f"extra_pdf_{d}.json"
        try:
            g = json.loads(guardado.read_text(encoding="utf-8"))
            if g.get("sucesso") and (nomes is None or g.get("nomes") == nomes):
                prontos[d] = g["itens"]
                continue
        except Exception:
            pass
        pendentes.append((d, nomes))
    nao_lidas = []
    if pendentes:
        for d, r in _baixar_extras_pdf(pendentes).items():
            prontos[d] = r["itens"]
            if r["sucesso"]:
                (coletor_dou.PASTA_CACHE_DOU / f"extra_pdf_{d}.json").write_text(
                    json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8"
                )
            else:
                nao_lidas.append(d)
                print(f"   [Aviso Tributos] {d}: edição extra em PDF não lida: {r['erro']}")
    return prontos, nao_lidas


def _montar_ato(it: Dict[str, Any], iso: str, extra: bool) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    titulo = re.sub(r"\s+", " ", it.get("title") or "").strip()
    texto = it.get("texto_integral") or it.get("content") or ""
    motivo, grupo, ementa = classificar(it.get("hierarchyStr") or "", titulo, texto)
    if it.get("ementa_literal"):
        ementa = it["ementa_literal"]
        ementa = ementa[:420].rstrip() + ("..." if len(ementa) > 420 else "")
    if motivo != "sim":
        return None, motivo
    alvo = n(titulo + " " + ementa)
    setor = [q for q, p in FORTE if re.search(p, alvo)]
    if grupo == "orcamento_pasta":
        setor = setor or ["orçamento da pasta"]
    cita = [q for q, p in FORTE if re.search(p, n(texto)) and q not in setor]
    if setor:
        grupo = "setor"
    elif OPERACIONAL.search(alvo):
        grupo = "operacional"
    return {
        "data_iso": iso,
        "data_br": "/".join(reversed(iso.split("-"))),
        "extra": extra,
        "grupo": grupo,
        "titulo": titulo,
        "ementa": ementa,
        "orgao": (it.get("hierarchyStr") or "").replace("/", " • "),
        "url": it.get("url_oficial") or ("https://www.in.gov.br/web/dou/-/" + (it.get("urlTitle") or "")),
        "setor": setor,
        "cita": cita,
        "reforma": bool(REFORMA.search(alvo)),
        "veto": "partes vetadas" in n(texto),
    }, None


def coletar_aba_tributos(janela_dias: int = 30, data_ref: Optional[datetime.date] = None) -> Dict[str, Any]:
    """Atos da janela, do mais novo ao mais antigo. Rodar depois de obter_cards_dou_por_aba (que atualiza os índices)."""
    ref = data_ref or datetime.date.today()
    dias = [(ref - datetime.timedelta(days=k)).strftime("%d-%m-%Y") for k in range(janela_dias + 1)]
    pdfs, nao_lidas = _extras_pdf_da_janela(dias)
    atos: List[Dict[str, Any]] = []
    fora: Dict[str, int] = {}
    vistos = set()
    lidos = 0
    for d in dias:
        iso = "-".join(reversed(d.split("-")))
        for secao in ("do1", "do1e"):
            itens: List[Dict[str, Any]] = []
            arq = coletor_dou.PASTA_CACHE_DOU / f"dou_{d}_{secao}.json"
            if arq.exists():
                try:
                    dados = json.loads(arq.read_text(encoding="utf-8"))
                    itens = dados.get("itens") or [] if isinstance(dados, dict) else dados
                    lidos += bool(itens)
                except Exception as e:
                    nao_lidas.append(d)
                    print(f"   [Aviso Tributos] {arq.name}: {e}")
            if secao == "do1e":
                itens = itens + pdfs.get(d, [])
            for it in itens:
                ato, motivo = _montar_ato(it, iso, secao == "do1e")
                if motivo:
                    fora[motivo] = fora.get(motivo, 0) + 1
                if not ato:
                    continue
                chave = n(ato["titulo"]).replace(" ", "")
                if chave.startswith("retifica"):
                    chave += n(ato["ementa"])[:160]
                if chave in vistos:
                    continue
                vistos.add(chave)
                atos.append(ato)
    if not lidos:
        raise RuntimeError("nenhuma edição do Diário Oficial disponível na janela")
    atos.sort(key=lambda a: a["data_iso"], reverse=True)
    return {"atos": atos, "fora": fora, "nao_lidas": sorted(set(nao_lidas)), "janela_dias": janela_dias, "aviso": ""}


def obter_aba_tributos(janela_dias: int = 30, data_ref: Optional[datetime.date] = None) -> Dict[str, Any]:
    """Nunca derruba o radar: em falha, devolve a última leitura boa, com aviso."""
    arq = coletor_dou.PASTA_CACHE_DOU / "tributos_ultima_leitura.json"
    try:
        dados = coletar_aba_tributos(janela_dias, data_ref)
        dados["lido_em"] = datetime.datetime.now().strftime("%d/%m/%Y")
        arq.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
        return dados
    except Exception as e:
        print(f"   [Aviso Tributos] Falha ao montar a aba: {e}")
        try:
            dados = json.loads(arq.read_text(encoding="utf-8"))
            dados["aviso"] = f"Diário Oficial indisponível. Atos lidos até {dados.get('lido_em', '')}."
        except Exception:
            dados = {"atos": [], "fora": {}, "nao_lidas": [], "janela_dias": janela_dias, "aviso": "Diário Oficial indisponível."}
        return dados
