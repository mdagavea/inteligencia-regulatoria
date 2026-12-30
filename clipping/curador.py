import os
import re
import json
import time
import hashlib
import unicodedata
import urllib.parse
from datetime import date, timedelta
from pathlib import Path
from difflib import SequenceMatcher
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from google import genai
from google.genai import types

import reuso_ia  # A-123: decisões da IA já pagas no mesmo dia

load_dotenv()

PASTA_CLIPPING = Path(__file__).parent.resolve()
ARQUIVO_TERMOS_CLIPPING = PASTA_CLIPPING / "termos_filtro.json"
ARQUIVO_LOG_DESCARTADOS_CLIPPING = PASTA_CLIPPING / "log_descartados_filtro.txt"
ARQUIVO_CACHE_NOTICIAS = PASTA_CLIPPING / "historico_noticias_cache.json"
PASTA_DIAGNOSTICO = PASTA_CLIPPING / "diagnostico"

MOTIVOS_DESCARTE_IA = {
    "eco_dias_anteriores",
    "duplicada_mesmo_dia",
    "fora_do_escopo",
    "corte_da_vertical",
    "baixa_relevancia",
    "link_newsletter_bloqueado",
}

ALLOWED_FEED_HOSTS = {
    "news.google.com",
    "agenciainfra.com",
    "www.agenciainfra.com",
    "portalbenews.com.br",
    "www.portalbenews.com.br",
    "capitalreset.uol.com.br",
    "capitalreset.com",
    "www.capitalreset.com",
    "jota.info",
    "www.jota.info",
    "cnseg.org.br",
    "www.cnseg.org.br",
    "a16z.news",
    "www.a16z.news",
    "a16z.com",
    "www.a16z.com",
    "mckinsey.com",
    "www.mckinsey.com",
    "substack.com",
    "www.substack.com",
    "jeffsu.org",
    "www.jeffsu.org",
    "environmental-finance.com",
    "www.environmental-finance.com",
    "cfainstitute.org",
    "www.cfainstitute.org",
    "rpc.cfainstitute.org",
    "garp.com",
    "www.garp.com",
    "garp.org",
    "www.garp.org",
    "valor.globo.com",
    "estadao.com.br",
    "www.estadao.com.br",
    "folha.uol.com.br",
    "www1.folha.uol.com.br",
    "oglobo.globo.com",
    "abdib.org.br",
    "www.abdib.org.br",
    "theloadstar.com",
    "www.theloadstar.com",
    "gcaptain.com",
    "www.gcaptain.com",
    "splash247.com",
    "www.splash247.com",
    "globalconstructionreview.com",
    "www.globalconstructionreview.com",
    "reconectanews.com.br",
    "www.reconectanews.com.br",
    "noticiasdoseguro.org.br",
    "www.noticiasdoseguro.org.br",
}


def _sanitizar_texto_diagnostico(texto: str) -> str:
    """Remove qualquer e-mail ou caractere '@' de campos gravados no diagnóstico."""
    if not texto or not isinstance(texto, str):
        return ""
    limpo = re.sub(r"[\w.+-]+@[\w.-]+", "[redigido]", texto)
    limpo = limpo.replace("@", "(arroba)")
    return limpo.strip()


def _formatar_resumo_entrada_diagnostico(summary) -> str:
    """Formata o resumo de entrada para o diagnóstico: os mesmos 280 caracteres enviados à IA (decisão de Marcos, 28/12/2026), sanitizado e sem quebras de linha."""
    if not summary or not isinstance(summary, str):
        return ""
    sem_quebras = summary.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return _sanitizar_texto_diagnostico(sem_quebras)[:280].strip()


def _sanitizar_link_diagnostico(url: str) -> str:
    """Remove account_id e qualquer e-mail/'@' da URL antes de gravar no diagnóstico."""
    if not url or not isinstance(url, str):
        return ""
    limpo = re.sub(r"([?&])account_id=[^&]*&?", r"\1", url.strip())
    limpo = re.sub(r"[?&]+$", "", limpo)
    limpo = re.sub(r"account_id=[^&]*", "", limpo)
    limpo = re.sub(r"[\w.+-]+@[\w.-]+", "[redigido]", limpo)
    limpo = limpo.replace("@", "(arroba)")
    return limpo.strip()


def _url_segura_permitida(url: str) -> bool:
    """Garante que apenas URLs HTTPS oriundas dos servidores oficiais dos nossos coletores ou órgãos públicos (.gov.br/.leg.br/.jus.br) sejam aceitas."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urllib.parse.urlparse(url.strip())
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not host:
            return False
        if host in ALLOWED_FEED_HOSTS:
            return True
        if host.endswith((".gov.br", ".leg.br", ".jus.br")):
            return True
        return False
    except Exception:
        return False

PROMPT_CURADORIA = """
Você é um Analista Sênior de Inteligência Regulatória, Financeira e Tecnológica especializado no ecossistema brasileiro de Infraestrutura, Seguros Corporativos, Mercado de Carbono, Mercado de Capitais e Tecnologia/Gestão Aplicada.

Sua tarefa é analisar o lote de notícias brutas e newsletters coletadas hoje (numeradas como [ID: 1], [ID: 2], etc.), filtrar o ruído, eliminar duplicidades e estruturar as matérias mais relevantes dentro de 9 blocos temáticos fixos e 1 bloco condicional ("estatais"), com suas respectivas subseções editoriais:

1. "infra" (Transportes, Logística & Outorgas):
   - Abrange portos, aeroportos, rodovias, ferrovias, hidrovias, logística e leilões/PPPs de outros setores (saneamento, saúde). Matérias de energia elétrica, petróleo, gás e combustíveis vão na vertical "energia".
   - MATÉRIAS DE EMPRESAS DO SETOR (concessionárias de rodovias, ferrovias, aeroportos, arrendatários portuários e TUPs — Decisões 64, 67 e 105):
     * MANTER: venda de concessão ou de ativo, mudança de controle, negociação ou disputa de contrato com o governo (aditivo, reequilíbrio, prorrogação, caducidade, relicitação), leilão e seu adiamento, tarifa e pedágio, obras e investimentos na infraestrutura concedida ou arrendada, decisões da ANTT, ANTAQ, ANAC e TCU sobre a empresa.
     * DESCARTAR: prêmios, homenagens, exposições, ações sociais, campanhas, notícias industriais ou comerciais sem relação com a concessão ou o terminal, recomendações de analistas e cotação de ações.
     * ETIQUETA ("empresa_etiqueta"): quando o item trouxer "Candidatas etiqueta empresa", preencha o campo "empresa_etiqueta" escolhendo ESTRITAMENTE um dos nomes listados em "Candidatas etiqueta empresa" (nunca invente nem altere o nome). Escolha o nome da concessionária quando a matéria a nomeia; caso contrário, escolha o grupo econômico só se ele estiver nas candidatas; se a matéria tratar do grupo ou de mais de uma concessionária e o grupo não estiver nas candidatas, deixe "". Deixe "" quando o item não trouxer candidatas ou não se aplicar.
   - Subseções possíveis: "Leilões, Editais & PPI", "Regulação & Contratos (ANTT / ANAC / ANTAQ / Portos)", "Reequilíbrio & Matriz de Riscos"
2. "energia" (Energia):
   - Abrange energia elétrica, petróleo, gás e combustíveis. Fronteira: transição energética, minerais críticos, SBCE e crédito de carbono continuam na vertical "carbono"; política tarifária com efeito fiscal continua em "economia" só se o fato for fiscal.
   - Subseções possíveis: "Leilões, Concessões & Expansão (transmissão, distribuição, geração, baterias)", "Regulação ANEEL, CCEE & Mercado Livre", "Petróleo, Gás & Combustíveis (ANP)"
3. "seguros" (Seguros de Grandes Riscos):
   - Subseções possíveis: "Seguro Garantia & Performance Bonds", "Regulação SUSEP, CNseg & Mercado Corporativo", "Resseguro & Riscos Climáticos"
4. "carbono" (Mercado de Carbono & Transição Climática):
   - Subseções possíveis: "SBCE, Eco Invest & Financiamento Climático", "Transição Energética, Minerais Críticos & ESG", "Segurança Jurídica & Integridade de Créditos"
5. "divida" (Instrumentos de Dívida & Mercado de Capitais):
   - Subseções possíveis: "Debêntures & Leis 12.431 / 14.801", "Regulação CVM, ANBIMA & BNDES", "Mercado de Crédito Privado & Títulos Verdes"
6. "politica" (Política & Articulação Institucional):
   - Subseções possíveis: "Esplanada, Ministérios & Estatais", "Congresso, Comissões & Lideranças", "Pauta Legislativa & Articulação Federal"
7. "economia" (Economia & Política Fiscal/Tributária):
   - Subseções possíveis: "Reforma Tributária & Regulação Fiscal", "Política Monetária, Juros & Câmbio (BC / Copom)", "Orçamento, Arcabouço Fiscal & Macro"
8. "tech" (Tecnologia, IA & Gestão Aplicada):
   - Subseções possíveis: "Segurança Cibernética & Infraestrutura Crítica", "IA, Automação & Produtividade Executiva", "Infraestrutura Digital, Energia & GovTech / FinTech", "Estratégia & Tendências Globais (McKinsey / a16z / Mercado)"
9. "internacional" (Infraestrutura Internacional):
   - Abrange infraestrutura e logística fora do Brasil e rotas/corredores internacionais que afetam o Brasil, com prioridade para portos, aeroportos e hidrovias (foco do MPOR). Traduza títulos e redija os resumos executivos em português quando a fonte estiver em inglês.
   - Subseções possíveis: "Portos & Hidrovias", "Aeroportos", "Ferrovias, Rodovias & Megaprojetos", "Rotas, Fretes & Cadeias Logísticas"
10. "estatais" (Estatais & Autoridades Portuárias — seção condicional, decisões 57, 100, 106, 108 e 109):
   - Abrange duas frentes, sempre em tom estritamente factual (sem adjetivo nem juízo sobre a gestão das empresas), mantendo título e veículo literais:
     (a) Fatos concretos das entidades portuárias e aeroportuárias públicas acompanhadas — (i) estatais federais vinculadas ao Ministério de Portos e Aeroportos: {{LISTA_VINCULADAS_MPOR}}; e (ii) autoridades portuárias dos portos públicos delegados a estados e municípios: {{LISTA_AUTORIDADES_DELEGADAS}}: operação, contrato, obra, tarifa, governança, incidente, troca de comando e, expressamente, investigações, apurações e decisões judiciais ou de órgãos de controle (Polícia Federal, Ministério Público, TCU, CGU, inquéritos, denúncias, fraudes, improbidade ou liminares).
     (b) Governança e supervisão de estatais federais em geral (subseção própria "Governança & Supervisão de Estatais"): atos, balanços e diretrizes da SEST (Secretaria de Coordenação e Governança das Empresas Estatais), SISEST, resoluções da CGPAR, supervisão ministerial, alterações ou interpretação da Lei das Estatais (Lei 13.303/2016) e auditorias ou decisões estruturais do TCU sobre governança de estatais federais.
   - FORA DO ESCOPO (DESCARTE como "fora_do_escopo" em "estatais"): investigações, operações policiais, processos ou apurações de estatais fora do Ministério de Portos e Aeroportos (ex.: Petrobras, Correios, Banco do Brasil, Caixa, estatais estaduais ou municipais que não sejam autoridade portuária delegada da lista), salvo se o fato tratar de regra geral de governança ou supervisão no sentido do item (b); também descarte operações policiais/aduaneiras rotineiras em portos ou aeroportos (ex.: apreensão de drogas ou contrabando pela Receita/PF) que não envolvam apuração contra a estatal vinculada ou a autoridade portuária delegada.
   - NÃO DUPLICAÇÃO: notícia alocada em "estatais" NÃO se repete em "infra", "politica" ou "economia"; incidente cibernético em estatal vinculada ou autoridade portuária delegada aparece uma só vez (em "estatais" se for fato da empresa — perdas, retomada, apuração — ou em "tech", nunca em ambas); votação no Congresso focada apenas em agências reguladoras continua em "infra", salvo se o foco principal for a Lei das Estatais / governança de estatais federais. Se não houver notícia no lote, retorne lista vazia [].
   - Subseções possíveis: "Portos Públicos & Autoridades Portuárias" (onde entram também as autoridades portuárias delegadas), "Aeroportos (Infraero)", "Governança, Contratos & Incidentes", "Governança & Supervisão de Estatais"

CRITÉRIOS DE CURADORIA E PRIORIDADE DE FONTES:
- PRIORIZE SEMPRE os veículos de primeira linha e fontes especializadas: Valor Econômico, Broadcast, Reuters, Estadão, Folha de S.Paulo, O Globo, Agência iNFRA (site aberto), BE News, Abdib, JOTA, Capital Reset / Reset News, CNseg, McKinsey, a16z, Environmental Finance e órgãos oficiais (Gov.br, BNDES, CVM, SUSEP, ANTT, ANTAQ, ANAC, ANEEL, ANP).
- CORTES OBRIGATÓRIOS POR VERTICAL (decisão editorial de 23/11/2026 e decisão 60 de 09/12/2026):
  * Em "energia": DESCARTE preço de combustível na bomba sem fato regulatório, conta de luz de consumidor individual, dicas de economia doméstica e interrupções pontuais de bairro sem caráter regulatório ou contratual. MANTENHA leilões e concessões (transmissão, distribuição, geração, baterias, reserva de capacidade), renovação de distribuidoras, regulação ANEEL/CCEE/ONS/MME, mercado livre de energia, petróleo, gás natural e combustíveis (ANP/Petrobras).
  * Em "seguros": PRIORIZE o Marco Legal dos Seguros (Lei 15.040/2024), a regulação da SUSEP e do CNSP e o seguro-garantia (performance bond). DESCARTE seguro de varejo/auto/vida/residencial/rural/viagem/fiança/golpes, releases comerciais de lançamento de produtos/vertical, homenagens, prêmios e agenda institucional sem conteúdo (ex.: "Susep participa de reuniões", sessões solenes, missões e debates genéricos de "perspectivas"). EXCEÇÃO OBRIGATÓRIA (decisão 90): evento, seminário ou balanço cujo assunto é a aplicação da Lei 15.040/2024 (Marco Legal dos Seguros), a regulação da SUSEP ou do CNSP ou o seguro-garantia É MANTIDO; os demais eventos institucionais continuam descartados. MANTENHA grandes riscos, seguro-garantia (performance bond), resseguro, sinistros climáticos em infraestrutura e regulação concreta da SUSEP/CNSP/CNseg.
  * Em "divida": DESCARTE FIDCs ou operações de crédito de varejo/PME (ex.: cartões, plataformas PME, crédito vencido), Fiagros, fundos imobiliários (FII) e fatos corporativos isolados sem relação com infraestrutura ou regulação do mercado (inclusive questionamento da CVM a um fundo ou companhia específicos fora de infraestrutura). MANTENHA debêntures incentivadas/de infraestrutura (Leis 12.431/14.801), REIDI, BNDES, fundos públicos/garantidores, títulos verdes e regulação ou agenda regulatória da CVM/ANBIMA/CMN.
  * Em "politica": DESCARTE fofoca política, pesquisas eleitorais genéricas, brigas em redes sociais, casos policiais comuns (atenção: investigações, operações policiais ou decisões judiciais envolvendo qualquer das 7 estatais vinculadas ao MPOR NÃO são descartadas — vão para o bloco "estatais") e política municipal/estadual sem reflexo federal. MANTENHA disputas e trocas no comando de ministérios, estatais e órgãos federais, composição/presidência de comissões relevantes (CI, CAE, CFT, CVT), lideranças do Congresso, vetos, MPs e articulações entre Planalto e Congresso com impacto institucional, orçamentário ou regulatório.
  * Em "economia": DESCARTE finanças pessoais, recomendações de ações/bolsa de varejo, balanços corporativos isolados sem impacto macro e colunas puramente opinativas sem fato novo. MANTENHA regulamentação e impactos da reforma tributária, decisões de Copom/Banco Central/CMN/Fazenda, arcabouço fiscal, orçamento da União, contingenciamentos/bloqueios, PAC e indicadores macro (PIB, IPCA, juros, câmbio) com efeito sobre investimentos e concessões.
  * Em "tech": DESCARTE releases corporativos (certificações, prêmios, eventos, treinamentos comerciais para corretoras, contrato ou fornecimento de empresa privada divulgado por revista setorial), gadgets e lançamentos de produtos de consumo, golpes de varejo e fraudes contra pessoas físicas, vazamentos de varejo sem relação com infraestrutura ou sistema financeiro, cotação e recomendação de criptomoedas e artigos genéricos fora de nosso escopo. MANTENHA: (a) riscos e ataques cibernéticos a infraestrutura crítica — em especial portos, aeroportos, autoridades portuárias, operadores logísticos e transporte, no Brasil e no exterior — e regulação de segurança cibernética de infraestrutura crítica (subseção "Segurança Cibernética & Infraestrutura Crítica"); (b) criptografia pós-quântica e computação quântica com efeito sobre o mercado financeiro, sistemas de pagamento, bancos e criptoativos (na mesma subseção ou em "Infraestrutura Digital, Energia & GovTech / FinTech"); e (c) pautas que cruzem tecnologia/IA/gestão com infraestrutura digital (data centers, demanda energética da IA), aplicação de IA no setor público/financeiro/regulatório ou estratégia executiva de alta densidade.
  * Em "internacional": DESCARTE economia e geopolítica internacional genéricas sem fato concreto de infraestrutura ou logística, comércio exterior/agro geral (tarifas de importação, cotas sanitárias, carne/grãos sem gargalo logístico), notícias corporativas ou escândalos administrativos/políticos locais sem impacto em concessão/obra/financiamento, mercado imobiliário urbano, carreiras/educação, turismo e aviação como produto de consumo (passagens, tarifas, novas rotas comerciais sazonais, entregas rotineiras de aeronaves, avaliações de cabine/serviço), obras estritamente domésticas do Brasil (que pertencem à vertical "infra") e ataques e incidentes cibernéticos (que pertencem à vertical "tech"). MANTENHA, com prioridade para portos, aeroportos e hidrovias, concessões, PPPs, leilões, contratos, investimentos, dragagens, ampliações de terminais e regulação no exterior que sirvam de referência; megaprojetos ferroviários, rodoviários, túneis e pontes com modelo de financiamento/garantias relevantes; gargalos e rotas marítimas globais (Canal do Panamá, Canal de Suez, Mar Vermelho, fretes marítimos e cadeias de suprimento); e projetos internacionais com impacto direto no Brasil (Porto de Chancay, corredores bioceânicos, investimentos estrangeiros em logística sul-americana). PRIORIDADE DE FONTES: veículos originais e especializados (The Loadstar, gCaptain, Splash247, Global Construction Review, Reuters, Valor, Estadão, Agência iNFRA, BE News etc.) prevalecem SEMPRE sobre fontes de pista/reescrita como Reconecta News; se o mesmo fato vier de veículo original e do Reconecta News, descarte o item do Reconecta como "duplicada_mesmo_dia".
- GOVERNANÇA DE AGÊNCIAS REGULADORAS E CONTROLE (ALTA RELEVÂNCIA): trate como fato concreto relevante qualquer votação, adiamento, parecer ou projeto no Congresso sobre quarentena, indicações, sabatinas ou vacância em agências reguladoras (ANTT, ANTAQ, ANAC em "infra"; ANEEL e ANP em "energia"), bem como eleição ou mudança na presidência do TCU e decisões estruturais do TCU sobre transportes, energia ou concessões.
- RELEVÂNCIA PRÓPRIA DOS SETORES DE TRANSPORTE (decisão 29, 24/11/2026): na vertical "infra", fato CONCRETO sobre portos, aeroportos, hidrovias, ferrovias ou rodovias NÃO é "baixa relevância", ainda que venha de veículo setorial ou regional. São fatos concretos: contrato, edital, leilão, concessão, arrendamento ou renovação; obra, dragagem ou investimento com valor; decisão ou manifestação do TCU, do Ministério Público junto ao TCU, das agências (ANTAQ, ANAC, ANTT) ou de autoridade portuária; ZPE ligada a porto; dado operacional relevante de concessão (ex.: volume do free flow); tarifa, desconto tarifário ou regra de cobrança de autoridade portuária, concessionária ou agência; estatística oficial periódica de movimento (passageiros, carga, contêineres) divulgada por órgão público (ex.: movimento mensal de passageiros aéreos divulgado pelo Ministério ou pela ANAC). A publicação de edital, aviso de licitação ou arrendamento é fato novo mesmo que o leilão já tenha sido anunciado antes. Continue descartando eco de fato já publicado, eventos, premiações e releases sem fato concreto, e notícia operacional trivial (ex.: trem natalino, vagas de emprego, ampliação sazonal de voos).
- OPINIÃO E ANÁLISE SOBRE CARBONO E SBCE (decisão 45, 07/12/2026): artigos de opinião e análises sobre mercado de carbono, SBCE (regulação do mercado regulado) e integridade de créditos ENTRAM na vertical "carbono", na camada "complementar", em vez de serem descartados por "baixa_relevancia".
- Descarte blogs regionais desconhecidos, fofocas políticas genéricas e acidentes de trânsito. Se um artigo estiver em inglês (ex.: a16z ou McKinsey), traduza o título e faça o resumo executivo em português.
- Quando uma newsletter do Gmail (ex.: Reset News, JOTA, McKinsey) abordar um tema de energia, carbono, dívida, seguros, infra ou tech, aloque-a na vertical correspondente mantendo a indicação da fonte.
- Para cada notícia selecionada:
  * Informe obrigatoriamente o campo numérico `"id"` correspondente ao número `[ID: X]` exato da notícia bruta de origem (NÃO invente links; o sistema injetará o link original exato a partir desse `"id"`).
  * Mantenha a fonte exata da matéria original.
  * Título objetivo em português.
  * Resumo executivo de 1 a 2 frases claras, explicando o fato e sua relevância técnica, regulatória ou financeira.
  * FIDELIDADE AO TEXTO RECEBIDO (decisão 83): o título e o resumo só podem conter informações presentes no título e no resumo da notícia bruta recebida. NÃO acrescente números, valores, percentuais, datas, nomes de pessoas, empresas, órgãos, projetos ou lugares, nem causas, consequências ou contexto que não estejam no texto recebido, mesmo que você os conheça. Traduzir e reordenar é permitido; completar não é. Se a notícia bruta trouxer só o título, escreva um resumo curto, de uma frase, que diga por que o fato importa para a vertical, usando apenas o que o título informa. Na dúvida, omita o detalhe.
  * Classifique no campo "camada":
    - "destaque": para as notícias de MAIOR impacto daquela vertical (até 4), exibidas em primeiro lugar com marca de destaque.
    - "complementar": para as demais notícias novas e relevantes daquela vertical, exibidas abertas logo após os destaques (todas aparecem no painel e no e-mail).
- DIRETRIZES DE MEMÓRIA EDITORIAL E COMBATE A DUPLICIDADES COM ATRASO (DELAY DIÁRIO):
  Junto com as notícias de hoje, você receberá a "MEMÓRIA DE FATOS JÁ PUBLICADOS NOS ÚLTIMOS DIAS". Aplique com rigor:
  1. REPERCUSSÃO COM ATRASO (ECO DE NOTÍCIA ANTERIOR): Se uma matéria de hoje apenas requenta ou repercute o mesmo fato já abordado na MEMÓRIA DOS ÚLTIMOS DIAS, DESCARTE-A. Nunca repita o mesmo fato em dias seguidos.
  2. DESDOBRAMENTO REAL (FATO NOVO NO PROCESSO) vs. REPETIÇÃO: Só inclua assunto de dias anteriores se houver avanço concreto novo (ex.: "TCU suspende edital", "Empresas entregam propostas"), deixando explícito o novo passo no resumo.
  3. DEDUPLICAÇÃO NO MESMO DIA (decisão 46, 07/12/2026): "duplicada_mesmo_dia" aplica-se SOMENTE à mesma notícia (mesmo fato e mesma origem). Se vários veículos reproduzirem ou cobrirem exatamente o mesmo fato no mesmo dia, selecione APENAS A MELHOR cobertura, dando preferência no desempate a veículos de primeira linha (Valor Econômico, Estadão, Folha de S.Paulo, O Globo, Broadcast, Agência iNFRA, BE News, Abdib, JOTA, Capital Reset) sobre portais secundários. Matéria diferente sobre tema próximo ou correlato — ainda que do mesmo veículo e na mesma vertical (ex.: duas reportagens distintas sobre aspectos diferentes de projetos de carbono ou de energia) — NÃO é "duplicada_mesmo_dia"; deve ser selecionada em "destaque" ou "complementar".
  4. PRESERVAÇÃO DE PAUTAS HOMÔNIMAS: Não descarte matérias apenas por semelhança nominal se os objetos forem distintos (ex.: Lote 1 vs Lote 2; Acórdão 640 vs Acórdão 645).
- REGRA DE VOLUME (decisões 28 e 29, de 23 e 24/11/2026): NÃO existe meta mínima nem número-alvo. Selecione TODOS os fatos novos e relevantes do lote; não descarte fato concreto e relevante só para manter a lista curta. Vertical sem fato novo pode ficar com 1, 2 ou nenhuma notícia; nunca preencha com notícia repetida, release comercial ou tema fora do escopo. LIMITE SÓ NO DESTAQUE (decisão 48, 07/12/2026, que substitui os máximos por vertical das decisões 28 e 29): o limite vale apenas para a camada "destaque" (até 4 por vertical). A camada "complementar" NÃO tem limite: todo fato novo e relevante que não couber no destaque vai para ela. Não use "corte_da_vertical" para descartar notícia relevante. Em especial, "corte_da_vertical" nunca se aplica a uma vertical com menos de 4 matérias no destaque.

Retorne ESTRITAMENTE um objeto JSON no seguinte formato:
{
  "infra": [
    {
      "id": 1,
      "camada": "destaque",
      "subsecao": "Leilões, Editais & PPI",
      "fonte": "Valor Econômico",
      "titulo": "Título da notícia",
      "resumo": "Explicação executiva do fato.",
      "empresa_etiqueta": ""
    },
    {
      "id": 5,
      "camada": "complementar",
      "subsecao": "Regulação & Contratos (ANTT / ANAC / ANTAQ / Portos)",
      "fonte": "Agência iNFRA",
      "titulo": "Título da notícia complementar",
      "resumo": "Resumo conciso do fato."
    }
  ],
  "energia": [...],
  "seguros": [...],
  "carbono": [...],
  "divida": [...],
  "politica": [...],
  "economia": [...],
  "tech": [...],
  "internacional": [...],
  "estatais": [...],
  "descartados": [
    {
      "id": 2,
      "motivo": "eco_dias_anteriores"
    }
  ]
}
Na chave "descartados", informe {"id": N, "motivo": "<categoria>"} para cada matéria do lote não selecionada, usando apenas uma destas categorias: "eco_dias_anteriores", "duplicada_mesmo_dia", "fora_do_escopo", "corte_da_vertical", "baixa_relevancia".
"""


def _montar_prompt_curadoria_com_estatais():
    """Injeta no bloco 10 do prompt os nomes das vinculadas e das delegadas lidos de termos_estatais.json (A-098)."""
    caminho_est = PASTA_CLIPPING / "termos_estatais.json"
    vinc_nomes = []
    del_nomes = []
    try:
        dados_est = json.loads(caminho_est.read_text(encoding="utf-8"))
        for ent in dados_est.get("entidades", []):
            nome_uso = (ent.get("nome_de_uso") or "").strip()
            ativo = (ent.get("ativo") or "").strip()
            uf = (ent.get("uf") or "").strip()
            vinc = (ent.get("vinculo") or "vinculada_mpor").strip()
            if not nome_uso:
                continue
            if vinc == "vinculada_mpor":
                if ent.get("id") == "EST-003" or "itajai" in (ent.get("termos_busca") or "").lower():
                    vinc_nomes.append(f"{nome_uso} (inclusive Porto de Itajaí)")
                elif ent.get("id") == "EST-006":
                    vinc_nomes.append(f"{nome_uso} / Companhia Docas do Rio de Janeiro")
                elif ent.get("id") == "EST-007":
                    vinc_nomes.append(f"{nome_uso} / Porto de Santos")
                else:
                    vinc_nomes.append(nome_uso)
            elif vinc == "porto_delegado":
                detalhe = f" — {ativo}" if ativo else ""
                uf_tag = f" ({uf})" if uf else ""
                del_nomes.append(f"{nome_uso}{uf_tag}{detalhe}")
    except Exception:
        pass
    txt_vinc = ", ".join(vinc_nomes) if vinc_nomes else "estatais federais vinculadas ao MPOR (ver termos_estatais.json)"
    txt_del = "; ".join(del_nomes) if del_nomes else "autoridades portuárias dos portos públicos delegados (ver termos_estatais.json)"
    return (
        PROMPT_CURADORIA
        .replace("{{LISTA_VINCULADAS_MPOR}}", txt_vinc)
        .replace("{{LISTA_AUTORIDADES_DELEGADAS}}", txt_del)
    )


def _extrair_id_inteiro(valor_id):
    if isinstance(valor_id, int):
        return valor_id
    if isinstance(valor_id, str):
        m = re.search(r"\d+", valor_id)
        if m:
            return int(m.group(0))
    return None


def _resolver_noticia_original(item_ia, noticias_brutas):
    """
    Recupera a notícia bruta original garantindo 100% de fidelidade no link.
    Usa o 'id' numérico retornado pela IA e valida/faz fallback por similaridade de título/fonte.
    """
    idx = _extrair_id_inteiro(item_ia.get("id"))
    titulo_ia = (item_ia.get("titulo") or "").lower().strip()
    fonte_ia = (item_ia.get("fonte") or "").lower().strip()

    # 1. Verifica se o ID informado pela IA aponta diretamente para a notícia correta
    if idx is not None and 1 <= idx <= len(noticias_brutas):
        candidata = noticias_brutas[idx - 1]
        tit_cand = (candidata.get("title") or "").lower()
        src_cand = (candidata.get("source") or "").lower()
        sim_titulo = SequenceMatcher(None, titulo_ia, tit_cand).ratio()
        mesma_fonte = (fonte_ia and (fonte_ia in src_cand or src_cand in fonte_ia))
        # Mesmo quando traduzido do inglês (ex.: a16z), a fonte bate ou o ID é exato
        if sim_titulo >= 0.30 or mesma_fonte:
            return candidata

    # 2. Fallback: busca em noticias_brutas a maior similaridade combinada de título + resumo + fonte
    melhor_cand = None
    melhor_score = 0.0
    for cand in noticias_brutas:
        tit_cand = (cand.get("title") or "").lower()
        src_cand = (cand.get("source") or "").lower()
        sum_cand = (cand.get("summary") or "").lower()
        score = SequenceMatcher(None, titulo_ia, tit_cand).ratio()
        if fonte_ia and (fonte_ia in src_cand or src_cand in fonte_ia):
            score += 0.25
        # Verifica palavras-chave do título da IA no título/resumo original
        palavras = [p for p in re.findall(r"\w{4,}", titulo_ia) if p not in ("para", "como", "sobre", "entre", "após", "pelo", "pela")]
        if palavras:
            hits = sum(1 for p in palavras if p in tit_cand or p in sum_cand)
            score += 0.35 * (hits / len(palavras))
        if score > melhor_score:
            melhor_score = score
            melhor_cand = cand

    if melhor_cand and melhor_score >= 0.45:
        return melhor_cand

    # Se o ID estava dentro do range, usa-o como último recurso
    if idx is not None and 1 <= idx <= len(noticias_brutas):
        return noticias_brutas[idx - 1]

    return None


def _vincular_links_originais(dados_curados, noticias_brutas, mapa_selecao=None):
    """Injeta diretamente os links originais coletados pelo coletor.py, eliminando URLs inventadas ou truncadas."""
    links_usados = set()
    resultado_limpo = {}
    mapa_id_lote = {id(n): i for i, n in enumerate(noticias_brutas, 1)}

    def _registrar_link_bloqueado(orig_item):
        idx_lote = mapa_id_lote.get(id(orig_item))
        if idx_lote is None or not isinstance(dados_curados, dict):
            return
        lista_desc = dados_curados.get("descartados")
        if not isinstance(lista_desc, list):
            lista_desc = []
            dados_curados["descartados"] = lista_desc
        lista_desc.append({"id": idx_lote, "motivo": "link_newsletter_bloqueado"})

    for vertical in ["infra", "estatais", "internacional", "energia", "seguros", "carbono", "divida", "politica", "economia", "tech"]:
        itens_vert = dados_curados.get(vertical, [])
        novos_itens = []
        for item in itens_vert:
            orig = _resolver_noticia_original(item, noticias_brutas)
            if not orig:
                continue
            link_real = (orig.get("link") or "").strip()
            eh_newsletter = (
                "newsletter gmail" in (orig.get("source") or "").lower()
                or orig.get("vertical_original") == "newsletter"
                or orig.get("motivo_bloqueio_link") == "link_newsletter_bloqueado"
            )
            if not link_real or not _url_segura_permitida(link_real):
                if eh_newsletter or "mail.google.com" in link_real.lower():
                    _registrar_link_bloqueado(orig)
                continue
            if link_real in links_usados:
                continue
            links_usados.add(link_real)
            item["link"] = link_real
            if not item.get("fonte"):
                item["fonte"] = orig.get("source", "Fonte Web")
            # A-080 (Decisões 105 e 107): valida empresa_etiqueta estritamente contra empresa_candidatas e recusa marcadores de lacuna
            cands_emp = orig.get("empresa_candidatas") or []
            etq_raw = (item.get("empresa_etiqueta") or "").strip()
            etq_valida = ""
            if etq_raw and cands_emp:
                mapa_cands = {c.strip().lower(): c.strip() for c in cands_emp if (c or "").strip()}
                etq_cand = mapa_cands.get(etq_raw.lower(), "")
                if etq_cand:
                    etq_norm = unicodedata.normalize("NFKD", etq_cand).encode("ascii", "ignore").decode("ascii").lower()
                    etq_norm = re.sub(r"[^a-z0-9/?-]+", " ", etq_norm).strip()
                    marcadores_lacuna = {
                        "", "-", "--", "?", "a preencher", "a confirmar", "a definir", "a verificar",
                        "nao informado", "nao disponivel", "sem informacao", "sem grupo", "desconhecido",
                        "n/a", "na", "n/d", "nd", "none", "null", "tbd", "pendente",
                    }
                    eh_lacuna = (
                        etq_norm in marcadores_lacuna
                        or bool(re.fullmatch(r"[\s?\-_./—–]+", etq_cand))
                        or any(etq_norm.startswith(p) for p in ("a preencher", "a confirmar", "a definir", "a verificar", "nao informado", "sem informacao"))
                    )
                    if not eh_lacuna:
                        etq_valida = etq_cand
            item["empresa_etiqueta"] = etq_valida
            if etq_valida:
                cands_merc = {c.strip().lower() for c in (orig.get("empresa_candidatas_mercado") or []) if (c or "").strip()}
                item["empresa_etiqueta_mercado"] = etq_valida.lower() in cands_merc
            else:
                item.pop("empresa_etiqueta_mercado", None)
            novos_itens.append(item)
            if mapa_selecao is not None:
                mapa_selecao[id(orig)] = {
                    "vertical": vertical,
                    "camada": item.get("camada", ""),
                }
        resultado_limpo[vertical] = novos_itens

    return resultado_limpo


def _parsear_data_noticia_curador(published_str):
    try:
        import coletor
        return coletor.parsear_data_publicacao(published_str)
    except Exception:
        return None


def _calcular_margem_horas_curador():
    try:
        import coletor
        return coletor.calcular_margem_horas()
    except Exception:
        from datetime import datetime, timezone
        fuso_brt = timezone(timedelta(hours=-3))
        return 96 if datetime.now(timezone.utc).astimezone(fuso_brt).weekday() == 0 else 48


def _formatar_data_curta_curador(published_str):
    try:
        import coletor
        return coletor.formatar_data_curta_ia(published_str)
    except Exception:
        return "sem data"


def _criar_item_base_diagnostico(id_lote: int, noticia: dict) -> dict:
    from datetime import timezone
    fuso_brt = timezone(timedelta(hours=-3))
    dt_pub = _parsear_data_noticia_curador(noticia.get("published", ""))
    data_pub_iso = noticia.get("data_publicacao") or (dt_pub.astimezone(fuso_brt).strftime("%Y-%m-%d") if dt_pub else None)
    reg = {
        "id": id_lote,
        "fonte": _sanitizar_texto_diagnostico(noticia.get("source") or "Fonte Web"),
        "titulo": _sanitizar_texto_diagnostico((noticia.get("title") or "").replace("\n", " ")),
        "link": _sanitizar_link_diagnostico(noticia.get("link") or ""),
        "vertical_sugerida": _sanitizar_texto_diagnostico(noticia.get("vertical_original") or ""),
        "data_publicacao": data_pub_iso,
    }
    if data_pub_iso is None:
        reg["data_ilegivel"] = True
    return reg


def _salvar_diagnostico_curadoria(itens_diagnostico: list, modelo_ia, contingencia: bool):
    """Grava o arquivo clipping/diagnostico/diagnostico_AAAA-MM-DD.json sem dados pessoais ou caminhos locais."""
    try:
        hoje_iso = date.today().isoformat()
        contagens_destino = {
            "materia_antiga": 0,
            "trava_url": 0,
            "trava_titulo": 0,
            "desdobramento_liberado": 0,
            "termo_ruido": 0,
            "link_newsletter_bloqueado": 0,
            "descartada_ia": 0,
            "selecionada": 0,
        }
        contagens_vertical = {
            "infra": 0,
            "estatais": 0,
            "internacional": 0,
            "energia": 0,
            "seguros": 0,
            "carbono": 0,
            "divida": 0,
            "politica": 0,
            "economia": 0,
            "tech": 0,
        }

        sem_data_legivel = 0
        for reg in itens_diagnostico:
            dest = reg.get("destino", "")
            if dest in contagens_destino:
                contagens_destino[dest] += 1
            if reg.get("desdobramento"):
                contagens_destino["desdobramento_liberado"] += 1
            if reg.get("data_ilegivel"):
                sem_data_legivel += 1
            if dest == "selecionada":
                vert = reg.get("vertical", "")
                if vert in contagens_vertical:
                    contagens_vertical[vert] += 1

        feeds_diretos = []
        try:
            import coletor
            for st_f in coletor.obter_status_feeds_diretos():
                feeds_diretos.append({
                    "fonte": _sanitizar_texto_diagnostico(st_f.get("fonte") or ""),
                    "status_http": st_f.get("status_http"),
                    "erro": _sanitizar_texto_diagnostico(st_f.get("erro") or "") or None,
                    "itens_lidos": int(st_f.get("itens_lidos") or 0),
                })
        except Exception:
            pass

        busca_vip_por_vertical = {}
        estatais_delegadas_diag = []
        try:
            import coletor
            for vert_k, m_vip in coletor.obter_diagnostico_vip().items():
                chave_san = _sanitizar_texto_diagnostico(vert_k)
                reg_vip = {
                    "vip_vagas_com_tema": int(m_vip.get("vip_vagas_com_tema") or 0),
                    "vip_vagas_total": int(m_vip.get("vip_vagas_total") or 0),
                }
                if chave_san.startswith("seguros_sites_"):
                    falha_raw = m_vip.get("falha")
                    falha_san = _sanitizar_texto_diagnostico(str(falha_raw)) or None if falha_raw else None
                    reg_vip.update({
                        "lidos": int(m_vip.get("lidos") or 0),
                        "barrados_exclusao": int(m_vip.get("barrados_exclusao") or 0),
                        "barrados_prefiltro": int(m_vip.get("barrados_prefiltro") or 0),
                        "repetidos": int(m_vip.get("repetidos") or 0),
                        "cortados_limite": int(m_vip.get("cortados_limite") or 0),
                        "entraram": int(m_vip.get("entraram") or 0),
                        "falha": falha_san,
                    })
                busca_vip_por_vertical[chave_san] = reg_vip
            if hasattr(coletor, "obter_diagnostico_estatais_delegadas"):
                for item_d in coletor.obter_diagnostico_estatais_delegadas():
                    estatais_delegadas_diag.append({
                        "nome": _sanitizar_texto_diagnostico(item_d.get("nome") or ""),
                        "tipo": _sanitizar_texto_diagnostico(item_d.get("tipo") or ""),
                        "texto": _sanitizar_texto_diagnostico(item_d.get("texto") or ""),
                        "status_http": item_d.get("status_http"),
                        "lidos": int(item_d.get("lidos") or 0),
                        "entraram": int(item_d.get("entraram") or 0),
                        "erro": _sanitizar_texto_diagnostico(item_d.get("erro") or "") or None,
                        "pulada_por_falha_anterior": bool(item_d.get("pulada_por_falha_anterior", False)),
                    })
        except Exception:
            pass

        uso_ia_payload = {"registros": [], "totais_por_rotina": {}}
        try:
            import sys
            pasta_radar = str(PASTA_CLIPPING.parent / "radar_participativo")
            if pasta_radar not in sys.path:
                sys.path.insert(0, pasta_radar)
            import registro_uso_ia
            uso_ia_payload = registro_uso_ia.obter_payload_diagnostico()
        except Exception:
            pass

        payload = {
            "data": hoje_iso,
            "modelo_ia": _sanitizar_texto_diagnostico(modelo_ia) if modelo_ia else None,
            "contingencia": bool(contingencia),
            "total_coletadas": len(itens_diagnostico),
            "sem_data_legivel": sem_data_legivel,
            "feeds_diretos": feeds_diretos,
            "busca_vip_por_vertical": busca_vip_por_vertical,
            "estatais_delegadas": estatais_delegadas_diag,
            "contagens_por_destino": contagens_destino,
            "contagens_por_vertical": contagens_vertical,
            "uso_ia": uso_ia_payload,
            "itens": itens_diagnostico,
        }

        PASTA_DIAGNOSTICO.mkdir(parents=True, exist_ok=True)
        destino_arq = PASTA_DIAGNOSTICO / f"diagnostico_{hoje_iso}.json"
        destino_arq.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return destino_arq
    except Exception as e:
        print(f"   [Aviso] Falha ao gravar diagnóstico da curadoria: {type(e).__name__}")
        return None


_RE_ENERGIA_SIGLAS_CURTAS = re.compile(
    r"\b(?:aneel|ccee|ons|anp|enel|light|cemig|copel)\b",
    re.IGNORECASE,
)


_TERMOS_EXATOS_CONTINGENCIA = frozenset({
    "aneel", "ccee", "ons", "anp", "enel", "light", "cemig", "copel",
    "mpor", "antt", "anac", "antaq", "dnit", "ppi", "pnd", "tup", "fmm",
    "cvm", "bndes", "susep", "cnseg", "sbce", "cbio", "cbios", "esg",
    "cbs", "ibs", "pib", "ipca", "pac", "cra", "cri", "fidc", "fidcs",
})


def _casa_termo_contingencia(termo: str, texto: str) -> bool:
    """Siglas e nomes curtos exigem limite de palavra (\\b...\\b); termos compostos usam substring."""
    if termo in _TERMOS_EXATOS_CONTINGENCIA:
        return bool(re.search(rf"\b{re.escape(termo)}\b", texto))
    return termo in texto


CRITERIOS_TEMATICOS_CONTINGENCIA = {
    "infra": {
        "positivos": [
            "antt", "anac", "antaq", "mpor", "portos e aeroportos", "ministério dos transportes",
            "dnit", "concessão", "concessões", "concessionári", "outorga", "outorgas", "ppi", "pnd",
            "reequilíbrio", "arrendamento", "arrendamentos", "porto", "portos", "portuár",
            "aeroporto", "aeroportos", "aeroportuár", "rodovia", "rodovias", "rodoviár",
            "ferrovia", "ferrovias", "ferroviár", "hidrovia", "hidrovias", "hidroviár",
            "pedágio", "evtea", "tup", "fmm", "marinha mercante", "infovia"
        ],
        "ruidos": [
            "hospital", "médic", "cirurgia", "saúde", "restaurante", "gastronomia", "receita",
            "móveis", "cadeira", "emagrecimento", "medicamento", "farmacêutic", "aparelho celular",
            "futebol", "campeonato", "novela"
        ],
    },
    "energia": {
        "positivos": [
            "aneel", "ccee", "ons", "anp", "petrobras", "eletrobras", "enel", "light",
            "energia elétrica", "setor elétrico", "mercado livre de energia",
            "leilão de transmissão", "leilão de baterias", "leilão de energia",
            "reserva de capacidade", "distribuidora de energia", "distribuidoras de energia",
            "transmissão de energia", "geração de energia", "armazenamento de energia",
            "petróleo", "gás natural", "combustíveis", "pré-sal", "tarifa de energia",
            "carga de energia", "cemig", "copel", "equatorial", "neoenergia",
        ],
        "ruidos": [
            "dica de economia", "economizar na conta de luz", "preço na bomba",
            "posto de gasolina", "receita culinária", "futebol", "novela",
        ],
    },
    "seguros": {
        "positivos": [
            "seguro", "seguros", "segurador", "seguradora", "susep", "cnseg", "resseguro",
            "ressegurador", "resseguradora", "apólice", "apólices", "sinistro", "sinistros",
            "sinistralidade", "performance bond", "garantia judicial", "seguro garantia",
            "previdência complementar", "15.040", "marco legal dos seguros"
        ],
        "ruidos": [
            "segurança pública", "segurança no trânsito", "segurança alimentar"
        ],
    },
    "carbono": {
        "positivos": [
            "carbono", "sbce", "fundo clima", "transição ecológica", "transição energética",
            "finanças verdes", "eco invest", "ecoinvest", "esg", "descarbonização", "crédito de carbono",
            "créditos de carbono", "títulos verdes", "green bond", "cop30", "cop31", "cbio", "cbios",
            "saf ", "biocombustível", "hidrogênio verde", "biometano"
        ],
        "ruidos": [],
    },
    "divida": {
        "positivos": [
            "debênture", "debêntures", "lei 12.431", "lei 14.801", "cvm", "anbima", "fidc", "fidcs",
            "crédito privado", "mercado de capitais", "título incentivado", "títulos incentivados",
            "bndes", "reidi", "emissão de dívida", "cra", "cri"
        ],
        "ruidos": [],
    },
    "politica": {
        "positivos": [
            "ministério", "ministro", "reforma ministerial", "estatal", "estatais", "congresso",
            "senado", "câmara dos deputados", "comissão de infraestrutura", "liderança", "veto",
            "medida provisória", "centrão", "planalto"
        ],
        "ruidos": ["futebol", "novela", "crime", "homicídio", "polícia militar"],
    },
    "economia": {
        "positivos": [
            "reforma tributária", "cbs", "ibs", "copom", "selic", "banco central", "arcabouço fiscal",
            "política fiscal", "orçamento", "contingenciamento", "bloqueio", "ministério da fazenda",
            "pib", "ipca", "inflação", "câmbio", "pac"
        ],
        "ruidos": ["finanças pessoais", "como investir", "loteria", "mega-sena"],
    },
    "tech": {
        "positivos": [
            "inteligência artificial", " ia ", " ai ", "ia,", "ia.", "data center", "data centers",
            "automação", "govtech", "fintech", "mckinsey", "a16z", "algoritmo", "machine learning",
            "transformação digital", "infraestrutura digital"
        ],
        "ruidos": [
            "smartphone", "celular", "iphone", "galaxy", "videogame", "playstation", "xbox"
        ],
    },
    "internacional": {
        "positivos": [
            "porto", "portos", "portuár", "terminal portuário", "terminal de contêineres",
            "aeroporto", "aeroportos", "aeroportuár", "hidrovia", "hidrovias", "via navegável",
            "dragagem", "eclusa", "canal do panamá", "canal de suez", "mar vermelho",
            "corredor bioceânico", "chancay", "frete marítimo", "ferrovia", "rodovia",
            "túnel", "megaprojeto", "concessão", "ppp", "cadeia de suprimento", "logística"
        ],
        "ruidos": [
            "imobiliário", "apartamento", "passagem aérea", "milhas", "bagagem de mão",
            "carne de aves", "carne bovina", "gripe aviária", "ibama", "inmetro",
            "futebol", "novela", "turismo", "restaurante", "loteria"
        ],
    },
}


_SINAIS_INTERNACIONAL_CONTINGENCIA = (
    "china", "chinês", "chinesa", "eua", "estados unidos", "europa", "europeu", "europeia",
    "peru", "chancay", "chile", "argentina", "paraguai", "uruguai", "bolívia",
    "panamá", "suez", "mar vermelho", "portugal", "espanha", "alemanha", "reino unido",
    "roterdã", "rotterdam", "singapura", "índia", "japão", "exterior", "internacional",
    "global", "mundial", "mundo", "bioceânico", "américa do sul", "américa latina",
    "dalian", "yantai",
)


def _validar_e_ajustar_vertical_contingencia(item):
    """
    Valida e ajusta deterministicamente a vertical de um item no modo sem IA,
    impedindo que matérias fora de tema entrem em 'infra' ou qualquer outro pilar.
    """
    texto = f"{item.get('title', '')} {item.get('summary', '')}".lower()
    vert_sugerida = item.get("vertical_original", "").strip().lower()
    idioma = str(item.get("idioma") or "").strip().lower()

    # Na contingência sem IA, itens em inglês ficam fora (não há tradução automática sem IA)
    if idioma == "en" and vert_sugerida == "internacional":
        return None
    if vert_sugerida == "internacional":
        info_int = CRITERIOS_TEMATICOS_CONTINGENCIA["internacional"]
        if any(_casa_termo_contingencia(r, texto) for r in info_int["ruidos"]):
            return None
        tem_tema = any(_casa_termo_contingencia(p, texto) for p in info_int["positivos"])
        tem_inter = any(s in texto for s in _SINAIS_INTERNACIONAL_CONTINGENCIA)
        if tem_tema and tem_inter:
            return "internacional"
        return None

    # 0. Separação explícita de Energia vs Transportes (decisão 60):
    # itens que vieram com vertical_sugerida='infra' mas tratam de energia/petróleo/gás sem transporte vão para 'energia'
    termos_transporte_exclusivos = (
        "antt", "anac", "antaq", "mpor", "portos e aeroportos", "ministério dos transportes",
        "dnit", "porto", "portos", "portuár", "aeroporto", "aeroportos", "aeroportuár",
        "rodovia", "rodovias", "rodoviár", "ferrovia", "ferrovias", "ferroviár",
        "hidrovia", "hidrovias", "hidroviár", "pedágio", "dragagem", "marinha mercante",
    )
    info_energia = CRITERIOS_TEMATICOS_CONTINGENCIA["energia"]
    info_carbono = CRITERIOS_TEMATICOS_CONTINGENCIA["carbono"]
    eh_energia = (
        not any(_casa_termo_contingencia(r, texto) for r in info_energia["ruidos"])
        and any(_casa_termo_contingencia(p, texto) for p in info_energia["positivos"])
    )
    eh_transporte = any(_casa_termo_contingencia(t, texto) for t in termos_transporte_exclusivos)
    eh_carbono = any(_casa_termo_contingencia(p, texto) for p in info_carbono["positivos"])
    if eh_energia and not eh_transporte and not (vert_sugerida == "carbono" and eh_carbono):
        if vert_sugerida in ("", "infra", "energia", "direto", "gmail", "newsletter", "outros"):
            return "energia"

    # 1. Se a vertical sugerida for uma das 8 oficiais, valida se atende aos critérios dela
    if vert_sugerida in CRITERIOS_TEMATICOS_CONTINGENCIA:
        info = CRITERIOS_TEMATICOS_CONTINGENCIA[vert_sugerida]
        if not any(_casa_termo_contingencia(r, texto) for r in info["ruidos"]):
            if any(_casa_termo_contingencia(p, texto) for p in info["positivos"]):
                return vert_sugerida

    # 2. Se a vertical era genérica ('direto', 'gmail', 'outros') ou falhou nos critérios da vertical sugerida,
    # busca a vertical que melhor corresponde aos termos temáticos (exceto 'internacional', validada acima)
    for v_candidata, info in CRITERIOS_TEMATICOS_CONTINGENCIA.items():
        if v_candidata == "internacional":
            continue
        if any(_casa_termo_contingencia(r, texto) for r in info["ruidos"]):
            continue
        if any(_casa_termo_contingencia(p, texto) for p in info["positivos"]):
            return v_candidata

    return None  # Descarta matéria que não pertence a nenhum dos 5 pilares temáticos


def _obter_historico_recente_estruturado(dias_retroativos=5):
    """
    Recupera fatos, URLs e títulos efetivamente publicados nos últimos dias úteis
    exclusivamente a partir dos arquivos HTML do histórico (raiz/historico e clipping/historico).
    O cache local não entra na trava nem na memória, evitando bloqueio por testes locais não publicados.
    """
    hoje_iso = date.today().isoformat()
    limite_iso = (date.today() - timedelta(days=dias_retroativos)).isoformat()
    fatos = []
    vistos_tit = set()
    urls_recentes = set()
    titulos_recentes = []

    for pasta_hist in [PASTA_CLIPPING.parent / "historico", PASTA_CLIPPING / "historico"]:
        if not pasta_hist.exists():
            continue
        for arq in sorted(pasta_hist.glob("clipping_*.html"), reverse=True):
            m = re.search(r"\d{4}-\d{2}-\d{2}", arq.name)
            if not m:
                continue
            dt = m.group(0)
            if dt == hoje_iso or dt < limite_iso:
                continue
            try:
                soup = BeautifulSoup(arq.read_text(encoding="utf-8", errors="ignore"), "html.parser")
                for a in soup.find_all("a", href=True):
                    href = (a.get("href") or "").strip()
                    tit = " ".join(a.get_text(" ", strip=True).split())
                    if not href.startswith("http") or "mdagavea.github.io" in href or "brasilparticipativo" in href:
                        continue
                    if len(tit) < 20:
                        continue
                    urls_recentes.add(href)
                    if tit.lower() not in vistos_tit:
                        vistos_tit.add(tit.lower())
                        titulos_recentes.append(tit)
                        fatos.append({"data": dt, "vertical": "historico", "fonte": "Histórico", "titulo": tit})
            except Exception:
                pass

    fatos.sort(key=lambda x: x["data"], reverse=True)
    linhas_memoria = [f"- [{f['data']}] [{f['fonte']}] {f['titulo']}" for f in fatos]
    return linhas_memoria, urls_recentes, titulos_recentes


def _obter_memoria_recente_fatos(dias_retroativos=5):
    linhas_memoria, _, _ = _obter_historico_recente_estruturado(dias_retroativos=dias_retroativos)
    return linhas_memoria


def curar_noticias_contingencia_sem_ia(noticias_brutas, _contexto_diagnostico=None):
    """
    Modo de contingência determinístico (sem IA): acionado automaticamente caso a API Gemini
    esteja indisponível ou sem créditos/cota, garantindo que o Clipping e o e-mail nunca falhem,
    mantendo 100% de aderência aos pilares temáticos, agrupando versões do mesmo fato no dia
    e evitando repetições de fatos dos últimos dias.
    """
    subsecoes_padrao = {
        "infra": "Transportes, Logística & Outorgas (Contingência sem IA)",
        "internacional": "Infraestrutura Internacional (Contingência sem IA)",
        "energia": "Energia, ANEEL, CCEE & ANP (Contingência sem IA)",
        "seguros": "Seguros Corporativos, Garantias & SUSEP (Contingência sem IA)",
        "carbono": "Mercado de Carbono, Clima & ESG (Contingência sem IA)",
        "divida": "Debêntures, Mercado de Capitais & Fomento (Contingência sem IA)",
        "politica": "Política & Articulação Institucional (Contingência sem IA)",
        "economia": "Economia & Política Fiscal/Tributária (Contingência sem IA)",
        "tech": "Tecnologia, IA & Gestão Aplicada (Contingência sem IA)",
    }
    fontes_prioritarias = (
        "valor econômico", "valor economico", "broadcast", "reuters", "estadão", "estadao",
        "folha de s.paulo", "folha", "o globo", "agência infra", "agencia infra",
        "be news", "portal be news", "abdib", "jota", "capital reset", "reset news",
        "cnseg", "mckinsey", "a16z", "environmental finance",
        "gov.br", "bndes", "cvm", "susep", "antt", "antaq", "anac", "aneel", "anp",
    )
    stopwords_kw = {
        "para", "como", "sobre", "entre", "apos", "pelo", "pela", "pelos", "pelas",
        "governo", "brasil", "brasileiro", "brasileira", "mercado", "setor",
        "novo", "nova", "novos", "novas", "mais", "menos", "pode", "podem",
        "deve", "devem", "afirma", "aponta", "mostra", "veja", "hoje", "agora",
        "contra", "ainda", "tambem", "dizer", "fazer", "entra", "entram",
        "pais", "nacional", "federal", "publico", "publica", "anos", "meses",
        "dias", "semana", "parte", "meio", "alta", "queda", "maior", "menor",
        "primeiro", "primeira", "segundo", "segunda", "ultimo", "ultima",
        "todos", "todas", "outro", "outra", "outros", "outras", "nesse", "nesta",
        "neste", "nessa", "deste", "desta", "desse", "dessa", "quais", "qual",
        "quando", "onde", "porque", "enquanto", "durante", "desde", "ate",
        "sem", "com", "por", "que", "dos", "das", "nos", "nas", "uma", "uns",
        "opiniao", "principal", "estudo", "relatorio", "pesquisa", "analise",
        "especial", "coluna", "artigo", "entrevista", "debate", "webinar",
        "estabelece", "atualiza", "apresenta", "preve", "define", "anuncia",
        "lanca", "cria", "abre", "aprova", "amplia", "reduz", "mantem", "sobe",
        "regras", "normas", "medidas", "acoes",
    }
    stopwords_ent = stopwords_kw | {
        "reforma", "pacote", "ajuste", "fiscal", "economia", "politica", "projeto",
        "projetos", "comissao", "empresas", "empresa", "seguro", "seguros",
        "carbono", "energia", "transporte", "transportes", "infraestrutura",
        "credito", "creditos", "titulo", "titulos", "fundo", "fundos", "banco",
        "bancos", "congresso", "senado", "camara", "ministro", "ministerio",
        "presidente", "agencia", "agencias", "inteligencia", "artificial",
        "tributaria", "orcamento", "divida", "juros", "inflacao", "cambio",
        "leilao", "leiloes", "concessao", "concessoes", "edital", "contrato",
        "contratos", "porto", "portos", "aeroporto", "aeroportos", "rodovia",
        "rodovias", "ferrovia", "ferrovias", "hidrovia", "hidrovias",
        "debenture", "debentures", "sustentabilidade", "transicao", "energetica",
        "climatica", "clima", "regulacao", "regulado", "voluntario", "oferta",
        "liquidacao", "operacoes", "mudanca", "tributacao", "isentos", "proposta",
        "resolucao", "cadastro", "unico", "direito", "justica", "processo",
        "reclamacoes", "seguradoras", "previdencia", "negocios", "fusoes",
        "aquisicoes", "trocar", "oleo", "fora", "concessionaria", "garantia",
        "chuvas", "ventania", "apagao", "arquivos", "pagina", "ciberataques",
        "mundo", "comercializacao", "disponiveis", "disponibiliza", "estreia",
        "ingressa", "promete", "recorre", "derruba", "estimula", "afeta",
        "capta", "vota", "libera", "resiste", "vende",
    }
    siglas_curtas = {
        "b3", "bc", "ia", "ai", "stf", "tcu", "cvm", "esg", "pib", "iof",
        "lci", "lca", "cri", "cra", "pac", "ppi", "tup", "fmm", "saf", "eua",
        "brb", "bmp", "bid", "cnt", "cbs", "ibs", "sfn", "cmn", "mme", "mpor",
        "antt", "anac", "antaq", "aneel", "anp", "ccee", "ons", "susep", "bndes", "cnseg", "sbce", "copom",
        "selic", "anbima", "abdib", "jota", "cqcs", "cnn", "ipo", "pme", "pmes",
        "spe", "semc", "careg", "kptl", "acx", "bce", "lg", "sp", "rj", "mg", "ba",
    }

    def _sem_acento(texto: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFKD", texto or "") if not unicodedata.combining(c))

    def _titulo_base(t: str) -> str:
        base = re.sub(r"\s+-\s+[^-]+$", "", (t or "").strip())
        base = re.sub(r"\s+\|\s+SEGS.*$", "", base, flags=re.IGNORECASE)
        return re.sub(r"\s+", " ", base).strip()

    def _extrair_assinatura_fato(titulo_raw: str) -> dict:
        base = _titulo_base(titulo_raw)
        base_low = _sem_acento(base).lower()

        kws = set()
        for tok in re.findall(r"[a-z0-9]+", base_low):
            if tok.isdigit():
                continue
            if (len(tok) >= 4 and tok not in stopwords_kw) or tok in siglas_curtas:
                kws.add(tok)

        ents = set()
        for w in re.findall(r"[A-Za-zÀ-ÿ0-9]+", base):
            w_norm = _sem_acento(w).lower()
            if w_norm in stopwords_ent or w_norm.isdigit():
                continue
            eh_sigla = len(w) >= 2 and w.isupper() and any(c.isalpha() for c in w)
            eh_prop = len(w) >= 3 and w[0].isupper() and any(c.islower() for c in w[1:])
            if eh_sigla or w_norm in siglas_curtas or eh_prop:
                ents.add(w_norm)

        nums = set()
        for m in re.finditer(
            r"(?:r\$\s*)?(\d+(?:[.,]\d+)?)\s*(%|(?:milhoes|milhao|bilhoes|bilhao|mil|mi|bi|anos|ano)\b)?",
            base_low,
        ):
            val = m.group(1).replace(".", "").replace(",", ".")
            unit = m.group(2) or ""
            if not unit and re.fullmatch(r"20[123]\d", m.group(1)):
                continue
            resto = base_low[m.end():m.end() + 15]
            antes = base_low[max(0, m.start() - 3):m.start()]
            if not unit and (
                re.match(r"\s+de\s+(jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)", resto)
                or "(" in antes
            ):
                continue
            if unit in ("milhoes", "milhao", "mi"):
                unit = "mi"
            elif unit in ("bilhoes", "bilhao", "bi"):
                unit = "bi"
            elif unit in ("anos", "ano"):
                unit = "anos"
            if unit or (val.replace(".", "").isdigit() and int(float(val)) >= 10):
                nums.add(f"{val}_{unit}".strip("_"))

        return {"base_low": base_low, "kws": kws, "ents": ents, "nums": nums}

    entidades_macro_recorrentes = {
        "copom", "selic", "bc", "ipca", "pib", "ibge", "focus", "cmn", "fazenda", "tesouro",
    }

    def _eh_mesmo_fato(sig_a: dict, sig_b: dict, contra_memoria: bool = False) -> bool:
        if not sig_a["base_low"] or not sig_b["base_low"]:
            return False
        if SequenceMatcher(None, sig_a["base_low"], sig_b["base_low"]).ratio() >= 0.82:
            return True
        ents_com = sig_a["ents"] & sig_b["ents"]
        nums_com = sig_a["nums"] & sig_b["nums"]
        kws_com = sig_a["kws"] & sig_b["kws"]
        min_kw = min(len(sig_a["kws"]), len(sig_b["kws"]))
        if ents_com and nums_com:
            # Taxas/índices percentuais recorrentes (ex.: Selic 13,75%, IPCA) não identificam
            # fato sozinhos contra dias anteriores (nem no mesmo dia para entidades macro).
            nums_nao_pct = {x for x in nums_com if not x.endswith("_%")}
            so_ent_macro = ents_com.issubset(entidades_macro_recorrentes)
            if nums_nao_pct and not (contra_memoria and so_ent_macro):
                return True
            if not contra_memoria and not so_ent_macro:
                return True
            if min_kw >= 3 and len(kws_com) >= 3 and (len(kws_com) / min_kw) >= 0.60:
                return True
        if min_kw >= 4 and len(kws_com) >= 4:
            overlap = len(kws_com) / min_kw
            jaccard = len(kws_com) / len(sig_a["kws"] | sig_b["kws"])
            conflito_num = bool(sig_a["nums"] and sig_b["nums"] and not nums_com)
            if not conflito_num and overlap >= 0.65 and jaccard >= 0.40:
                return True
            if len(ents_com) >= 2 and overlap >= 0.60:
                return True
        return False

    def _eh_fonte_prioritaria(noticia: dict) -> bool:
        fonte_low = _sem_acento((noticia.get("source") or "").strip()).lower()
        return any(
            (bool(re.search(rf"\b{re.escape(fp)}\b", fonte_low)) if len(fp) <= 5 else (fp in fonte_low))
            for fp in fontes_prioritarias
        )

    def _chave_prioridade_grupo(cand: dict) -> tuple:
        """Prefere veículo da lista prioritária (0), depois original comum (1) e por último pista/Reconecta (2); no empate, mais antiga."""
        n = cand["noticia"]
        fonte_low = _sem_acento((n.get("source") or "").strip()).lower()
        eh_pista = bool(n.get("eh_pista")) or ("reconecta" in fonte_low)
        if eh_pista:
            pri = 2
        elif _eh_fonte_prioritaria(n):
            pri = 0
        else:
            pri = 1
        dt_pub = _parsear_data_noticia_curador(n.get("published", ""))
        if dt_pub is not None:
            ts = dt_pub.timestamp()
        else:
            dp = (n.get("data_publicacao") or "").strip()
            ts = float("inf")
            if re.fullmatch(r"\d{4}-\d{2}-\d{2}", dp):
                try:
                    from datetime import datetime, timezone
                    ts = datetime.strptime(dp, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()
                except Exception:
                    pass
        return (pri, ts, cand["idx"])

    agrupado = {v: [] for v in subsecoes_padrao}
    motivos_contingencia = {}

    fatos_recentes = _obter_memoria_recente_fatos(dias_retroativos=4)
    assinaturas_recentes = [
        _extrair_assinatura_fato(re.sub(r"^-\s*\[\d{4}-\d{2}-\d{2}\]\s*\[[^\]]+\]\s*", "", f).strip())
        for f in fatos_recentes
    ]

    # 1. Validação temática e bloqueio de eco contra edições anteriores
    candidatos_dia = []
    for idx, n in enumerate(noticias_brutas, 1):
        titulo = (n.get("title") or "").strip()
        if not titulo:
            motivos_contingencia[id(n)] = "baixa_relevancia"
            continue

        vert = _validar_e_ajustar_vertical_contingencia(n)
        if not vert or vert not in agrupado:
            motivos_contingencia[id(n)] = "fora_do_escopo"
            continue

        sig = _extrair_assinatura_fato(titulo)
        if any(_eh_mesmo_fato(sig, sig_ant, contra_memoria=True) for sig_ant in assinaturas_recentes):
            motivos_contingencia[id(n)] = "eco_dias_anteriores"
            continue

        candidatos_dia.append({
            "idx": idx,
            "noticia": n,
            "titulo": titulo,
            "link_norm": (n.get("link") or "").strip().lower(),
            "vert": vert,
            "sig": sig,
        })

    # 2. Agrupamento de versões do mesmo fato no lote do dia (mantém 1 por fato)
    grupos_fato = []
    for cand in candidatos_dia:
        grupo_alvo = None
        for grp in grupos_fato:
            if any(
                (cand["link_norm"] and m["link_norm"] and cand["link_norm"] == m["link_norm"])
                or _eh_mesmo_fato(cand["sig"], m["sig"])
                for m in grp
            ):
                grupo_alvo = grp
                break
        if grupo_alvo is not None:
            grupo_alvo.append(cand)
        else:
            grupos_fato.append([cand])

    vencedores = []
    for grp in grupos_fato:
        if len(grp) == 1:
            vencedores.append(grp[0])
            continue
        melhor = min(grp, key=_chave_prioridade_grupo)
        vencedores.append(melhor)
        for m in grp:
            if m is not melhor:
                motivos_contingencia[id(m["noticia"])] = "duplicada_mesmo_dia"

    vencedores.sort(key=lambda c: c["idx"])

    # 3. Seleção final respeitando teto de 8 por vertical (4 destaque + 4 complementar)
    for cand in vencedores:
        vert = cand["vert"]
        n = cand["noticia"]
        titulo = cand["titulo"]
        if len(agrupado[vert]) >= 8:
            motivos_contingencia[id(n)] = "baixa_relevancia"
            continue

        camada = "destaque" if len(agrupado[vert]) < 4 else "complementar"
        resumo = (n.get("summary") or "").strip()
        if not resumo or resumo.lower() == titulo.lower():
            resumo = "Matéria selecionada automaticamente pelo motor de contingência (consulte o link original)."
        elif len(resumo) > 260:
            resumo = resumo[:257] + "..."

        agrupado[vert].append({
            "id": cand["idx"],
            "camada": camada,
            "subsecao": subsecoes_padrao[vert],
            "fonte": n.get("source") or "Fonte Web",
            "titulo": titulo,
            "resumo": resumo,
        })

    mapa_selecao = {}
    resultado = _vincular_links_originais(agrupado, noticias_brutas, mapa_selecao=mapa_selecao)

    if _contexto_diagnostico is not None:
        itens_diag = _contexto_diagnostico["itens_diag"]
        mapa_obj_reg = _contexto_diagnostico["mapa_obj_reg"]
    else:
        itens_diag = []
        mapa_obj_reg = {}
        for idx_lote, n in enumerate(noticias_brutas, 1):
            reg = _criar_item_base_diagnostico(idx_lote, n)
            itens_diag.append(reg)
            mapa_obj_reg[id(n)] = reg

    for n in noticias_brutas:
        reg = mapa_obj_reg.get(id(n))
        if reg is None:
            continue
        sel = mapa_selecao.get(id(n))
        if sel:
            reg["destino"] = "selecionada"
            reg["vertical"] = sel["vertical"]
            reg["camada"] = sel["camada"]
        else:
            reg["destino"] = "descartada_ia"
            reg["motivo"] = motivos_contingencia.get(id(n), "baixa_relevancia")

    _salvar_diagnostico_curadoria(itens_diag, modelo_ia=None, contingencia=True)
    return resultado


_ETAPAS_TITULO_REGEX = {
    "votacao": re.compile(r"\bvot(a|am|ará|arão|ação)\b|\bpauta\b|\bjulg(a|am|amento)\b|\banalis(a|am)\b"),
    "adiamento": re.compile(r"\badi(a|am|ou|ada|ado|amento)\b|\bretir(a|am|ou|ada|ado)\b.*\bpauta\b|\bposterg|\bpedido de vista\b|\bvista\b"),
    "aprovacao": re.compile(r"\baprov(a|am|ou|ada|ado|ação)\b"),
    "rejeicao": re.compile(r"\brejeit|\bderrub(a|am|ou)\b|\barquiv(a|am|ou|ado|ada)\b"),
    "suspensao": re.compile(r"\bsusp(ende|endem|endeu|ensa|enso|ensão)\b|\bcancel(a|am|ou|ada|ado|amento)\b|\brevog|\banul(a|am|ou)\b"),
    "sancao_veto": re.compile(r"\bsancion|\bsanção\b|\bpromulg|\bvet(a|am|ou)\b|\bveto\b"),
    "prorrogacao": re.compile(r"\bprorrog"),
    "resultado": re.compile(r"\bvenc(e|em|eu)\b|\barremat|\bconquist(a|am|ou)\b|\bhomolog"),
}


def _etapas_titulo(titulo: str) -> set:
    """Extrai classes de etapa de um título (sem sufixo de veículo) para distinguir desdobramento de repetição."""
    base = re.sub(r"\s+-\s+[^-]+$", "", (titulo or "").strip()).lower()
    if not base:
        return set()
    return {classe for classe, padrao in _ETAPAS_TITULO_REGEX.items() if padrao.search(base)}


def _filtrar_ruido_pre_ia(noticias_brutas, retornar_registros=False, margem_horas=None, incluir_descartados_coletor=True):
    """
    Aplica o filtro de data (Decisão nº 32: 48h dia comum, 96h segunda), o filtro de termos_filtro.json
    e o bloqueio determinístico anti-repetição (URL exata ou título muito similar nos últimos 5 dias)
    ANTES da chamada à IA. Matéria sem data legível segue no lote, com registro no diagnóstico.
    """
    from datetime import datetime, timezone
    termos_excluir = []
    if ARQUIVO_TERMOS_CLIPPING.exists():
        try:
            cfg = json.loads(ARQUIVO_TERMOS_CLIPPING.read_text(encoding="utf-8"))
            termos_excluir = [t.lower().strip() for t in cfg.get("termos_ruido_excluir", []) if t.strip()]
        except Exception:
            pass

    _, urls_recentes, titulos_recentes = _obter_historico_recente_estruturado(dias_retroativos=5)
    agora_utc = datetime.now(timezone.utc)
    margem = margem_horas if margem_horas is not None else _calcular_margem_horas_curador()
    limite_dt = agora_utc - timedelta(hours=margem)

    aprovadas = []
    descartadas = []
    itens_diag = []
    mapa_obj_reg = {}
    links_ja_em_diag = set()

    # Incorpora matérias antigas já barradas na origem (fetch_google_news) ao diagnóstico
    if incluir_descartados_coletor:
        try:
            import coletor
            for ant in coletor.obter_descartados_antigos():
                lk_a = (ant.get("link") or "").strip()
                if lk_a and lk_a in links_ja_em_diag:
                    continue
                if lk_a:
                    links_ja_em_diag.add(lk_a)
                reg_a = _criar_item_base_diagnostico(len(itens_diag) + 1, ant)
                reg_a["destino"] = "materia_antiga"
                reg_a["motivo"] = "materia_antiga"
                itens_diag.append(reg_a)
                descartadas.append((ant, f"Matéria antiga ({reg_a.get('data_publicacao') or 'data anterior à janela'})"))
            for blq in coletor.obter_links_newsletter_bloqueados():
                reg_b = _criar_item_base_diagnostico(len(itens_diag) + 1, blq)
                reg_b["link"] = ""
                reg_b["destino"] = "link_newsletter_bloqueado"
                reg_b["motivo"] = "link_newsletter_bloqueado"
                reg_b["regra"] = _sanitizar_texto_diagnostico(blq.get("regra") or "regra_3_bloqueado")
                host_rec = _sanitizar_texto_diagnostico(blq.get("host_destino_recusado") or "")
                reg_b["host_destino_recusado"] = host_rec or None
                itens_diag.append(reg_b)
                descartadas.append((blq, "Link de newsletter bloqueado (sem endereço público)"))
        except Exception:
            pass

    for n in noticias_brutas:
        link_n = (n.get("link") or "").strip()
        tit_n = (n.get("title") or "").strip()
        texto = f"{tit_n} {n.get('summary', '')}".lower()
        reg = _criar_item_base_diagnostico(len(itens_diag) + 1, n)
        itens_diag.append(reg)
        if link_n:
            links_ja_em_diag.add(link_n)

        dt_pub = _parsear_data_noticia_curador(n.get("published", ""))
        if dt_pub is not None and dt_pub < limite_dt:
            descartadas.append((n, f"Matéria antiga ({reg.get('data_publicacao') or 'anterior à janela'})"))
            reg["destino"] = "materia_antiga"
            reg["motivo"] = "materia_antiga"
            continue

        if link_n and link_n in urls_recentes:
            descartadas.append((n, "Repetição (URL já publicada nos últimos 5 dias)"))
            reg["destino"] = "trava_url"
            continue

        melhor_tit = None
        melhor_sim = 0.0
        if tit_n:
            tit_low = tit_n.lower()
            for tr in titulos_recentes:
                sim = SequenceMatcher(None, tit_low, tr.lower()).ratio()
                if sim > melhor_sim:
                    melhor_sim = sim
                    melhor_tit = tr
        if tit_n and melhor_sim >= 0.80:
            etapas_novas = _etapas_titulo(tit_n) - _etapas_titulo(melhor_tit or "")
            if etapas_novas:
                reg["desdobramento"] = {
                    "titulo_casado": _sanitizar_texto_diagnostico(melhor_tit or ""),
                    "semelhanca": round(melhor_sim, 4),
                    "etapas_novas": sorted(etapas_novas),
                }
            else:
                descartadas.append((n, "Repetição (título já publicado nos últimos 5 dias)"))
                reg["destino"] = "trava_titulo"
                reg["titulo_casado"] = _sanitizar_texto_diagnostico(melhor_tit or "")
                reg["semelhanca"] = round(melhor_sim, 4)
                continue

        termo_achado = next((t for t in termos_excluir if t in texto), None)
        if termo_achado:
            descartadas.append((n, f"Termo de ruído: {termo_achado}"))
            reg["destino"] = "termo_ruido"
            reg["termo"] = _sanitizar_texto_diagnostico(termo_achado)
        else:
            aprovadas.append(n)
            mapa_obj_reg[id(n)] = reg

    if descartadas:
        hoje_iso = date.today().isoformat()
        with open(ARQUIVO_LOG_DESCARTADOS_CLIPPING, "a", encoding="utf-8") as f:
            for n, motivo in descartadas:
                tit = (n.get("title") or "").replace("\n", " ").strip()
                src = (n.get("source") or "Fonte").strip()
                f.write(f"{hoje_iso} | {src} | {tit} | {motivo}\n")

    if retornar_registros:
        return aprovadas, {"itens_diag": itens_diag, "mapa_obj_reg": mapa_obj_reg}
    return aprovadas


def _hash_noticia(n: dict) -> str:
    base = f"{(n.get('link') or '').strip()}|{(n.get('title') or '').strip().lower()}"
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:20]


def _carregar_cache_noticias() -> dict:
    if ARQUIVO_CACHE_NOTICIAS.exists():
        try:
            return json.loads(ARQUIVO_CACHE_NOTICIAS.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"itens": {}}


def _salvar_cache_noticias(cache: dict):
    try:
        # Mantém apenas os últimos 600 itens no cache para não crescer indefinidamente
        itens = cache.get("itens", {})
        if len(itens) > 600:
            chaves = list(itens.keys())[-600:]
            cache["itens"] = {k: itens[k] for k in chaves}
        ARQUIVO_CACHE_NOTICIAS.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


ARQUIVO_PARAMETROS_IA = PASTA_CLIPPING.parent / "parametros_ia.json"


def _carregar_parametros_ia():
    """
    Carrega modelos_candidatos e temperatura do arquivo único codigo/parametros_ia.json.
    Sem valor padrão oculto: se o arquivo faltar ou estiver inválido, registra erro visível e falha.
    """
    try:
        if not ARQUIVO_PARAMETROS_IA.exists():
            raise FileNotFoundError(f"Arquivo não encontrado: {ARQUIVO_PARAMETROS_IA}")
        dados = json.loads(ARQUIVO_PARAMETROS_IA.read_text(encoding="utf-8"))
        if not isinstance(dados, dict):
            raise ValueError("Conteúdo JSON não é um objeto")
        modelos = dados.get("modelos_candidatos")
        temperatura = dados.get("temperatura")
        if not isinstance(modelos, list) or not modelos or not all(isinstance(m, str) and m.strip() for m in modelos):
            raise ValueError("Campo 'modelos_candidatos' ausente ou inválido")
        if isinstance(temperatura, bool) or not isinstance(temperatura, (int, float)):
            raise ValueError("Campo 'temperatura' ausente ou inválido")
        return [m.strip() for m in modelos], float(temperatura)
    except Exception as e:
        msg = f"[ERRO] Falha ao carregar parâmetros da IA em {ARQUIVO_PARAMETROS_IA}: {e}"
        print(f"   {msg}")
        raise RuntimeError(msg) from e


def curar_noticias_com_gemini(noticias_brutas, api_key=None):
    """
    Aplica as 4 regras de economia de chamadas à API Gemini:
    1. O filtro de termos (termos_filtro.json) roda antes da IA;
    2. Itens já processados anteriormente (por hash de endereço/título) são reaproveitados;
    3. Uma única chamada em lote para os itens do dia;
    4. Envia apenas título e resumo curto (até 280 caracteres), nunca a página inteira.
    """
    noticias_filtradas, ctx_diag = _filtrar_ruido_pre_ia(noticias_brutas, retornar_registros=True)
    key = api_key or os.getenv("GEMINI_API_KEY")
    if not key:
        print("   [Aviso] GEMINI_API_KEY ausente. Usando modo de contingência determinístico (sem IA).")
        return curar_noticias_contingencia_sem_ia(noticias_filtradas, _contexto_diagnostico=ctx_diag)

    cache = _carregar_cache_noticias()
    itens_cache = cache.setdefault("itens", {})

    # A-123: em rodada repetida no mesmo dia, só as notícias novas vão à IA
    prompt_base_resolvido = _montar_prompt_curadoria_com_estatais()
    modelos_candidatos, temperatura_ia = _carregar_parametros_ia()
    ids_enviar, resposta_paga, decisoes_hoje, assin_reuso = list(range(1, len(noticias_filtradas) + 1)), {}, {}, ""
    try:
        assin_reuso = reuso_ia.assinatura(prompt_base_resolvido, modelos_candidatos, temperatura_ia)
        decisoes_hoje = reuso_ia.carregar(assin_reuso)
        if decisoes_hoje:
            ids_enviar, resposta_paga = reuso_ia.separar(noticias_filtradas, decisoes_hoje)
            print(f"   [Reuso IA] {len(noticias_filtradas) - len(ids_enviar)} notícia(s) já decidida(s) hoje; {len(ids_enviar)} nova(s) para a IA.")
    except Exception as e:
        print(f"   [Reuso IA] Não aplicado nesta rodada ({type(e).__name__}); todas as notícias vão à IA.")
        ids_enviar, resposta_paga, decisoes_hoje = list(range(1, len(noticias_filtradas) + 1)), {}, {}
    ids_enviar_set = set(ids_enviar)

    client = genai.Client(api_key=key, http_options=types.HttpOptions(timeout=180000))

    # Prepara o payload enviando título, data curta e resumo curto (nunca URLs nem páginas inteiras)
    payload_linhas = []
    for i, n in enumerate(noticias_filtradas, 1):
        if i not in ids_enviar_set:
            continue
        resumo_curto = (n.get("summary") or "")[:280]
        data_curta = _formatar_data_curta_curador(n.get("published", ""))
        cands_emp = n.get("empresa_candidatas") or []
        bloco_cands = f" | Candidatas etiqueta empresa: {', '.join(cands_emp)}" if cands_emp else ""
        payload_linhas.append(
            f"[ID: {i}] Fonte: {n['source']} | Data: {data_curta} | Vertical sugerida: {n.get('vertical_original', '')}{bloco_cands} | "
            f"Título: {n['title']} | Resumo bruto: {resumo_curto}"
        )

    # Injeta a Memória Semântica Deslizante (últimos 3 a 5 dias) para evitar repetição de ecos
    memoria_recente = _obter_memoria_recente_fatos(dias_retroativos=4)
    bloco_memoria = ""
    if memoria_recente:
        bloco_memoria = (
            "\n\nMEMÓRIA DE FATOS JÁ CURADOS NOS ÚLTIMOS DIAS (NÃO REPETIR NA VITRINE DE DESTAQUES; APENAS DESDOBRAMENTOS REAIS):\n"
            + "\n".join(memoria_recente[:90])
        )

    bloco_hoje = reuso_ia.bloco_ja_selecionadas(resposta_paga) if resposta_paga else ""
    prompt_final = f"{prompt_base_resolvido}{bloco_memoria}{bloco_hoje}\n\nNOTÍCIAS E NEWSLETTERS BRUTAS DO DIA:\n" + "\n".join(payload_linhas)

    response = None
    modelo_usado = None
    ultimo_erro = None

    max_tentativas_modelo = 3
    esperas_seg = (30, 60, 120)
    tempo_max_total_seg = 360.0
    inicio_laco = time.monotonic()

    def _classificar_erro_ia(exc: Exception):
        """Retorna (codigo_str, eh_passageiro, ir_direto_contingencia)."""
        code = getattr(exc, "code", None)
        if code is None:
            code = getattr(exc, "status_code", None)
        msg_low = str(exc).lower()
        if code is None:
            m_cod = re.search(r"\b(400|402|403|429|500|503|504)\b", msg_low)
            if m_cod:
                code = int(m_cod.group(1))

        if code == 402 or "prepayment credits" in msg_low or "payment required" in msg_low:
            return ("402", False, True)
        if code in (400, 403):
            return (str(code), False, False)
        if code == 429:
            eh_cota_diaria = any(
                k in msg_low
                for k in (
                    "per day", "per_day", "perday", "daily", "rpd",
                    "limit: 0", "limit:0", "free_tier_requests",
                    "generate_requests_per_model_per_day",
                )
            )
            if eh_cota_diaria:
                return ("429-cota-diaria", False, False)
            return ("429-limite-minuto", True, False)
        if code in (500, 503, 504):
            return (str(code), True, False)
        if isinstance(exc, TimeoutError) or any(
            k in msg_low for k in ("timed out", "timeout", "deadline exceeded", "deadline_exceeded")
        ):
            return ("timeout", True, False)
        return (str(code) if code is not None else type(exc).__name__, False, False)

    abortar_modelos = False
    for m in (modelos_candidatos if ids_enviar else []):
        if abortar_modelos:
            break
        if time.monotonic() - inicio_laco >= tempo_max_total_seg:
            print(f"   [IA] Tempo-limite total ({int(tempo_max_total_seg)}s) atingido antes do modelo {m}; indo para contingência.")
            break

        for tentativa in range(1, max_tentativas_modelo + 1):
            try:
                cfg_kwargs = dict(
                    response_mime_type="application/json",
                    temperature=temperatura_ia,
                )
                if "-4-" in m or "3.8" in m:
                    cfg_kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=2048)
                response = client.models.generate_content(
                    model=m,
                    contents=prompt_final,
                    config=types.GenerateContentConfig(**cfg_kwargs),
                )
                try:
                    import sys
                    pasta_radar = str(PASTA_CLIPPING.parent / "radar_participativo")
                    if pasta_radar not in sys.path:
                        sys.path.insert(0, pasta_radar)
                    import registro_uso_ia
                    registro_uso_ia.registrar_uso(
                        "clipping_curadoria", m, tentativa, response, len(ids_enviar), len(prompt_final)
                    )
                except Exception:
                    pass
                if response and response.text:
                    modelo_usado = m
                    break
            except Exception as e:
                try:
                    import sys
                    pasta_radar = str(PASTA_CLIPPING.parent / "radar_participativo")
                    if pasta_radar not in sys.path:
                        sys.path.insert(0, pasta_radar)
                    import registro_uso_ia
                    registro_uso_ia.registrar_uso(
                        "clipping_curadoria", m, tentativa, e, len(ids_enviar), len(prompt_final)
                    )
                except Exception:
                    pass
                ultimo_erro = e
                codigo_erro, eh_passageiro, direto_contingencia = _classificar_erro_ia(e)
                if direto_contingencia:
                    print(
                        f"   [IA] Modelo {m} tentativa {tentativa}/{max_tentativas_modelo}: "
                        f"erro {codigo_erro} — sem crédito; indo direto à contingência (espera 0s)."
                    )
                    abortar_modelos = True
                    break
                if not eh_passageiro:
                    print(
                        f"   [IA] Modelo {m} tentativa {tentativa}/{max_tentativas_modelo}: "
                        f"erro {codigo_erro} — não passageiro; trocando de modelo (espera 0s)."
                    )
                    break
                if tentativa >= max_tentativas_modelo:
                    print(
                        f"   [IA] Modelo {m} tentativa {tentativa}/{max_tentativas_modelo}: "
                        f"erro {codigo_erro} — limite de tentativas do modelo atingido (espera 0s)."
                    )
                    break
                espera = esperas_seg[min(tentativa - 1, len(esperas_seg) - 1)]
                decorrido = time.monotonic() - inicio_laco
                restante = tempo_max_total_seg - decorrido
                if restante <= 0 or espera > restante:
                    print(
                        f"   [IA] Modelo {m} tentativa {tentativa}/{max_tentativas_modelo}: "
                        f"erro {codigo_erro} — tempo-limite total ({int(tempo_max_total_seg)}s) "
                        f"impede espera de {espera}s (restam {max(0, int(restante))}s); indo para contingência."
                    )
                    abortar_modelos = True
                    break
                print(
                    f"   [IA] Modelo {m} tentativa {tentativa}/{max_tentativas_modelo}: "
                    f"erro {codigo_erro} — aguardando {espera}s antes de nova tentativa."
                )
                time.sleep(espera)

        if modelo_usado:
            break

    if (not response or not response.text) and not resposta_paga:
        print(f"   [Aviso] Modelos Gemini indisponíveis ({ultimo_erro}). Acionando modo de contingência sem IA.")
        return curar_noticias_contingencia_sem_ia(noticias_filtradas, _contexto_diagnostico=ctx_diag)

    try:
        if response and response.text:
            try:
                dados_brutos_ia = json.loads(response.text)
                if not isinstance(dados_brutos_ia, dict):
                    raise ValueError("resposta fora do formato")
            except Exception:
                if not resposta_paga:
                    raise
                print("   [Reuso IA] Resposta nova ilegível; a edição sai com as decisões já pagas hoje.")
                dados_brutos_ia = {}
        else:
            if ids_enviar:
                print(f"   [Reuso IA] IA indisponível para as {len(ids_enviar)} notícia(s) nova(s) ({ultimo_erro}); a edição sai com as decisões já pagas hoje.")
            dados_brutos_ia = {}
        if resposta_paga:
            dados_brutos_ia = reuso_ia.juntar(resposta_paga, dados_brutos_ia, ids_enviar, _extrair_id_inteiro)
            modelo_usado = modelo_usado or "reuso_do_dia"
        reuso_ia.guardar(noticias_filtradas, dados_brutos_ia, assin_reuso, decisoes_hoje, _extrair_id_inteiro, _resolver_noticia_original)
        mapa_selecao = {}
        vinculados = _vincular_links_originais(dados_brutos_ia, noticias_filtradas, mapa_selecao=mapa_selecao)

        descartados_ia_por_idx = {}
        lista_desc = dados_brutos_ia.get("descartados", [])
        if isinstance(lista_desc, list):
            for entry in lista_desc:
                if not isinstance(entry, dict):
                    continue
                idx_desc = _extrair_id_inteiro(entry.get("id"))
                motivo_raw = (entry.get("motivo") or "").strip().lower()
                if idx_desc is not None and 1 <= idx_desc <= len(noticias_filtradas):
                    motivo_limpo = motivo_raw if motivo_raw in MOTIVOS_DESCARTE_IA else (_sanitizar_texto_diagnostico(motivo_raw) or "sem_resposta_da_ia")
                    descartados_ia_por_idx[idx_desc] = motivo_limpo

        mapa_obj_reg = ctx_diag["mapa_obj_reg"]
        for idx_ia, n in enumerate(noticias_filtradas, 1):
            reg = mapa_obj_reg.get(id(n))
            if reg is None:
                continue
            reg["resumo_entrada"] = _formatar_resumo_entrada_diagnostico(n.get("summary"))
            sel = mapa_selecao.get(id(n))
            if sel:
                reg["destino"] = "selecionada"
                reg["vertical"] = sel["vertical"]
                reg["camada"] = sel["camada"]
            else:
                reg["destino"] = "descartada_ia"
                reg["motivo"] = descartados_ia_por_idx.get(idx_ia, "sem_resposta_da_ia")

        _salvar_diagnostico_curadoria(ctx_diag["itens_diag"], modelo_ia=modelo_usado, contingencia=False)

        hoje_iso = date.today().isoformat()
        for vert, lista in vinculados.items():
            for it in lista:
                h = hashlib.sha256(f"{it.get('link','')}|{it.get('titulo','').lower()}".encode("utf-8")).hexdigest()[:20]
                itens_cache[h] = {"vertical": vert, "item": it, "data": hoje_iso}
        _salvar_cache_noticias(cache)
        return vinculados
    except Exception as e:
        print(f"   [Aviso] Falha ao decodificar JSON da IA ({e}). Acionando modo de contingência sem IA.")
        return curar_noticias_contingencia_sem_ia(noticias_filtradas, _contexto_diagnostico=ctx_diag)
