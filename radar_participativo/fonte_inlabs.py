"""
fonte_inlabs.py — Leitor oficial do Diário Oficial da União via INLABS (Imprensa Nacional).

Ação A-073:
- Autentica no INLABS exclusivamente via variáveis de ambiente INLABS_EMAIL e INLABS_SENHA
  (ou variáveis de usuário do Windows no registro HKCU\\Environment, em ambiente local).
- Nunca imprime, registra em log ou grava em cache e-mail, senha ou cookie de sessão.
- Baixa o arquivo ZIP da seção solicitada (DO1, DO2, DO3, DO1E, DO2E, DO3E).
- Lê os XMLs, junta continuações de atos longos (-1, -2, ..., -N) na ordem numérica certa
  e devolve os atos no mesmo formato do índice antigo do DOU, acrescido de `url_oficial`
  (= `pdfPage`), `texto_integral` e `origem_xml = True`.
"""

import datetime
import html as html_lib
import io
import os
import re
import time
import zipfile
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

import requests

URL_LOGIN = "https://inlabs.in.gov.br/logar.php"
URL_DOWNLOAD = "https://inlabs.in.gov.br/index.php?p="
CABECALHO_ORIGEM = "736372697074"

# Tamanho máximo do trecho inicial em `content` (compatível com o índice antigo; o texto completo fica em `texto_integral`)
MAX_CHARS_CONTENT = 600


class CredencialInlabsAusente(RuntimeError):
    """Levantada quando INLABS_EMAIL e/ou INLABS_SENHA não estão configuradas."""


class ErroLoginInlabs(RuntimeError):
    """Levantada quando a autenticação no INLABS falha."""


def ler_credencial(nome: str) -> str:
    """Lê a variável do ambiente do processo; se ausente, lê das variáveis de usuário do Windows."""
    valor = os.environ.get(nome, "")
    if valor and valor.strip():
        return valor.strip()
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as chave:
            valor_reg, _ = winreg.QueryValueEx(chave, nome)
            if isinstance(valor_reg, str) and valor_reg.strip():
                return valor_reg.strip()
    except Exception:
        pass
    return ""


def credenciais_disponiveis() -> bool:
    """Retorna True se INLABS_EMAIL e INLABS_SENHA estiverem preenchidas."""
    return bool(ler_credencial("INLABS_EMAIL") and ler_credencial("INLABS_SENHA"))


def normalizar_data_iso(data_str: str) -> str:
    """Converte DD-MM-AAAA, DD/MM/AAAA ou AAAA-MM-DD para AAAA-MM-DD."""
    s = (data_str or "").strip()
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d"):
        try:
            return datetime.datetime.strptime(s, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise ValueError(f"Formato de data inválido para INLABS: {data_str!r}")


def texto_limpo(html_texto: str) -> str:
    """Remove tags HTML e normaliza espaços e entidades sem alterar o conteúdo textual."""
    if not html_texto:
        return ""
    sem_tags = re.sub(r"<[^>]+>", " ", html_texto)
    sem_entidades = html_lib.unescape(sem_tags)
    return re.sub(r"\s+", " ", sem_entidades).strip()


def entrar_inlabs(sessao: requests.Session, timeout: int = 60) -> str:
    """Autentica no INLABS e retorna o cookie de sessão (nunca logado nem persistido)."""
    email = ler_credencial("INLABS_EMAIL")
    senha = ler_credencial("INLABS_SENHA")
    if not email or not senha:
        raise CredencialInlabsAusente("Variáveis INLABS_EMAIL e/ou INLABS_SENHA ausentes.")

    cabecalhos = {
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    try:
        resp = sessao.post(
            URL_LOGIN,
            data={"email": email, "password": senha},
            headers=cabecalhos,
            timeout=timeout,
        )
    except Exception as e:
        raise ErroLoginInlabs(f"Falha de rede no login do INLABS: {e}") from e

    cookie = sessao.cookies.get("inlabs_session_cookie")
    if not cookie:
        raise ErroLoginInlabs(f"Login recusado pelo INLABS (HTTP {resp.status_code}, sem cookie de sessão).")
    return cookie


# O INLABS aceita uma sessão por conta: um novo login (outra máquina ou outro robô) derruba o anterior,
# e o download passa a devolver a tela de login com HTTP 200 (A-120, 29/12/2026).
PAUSAS_SESSAO_ENCERRADA_S = (5, 15)


def classificar_resposta_nao_zip(texto: str) -> str:
    """Diz o que o INLABS devolveu no lugar do ZIP: sessão encerrada, arquivo inexistente, dia sem pasta ou desconhecido."""
    if "logar.php" in texto and "password" in texto:
        return "sessao_encerrada"
    if "Request Rejected" in texto:
        return "arquivo_inexistente"  # resposta do site para arquivo que não está na pasta do dia
    if "INLABS" in texto and "Modificado" in texto:
        return "dia_sem_pasta"
    return "resposta_inesperada"


def listar_arquivos_do_dia_inlabs(sessao: requests.Session, cookie: str, data_iso: str, timeout: int = 30) -> Optional[List[str]]:
    """Lista os arquivos da pasta do dia no INLABS. None = não foi possível ler a lista."""
    try:
        resp = sessao.get(
            f"{URL_DOWNLOAD}{data_iso}",
            headers={"Cookie": "inlabs_session_cookie=" + cookie, "origem": CABECALHO_ORIGEM},
            timeout=timeout,
        )
    except Exception:
        return None
    if resp.status_code != 200 or classificar_resposta_nao_zip(resp.text) != "dia_sem_pasta":
        return None
    marcas = (data_iso, data_iso.replace("-", "_"))
    return sorted({n for n in re.findall(r"dl=([\w.-]+)", resp.text) if n.startswith(marcas)})


def _pdfs_extras_da_secao(arquivos: Optional[List[str]], sec_upper: str) -> List[str]:
    """PDFs de edição extra da seção (ex.: DO1E -> '..._ASSINADO_do1_extra_D.pdf')."""
    if not arquivos or not sec_upper.endswith("E"):
        return []
    trecho = f"_{sec_upper[:-1].lower()}_extra_"
    return [a for a in arquivos if trecho in a and a.endswith(".pdf")]


def baixar_zip_inlabs(
    sessao: requests.Session,
    cookie: str,
    data_iso: str,
    secao: str = "DO1",
    timeout: int = 180,
) -> Tuple[Optional[bytes], str]:
    """Baixa o ZIP da seção e data informadas. Retorna (bytes_zip_ou_None, status_texto)."""
    sec = (secao or "DO1").strip().upper()
    url = f"{URL_DOWNLOAD}{data_iso}&dl={data_iso}-{sec}.zip"
    try:
        resp = sessao.get(
            url,
            headers={
                "Cookie": "inlabs_session_cookie=" + cookie,
                "origem": CABECALHO_ORIGEM,
            },
            timeout=timeout,
        )
    except Exception as e:
        return None, f"erro_rede: {e}"

    if resp.status_code == 404:
        return None, "HTTP 404 (edição ainda não publicada ou dia sem edição)"
    if resp.status_code != 200:
        return None, f"HTTP {resp.status_code}"
    if not resp.content or not resp.content.startswith(b"PK"):
        tipo = classificar_resposta_nao_zip(resp.content[:200_000].decode("utf-8", errors="replace"))
        return None, f"{tipo} ({len(resp.content)} bytes)"
    return resp.content, "ok"


def _chave_base_e_sequencia(nome_arquivo: str) -> Tuple[str, int]:
    """Extrai (base, numero_sequencia) de nomes como '515_20261125_24660552-10.xml'."""
    base_nome = nome_arquivo.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    stem = base_nome.rsplit(".", 1)[0]
    m = re.match(r"^(.*?)-(\d+)$", stem)
    if m:
        return m.group(1), int(m.group(2))
    return stem, 0


def _int_seguro(valor: Any, padrao: int = 0) -> int:
    try:
        return int(str(valor).strip())
    except Exception:
        return padrao


def ler_atos_do_zip_inlabs(conteudo_zip: bytes) -> Dict[str, Any]:
    """
    Lê os XMLs de um ZIP do INLABS, junta continuações de atos longos na ordem correta
    e retorna:
      - itens: lista de atos no formato compatível com o índice antigo do DOU + url_oficial + texto_integral
      - arquivos_xml: quantidade total de arquivos XML lidos
      - continuacoes_juntadas: quantidade de arquivos de continuação fundidos ao ato principal
    """
    grupos: Dict[str, List[Dict[str, Any]]] = {}
    ordem_grupos: List[str] = []
    arquivos_xml = 0

    with zipfile.ZipFile(io.BytesIO(conteudo_zip)) as zf:
        nomes_xml = sorted(n for n in zf.namelist() if n.lower().endswith(".xml"))
        arquivos_xml = len(nomes_xml)

        for nome in nomes_xml:
            try:
                raiz = ET.fromstring(zf.read(nome))
            except ET.ParseError:
                continue

            base_arq, seq_arq = _chave_base_e_sequencia(nome)
            for art in raiz.iter("article"):
                corpo = art.find("body")

                def _campo(tag: str) -> str:
                    el = corpo.find(tag) if corpo is not None else None
                    return (el.text or "") if el is not None else ""

                id_materia = (art.get("idMateria") or "").strip()
                chave_grupo = id_materia if id_materia else base_arq

                parte = {
                    "arquivo": nome,
                    "seq": seq_arq,
                    "id": (art.get("id") or "").strip(),
                    "idOficio": (art.get("idOficio") or "").strip(),
                    "idMateria": id_materia,
                    "name": (art.get("name") or "").strip(),
                    "pubName": (art.get("pubName") or "").strip(),
                    "artType": (art.get("artType") or "").strip(),
                    "pubDate": (art.get("pubDate") or "").strip(),
                    "artCategory": (art.get("artCategory") or "").strip(),
                    "numberPage": (art.get("numberPage") or "").strip(),
                    "pdfPage": (art.get("pdfPage") or "").strip(),
                    "editionNumber": (art.get("editionNumber") or "").strip(),
                    "identifica": texto_limpo(_campo("Identifica")),
                    "ementa": texto_limpo(_campo("Ementa")),
                    "titulo": texto_limpo(_campo("Titulo")),
                    "subtitulo": texto_limpo(_campo("SubTitulo")),
                    "texto": texto_limpo(_campo("Texto")),
                }
                if chave_grupo not in grupos:
                    grupos[chave_grupo] = []
                    ordem_grupos.append(chave_grupo)
                grupos[chave_grupo].append(parte)

    itens: List[Dict[str, Any]] = []
    continuacoes_juntadas = 0

    for chave in ordem_grupos:
        partes = grupos[chave]
        # Ordena numericamente: primeiro pela sequência do arquivo (-1, -2, ..., -10), depois página e id
        partes.sort(
            key=lambda p: (
                p["seq"],
                _int_seguro(p["numberPage"], 0),
                _int_seguro(p["id"], 0),
                p["arquivo"],
            )
        )
        principal = partes[0]
        qtd_cont = len(partes) - 1
        continuacoes_juntadas += qtd_cont

        # Junta o texto de todas as partes na ordem certa
        textos_partes = [p["texto"] for p in partes if p["texto"]]
        texto_integral = " ".join(textos_partes).strip()

        titulo_ato = principal["identifica"] or principal["name"]
        if not texto_integral:
            pedacos_fb = [x for x in (titulo_ato, principal["ementa"], principal["titulo"], principal["subtitulo"]) if x]
            texto_integral = " ".join(pedacos_fb).strip()

        hierarchy_str = principal["artCategory"]
        hierarchy_list = [seg.strip() for seg in hierarchy_str.split("/") if seg.strip()]

        id_ref = principal["idMateria"] or principal["id"] or chave
        url_title = f"inlabs-{id_ref}"
        url_oficial = principal["pdfPage"]

        # `content` preserva o formato compacto do índice antigo (~600 chars) para compatibilidade com filtros
        content = texto_integral[:MAX_CHARS_CONTENT].strip()

        itens.append({
            "pubName": principal["pubName"],
            "title": titulo_ato,
            "content": content,
            "artType": principal["artType"],
            "hierarchyStr": hierarchy_str,
            "hierarchyList": hierarchy_list,
            "hierarchyLevelSize": len(hierarchy_list),
            "numberPage": principal["numberPage"],
            "pubDate": principal["pubDate"],
            "editionNumber": principal["editionNumber"],
            "titulo": principal["titulo"],
            "subTitulo": principal["subtitulo"],
            "urlTitle": url_title,
            "url_oficial": url_oficial,
            "texto_integral": texto_integral,
            "idMateria": principal["idMateria"],
            "idOficio": principal["idOficio"],
            "continuacoes_juntadas": qtd_cont,
            "origem_xml": True,
        })

    return {
        "itens": itens,
        "arquivos_xml": arquivos_xml,
        "continuacoes_juntadas": continuacoes_juntadas,
    }


def coletar_secao_inlabs(
    data_str: str,
    secao: str = "do1",
    timeout_login: int = 60,
    timeout_download: int = 180,
    sessao: Optional[requests.Session] = None,
    cookie: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Fluxo completo de leitura de uma data/seção no INLABS.
    Não levanta exceção para erros operacionais: devolve dict padronizado com:
      - sucesso (bool)
      - fonte ("inlabs")
      - credencial_ausente (bool)
      - erro (str | None)
      - itens (list)
      - arquivos_xml (int)
      - continuacoes_juntadas (int)
    """
    data_iso = normalizar_data_iso(data_str)
    sec_upper = (secao or "do1").strip().upper()
    s = sessao or requests.Session()

    try:
        ck = cookie or entrar_inlabs(s, timeout=timeout_login)
    except CredencialInlabsAusente as e:
        return {
            "sucesso": False,
            "fonte": "inlabs",
            "credencial_ausente": True,
            "tipo_falha": "outro",
            "erro": str(e),
            "itens": [],
            "arquivos_xml": 0,
            "continuacoes_juntadas": 0,
        }
    except ErroLoginInlabs as e:
        return {
            "sucesso": False,
            "fonte": "inlabs",
            "credencial_ausente": False,
            "tipo_falha": "acesso",
            "erro": str(e),
            "itens": [],
            "arquivos_xml": 0,
            "continuacoes_juntadas": 0,
        }

    conteudo_zip, status_dl = baixar_zip_inlabs(s, ck, data_iso, secao=sec_upper, timeout=timeout_download)
    if cookie is None:
        for pausa in PAUSAS_SESSAO_ENCERRADA_S:
            if conteudo_zip or not status_dl.startswith("sessao_encerrada"):
                break
            time.sleep(pausa)
            try:
                s = requests.Session() if sessao is None else sessao
                ck = entrar_inlabs(s, timeout=timeout_login)
            except (CredencialInlabsAusente, ErroLoginInlabs):
                continue
            conteudo_zip, status_dl = baixar_zip_inlabs(s, ck, data_iso, secao=sec_upper, timeout=timeout_download)

    pdfs_sem_xml: List[str] = []
    if not conteudo_zip:
        if status_dl.startswith(("HTTP 401", "HTTP 403", "sessao_encerrada")):
            tipo_falha = "acesso"
        elif status_dl.startswith(("HTTP 404", "arquivo_inexistente", "dia_sem_pasta")):
            tipo_falha = "edicao_ausente"
        else:
            tipo_falha = "outro"
        if sec_upper.endswith("E") and status_dl.startswith("arquivo_inexistente"):
            # Só a lista do dia prova que a edição extra não existe; ela também revela a que saiu só em PDF
            arquivos = listar_arquivos_do_dia_inlabs(s, ck, data_iso)
            if arquivos is None or f"{data_iso}-{sec_upper}.zip" in arquivos:
                tipo_falha = "outro"
            pdfs_sem_xml = _pdfs_extras_da_secao(arquivos, sec_upper)
        return {
            "sucesso": False,
            "fonte": "inlabs",
            "credencial_ausente": False,
            "tipo_falha": tipo_falha,
            "erro": f"INLABS {data_iso} {sec_upper}: {status_dl}",
            "pdfs_sem_xml": pdfs_sem_xml,
            "itens": [],
            "arquivos_xml": 0,
            "continuacoes_juntadas": 0,
        }

    try:
        lido = ler_atos_do_zip_inlabs(conteudo_zip)
    except Exception as e:
        return {
            "sucesso": False,
            "fonte": "inlabs",
            "credencial_ausente": False,
            "tipo_falha": "outro",
            "erro": f"Falha ao ler XMLs do ZIP INLABS ({data_iso} {sec_upper}): {e}",
            "itens": [],
            "arquivos_xml": 0,
            "continuacoes_juntadas": 0,
        }

    if sec_upper.endswith("E") and not lido["itens"]:
        pdfs_sem_xml = _pdfs_extras_da_secao(listar_arquivos_do_dia_inlabs(s, ck, data_iso), sec_upper)

    return {
        "sucesso": True,
        "pdfs_sem_xml": pdfs_sem_xml,
        "fonte": "inlabs",
        "credencial_ausente": False,
        "tipo_falha": None,
        "erro": None,
        "itens": lido["itens"],
        "arquivos_xml": lido["arquivos_xml"],
        "continuacoes_juntadas": lido["continuacoes_juntadas"],
    }
