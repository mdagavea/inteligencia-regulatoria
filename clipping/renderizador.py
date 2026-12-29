import os
import re
from datetime import datetime

# Aviso de projeto piloto (exibido na pagina, no e-mail e no radar): faixa no topo = so a 1a frase; texto completo no rodape.
AVISO_PILOTO_FRASE = "Projeto piloto de inteligência regulatória, em fase de testes."
AVISO_PILOTO_TEXTO = (
    "Projeto piloto de inteligência regulatória, em fase de testes. Compilação automatizada de notícias e documentos de acesso público. Os resumos podem ser gerados com apoio de inteligência artificial e estão sujeitos a erros. Este conteúdo não representa posição ou opinião oficial do Ministério de Portos e Aeroportos (MPOR) nem de suas unidades e não substitui a consulta às fontes originais, indicadas em cada item."
)

# Ícones SVG dos medalhões circulares (inspirados no padrão visual DECON/MPOR)
MEDALHOES_SVG = {
    "infra": """<svg viewBox="0 0 100 100" width="44" height="44">
      <circle cx="50" cy="50" r="47" fill="#FFFBF3" stroke="#CDB892" stroke-width="2"/>
      <circle cx="50" cy="50" r="41" fill="#1F3A5F"/>
      <circle cx="50" cy="50" r="35.5" fill="none" stroke="#FFF8EC" stroke-opacity=".4" stroke-width="1.3" stroke-dasharray="2.5 3.5"/>
      <g fill="none" stroke="#FFF8EC" stroke-width="4.8" stroke-linecap="round" stroke-linejoin="round">
        <circle cx="50" cy="27" r="6"/><path d="M50 33 V75"/><path d="M38 42 H62"/>
        <path d="M28 58 C30 74 70 74 72 58"/><path d="M24 62 L28 56 L34 61"/><path d="M76 62 L72 56 L66 61"/>
      </g>
    </svg>""",
    "estatais": """<svg viewBox="0 0 100 100" width="44" height="44">
      <circle cx="50" cy="50" r="47" fill="#FFFBF3" stroke="#CDB892" stroke-width="2"/>
      <circle cx="50" cy="50" r="41" fill="#7A5230"/>
      <circle cx="50" cy="50" r="35.5" fill="none" stroke="#FFF8EC" stroke-opacity=".4" stroke-width="1.3" stroke-dasharray="2.5 3.5"/>
      <g fill="none" stroke="#FFF8EC" stroke-width="4.4" stroke-linecap="round" stroke-linejoin="round">
        <rect x="30" y="34" width="40" height="38" rx="2"/>
        <path d="M25 72 H75"/><path d="M40 44 H46"/><path d="M54 44 H60"/><path d="M40 54 H46"/><path d="M54 54 H60"/><path d="M46 72 V62 H54 V72"/>
      </g>
    </svg>""",
    "internacional": """<svg viewBox="0 0 100 100" width="44" height="44">
      <circle cx="50" cy="50" r="47" fill="#FFFBF3" stroke="#CDB892" stroke-width="2"/>
      <circle cx="50" cy="50" r="41" fill="#1E5C78"/>
      <circle cx="50" cy="50" r="35.5" fill="none" stroke="#FFF8EC" stroke-opacity=".4" stroke-width="1.3" stroke-dasharray="2.5 3.5"/>
      <g fill="none" stroke="#FFF8EC" stroke-width="4.2" stroke-linecap="round" stroke-linejoin="round">
        <circle cx="50" cy="50" r="22"/><ellipse cx="50" cy="50" rx="10" ry="22"/>
        <line x1="28" y1="50" x2="72" y2="50"/><path d="M32 38 Q50 43 68 38"/><path d="M32 62 Q50 57 68 62"/>
      </g>
    </svg>""",
    "energia": """<svg viewBox="0 0 100 100" width="44" height="44">
      <circle cx="50" cy="50" r="47" fill="#FFFBF3" stroke="#CDB892" stroke-width="2"/>
      <circle cx="50" cy="50" r="41" fill="#5B4B8A"/>
      <circle cx="50" cy="50" r="35.5" fill="none" stroke="#FFF8EC" stroke-opacity=".4" stroke-width="1.3" stroke-dasharray="2.5 3.5"/>
      <g fill="none" stroke="#FFF8EC" stroke-width="4.8" stroke-linecap="round" stroke-linejoin="round">
        <polygon points="54,23 32,54 48,54 44,77 68,46 52,46"/>
      </g>
    </svg>""",
    "seguros": """<svg viewBox="0 0 100 100" width="44" height="44">
      <circle cx="50" cy="50" r="47" fill="#FFFBF3" stroke="#CDB892" stroke-width="2"/>
      <circle cx="50" cy="50" r="41" fill="#D2694A"/>
      <circle cx="50" cy="50" r="35.5" fill="none" stroke="#FFF8EC" stroke-opacity=".4" stroke-width="1.3" stroke-dasharray="2.5 3.5"/>
      <g fill="none" stroke="#FFF8EC" stroke-width="4.8" stroke-linecap="round" stroke-linejoin="round">
        <path d="M50 22 L72 30 V50 C72 64 62 74 50 80 C38 74 28 64 28 50 V30 Z"/>
        <path d="M40 50 L47 57 L61 43"/>
      </g>
    </svg>""",
    "carbono": """<svg viewBox="0 0 100 100" width="44" height="44">
      <circle cx="50" cy="50" r="47" fill="#FFFBF3" stroke="#CDB892" stroke-width="2"/>
      <circle cx="50" cy="50" r="41" fill="#2F8291"/>
      <circle cx="50" cy="50" r="35.5" fill="none" stroke="#FFF8EC" stroke-opacity=".4" stroke-width="1.3" stroke-dasharray="2.5 3.5"/>
      <g fill="none" stroke="#FFF8EC" stroke-width="4.8" stroke-linecap="round" stroke-linejoin="round">
        <path d="M28 72 C28 44 48 28 74 26 C74 52 58 70 28 72 Z"/><path d="M28 72 L58 42"/>
      </g>
    </svg>""",
    "divida": """<svg viewBox="0 0 100 100" width="44" height="44">
      <circle cx="50" cy="50" r="47" fill="#FFFBF3" stroke="#CDB892" stroke-width="2"/>
      <circle cx="50" cy="50" r="41" fill="#C18C24"/>
      <circle cx="50" cy="50" r="35.5" fill="none" stroke="#FFF8EC" stroke-opacity=".4" stroke-width="1.3" stroke-dasharray="2.5 3.5"/>
      <g fill="none" stroke="#FFF8EC" stroke-width="4.8" stroke-linecap="round" stroke-linejoin="round">
        <path d="M26 74 H76"/><path d="M33 74 V60"/><path d="M46 74 V52"/><path d="M59 74 V44"/>
        <path d="M28 48 L44 34 L54 40 L72 24"/><path d="M62 24 H72 V34"/>
      </g>
    </svg>""",
    "tech": """<svg viewBox="0 0 100 100" width="44" height="44">
      <circle cx="50" cy="50" r="47" fill="#FFFBF3" stroke="#CDB892" stroke-width="2"/>
      <circle cx="50" cy="50" r="41" fill="#3B4D6B"/>
      <circle cx="50" cy="50" r="35.5" fill="none" stroke="#FFF8EC" stroke-opacity=".4" stroke-width="1.3" stroke-dasharray="2.5 3.5"/>
      <g fill="none" stroke="#FFF8EC" stroke-width="4.8" stroke-linecap="round" stroke-linejoin="round">
        <circle cx="45" cy="45" r="16"/><path d="M57 57 L73 73"/><path d="M37 48 L43 42 L48 46 L54 39"/>
      </g>
    </svg>""",
    "politica": """<svg viewBox="0 0 100 100" width="44" height="44">
      <circle cx="50" cy="50" r="47" fill="#FFFBF3" stroke="#CDB892" stroke-width="2"/>
      <circle cx="50" cy="50" r="41" fill="#6B2D46"/>
      <circle cx="50" cy="50" r="35.5" fill="none" stroke="#FFF8EC" stroke-opacity=".4" stroke-width="1.3" stroke-dasharray="2.5 3.5"/>
      <g fill="none" stroke="#FFF8EC" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round">
        <path d="M26 70 H74"/><path d="M30 44 H70"/><path d="M28 44 L50 26 L72 44"/>
        <path d="M36 44 V70"/><path d="M50 44 V70"/><path d="M64 44 V70"/>
      </g>
    </svg>""",
    "economia": """<svg viewBox="0 0 100 100" width="44" height="44">
      <circle cx="50" cy="50" r="47" fill="#FFFBF3" stroke="#CDB892" stroke-width="2"/>
      <circle cx="50" cy="50" r="41" fill="#2E6B4F"/>
      <circle cx="50" cy="50" r="35.5" fill="none" stroke="#FFF8EC" stroke-opacity=".4" stroke-width="1.3" stroke-dasharray="2.5 3.5"/>
      <g fill="none" stroke="#FFF8EC" stroke-width="4.6" stroke-linecap="round" stroke-linejoin="round">
        <path d="M50 25 V75"/><path d="M62 36 C62 30 56 28 50 28 C42 28 38 32 38 37 C38 43 44 45 50 47 C57 49 63 52 63 58 C63 65 57 69 50 69 C43 69 38 66 37 61"/>
      </g>
    </svg>""",
}

TEMPLATE_HTML = """<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Clipping Diário Regulatório, Financeiro & Tecnológico - {data_formatada}</title>
  <style>
    :root {{
      --bg-cream: #F4EFE6;
      --card-paper: #FFFCF6;
      --ink: #2C2B28;
      --muted: #6B6457;
      --kraft: #8A7350;
      --sand-border: #CDB892;
      --navy: #1F3A5F;
      
      --color-infra: #1F3A5F;
      --dark-infra: #162944;
      --bg-infra: #E6ECF4;

      --color-estatais: #7A5230;
      --dark-estatais: #57381E;
      --bg-estatais: #F5EBE1;

      --color-internacional: #1E5C78;
      --dark-internacional: #144054;
      --bg-internacional: #E1EFF5;

      --color-energia: #5B4B8A;
      --dark-energia: #423568;
      --bg-energia: #EEEBF6;
      
      --color-seguros: #D2694A;
      --dark-seguros: #B55437;
      --bg-seguros: #F9E5DE;
      
      --color-carbono: #2F8291;
      --dark-carbono: #226470;
      --bg-carbono: #E0F1F3;
      
      --color-divida: #C18C24;
      --dark-divida: #9B6F19;
      --bg-divida: #F8EDD2;
      
      --color-tech: #3B4D6B;
      --dark-tech: #28364D;
      --bg-tech: #E5E9F0;

      --color-politica: #6B2D46;
      --dark-politica: #4E1F32;
      --bg-politica: #F4E4EB;

      --color-economia: #2E6B4F;
      --dark-economia: #1F4D38;
      --bg-economia: #E2F0E9;
    }}

    * {{ box-sizing: border-box; }}

    body {{
      font-family: "Segoe UI", -apple-system, BlinkMacSystemFont, Roboto, Helvetica, Arial, sans-serif;
      background-color: var(--bg-cream);
      background-image: radial-gradient(rgba(138, 115, 80, 0.08) 1px, transparent 1px);
      background-size: 18px 18px;
      color: var(--ink);
      margin: 0;
      padding: 18px 24px 0 24px;
      line-height: 1.45;
      min-height: 100vh;
      display: flex;
      flex-direction: column;
    }}

    .outer-frame {{
      max-width: 1420px;
      width: 100%;
      margin: 0 auto;
      border: 2px dotted var(--sand-border);
      border-radius: 16px;
      padding: 20px 24px 0 24px;
      background: rgba(244, 239, 230, 0.65);
      position: relative;
      overflow: hidden;
    }}

    header {{
      background: var(--card-paper);
      padding: 16px 24px;
      border-radius: 12px;
      border: 1px solid #DECZAA;
      border-bottom: 3px solid var(--sand-border);
      margin-bottom: 20px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 14px;
      box-shadow: 0 3px 10px rgba(42, 32, 16, 0.07);
      position: relative;
    }}

    .header-left {{
      display: flex;
      align-items: center;
      gap: 16px;
    }}

    .compass-icon {{
      flex-shrink: 0;
      filter: drop-shadow(0 2px 4px rgba(42,32,16,0.15));
    }}

    .header-kicker {{
      font-family: "Bahnschrift", "Segoe UI", sans-serif;
      font-size: 0.74rem;
      font-weight: 700;
      letter-spacing: 0.16em;
      text-transform: uppercase;
      color: var(--kraft);
      margin: 0 0 2px 0;
    }}

    .header-title-area h1 {{
      font-family: "Bahnschrift", "Segoe UI", sans-serif;
      margin: 0;
      font-size: 1.55rem;
      font-weight: 700;
      color: var(--navy);
      letter-spacing: -0.01em;
    }}

    .header-bars {{
      display: flex;
      gap: 6px;
      margin-top: 6px;
    }}

    .bar-ochre {{
      width: 58px;
      height: 5px;
      border-radius: 4px;
      background: #D9A23C;
    }}

    .bar-coral {{
      width: 18px;
      height: 5px;
      border-radius: 4px;
      background: #D2694A;
    }}

    .bar-teal {{
      width: 18px;
      height: 5px;
      border-radius: 4px;
      background: #2F8291;
    }}

    .header-meta {{
      display: flex;
      align-items: center;
      gap: 10px;
      flex-wrap: wrap;
    }}

    .toggle-drawers-btn {{
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--navy);
      background: #F4EFE6;
      border: 1px solid var(--sand-border);
      padding: 6px 13px;
      border-radius: 20px;
      cursor: pointer;
      transition: all 0.15s ease;
    }}

    .toggle-drawers-btn:hover {{
      background: #E9DCC3;
    }}

    .whatsapp-btn {{
      font-size: 0.78rem;
      font-weight: 700;
      color: #FFF8EC;
      background: #1F3A5F;
      border: 1px solid #162944;
      padding: 6px 13px;
      border-radius: 20px;
      cursor: pointer;
      transition: all 0.15s ease;
    }}

    .whatsapp-btn:hover {{
      background: #2F8291;
      border-color: #226470;
    }}

    .history-select {{
      font-size: 0.78rem;
      font-weight: 600;
      color: var(--navy);
      background: #F4EFE6;
      border: 1px solid var(--sand-border);
      padding: 5px 11px;
      border-radius: 20px;
      cursor: pointer;
      outline: none;
      transition: all 0.15s ease;
    }}

    .history-select:hover {{
      background: #E9DCC3;
    }}

    /* Carimbo de Data estilo DECON */
    .date-stamp {{
      font-family: "Bahnschrift", "Segoe UI", sans-serif;
      font-size: 0.82rem;
      font-weight: 700;
      color: #B5462B;
      background: #FBF7EE;
      border: 2px solid #B5462B;
      outline: 1px dashed #B5462B;
      outline-offset: -5px;
      padding: 6px 16px;
      border-radius: 24px;
      transform: rotate(-1.5deg);
      box-shadow: 0 2px 5px rgba(42, 32, 16, 0.1);
      letter-spacing: 0.03em;
    }}

    .grid-dashboard {{
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 20px;
      position: relative;
      z-index: 2;
    }}

    .masonry-two-cols {{
      grid-column: 1 / -1;
      display: grid;
      grid-template-columns: 1fr 1fr;
      gap: 20px;
      align-items: start;
    }}

    .masonry-col {{
      display: flex;
      flex-direction: column;
      gap: 20px;
      min-width: 0;
    }}

    @media (max-width: 960px) {{
      .grid-dashboard,
      .masonry-two-cols {{
        grid-template-columns: 1fr;
      }}
    }}

    .theme-card {{
      background: var(--card-paper);
      border-radius: 12px;
      border: 1px solid #E2D5BE;
      box-shadow: 3px 4px 0px rgba(205, 184, 146, 0.45), 0 3px 10px rgba(42, 32, 16, 0.06);
      display: flex;
      flex-direction: column;
      overflow: hidden;
      transition: transform 0.15s ease, box-shadow 0.15s ease;
    }}

    .theme-card:hover {{
      box-shadow: 4px 6px 0px rgba(205, 184, 146, 0.65), 0 6px 16px rgba(42, 32, 16, 0.09);
    }}

    /* Faixa superior com textura sutil de Container Marítimo (inspirado nos slides DECON) */
    .card-header {{
      padding: 10px 16px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px 10px;
      color: #FFF8EC;
      position: relative;
      border-bottom: 3px solid rgba(0, 0, 0, 0.18);
    }}

    .card-header-left {{
      display: flex;
      align-items: center;
      gap: 10px;
      flex: 1 1 190px;
      min-width: 0;
    }}

    .medallion-wrap {{
      display: flex;
      align-items: center;
      justify-content: center;
      flex-shrink: 0;
      filter: drop-shadow(0 2px 3px rgba(0,0,0,0.22));
    }}

    .card-title {{
      font-family: "Bahnschrift", "Segoe UI", sans-serif;
      font-size: 1.05rem;
      font-weight: 700;
      margin: 0;
      color: #FFF8EC;
      letter-spacing: 0.01em;
      line-height: 1.2;
      text-shadow: 0 1px 2px rgba(0,0,0,0.2);
    }}

    .item-count-badge {{
      font-family: "Bahnschrift", "Segoe UI", sans-serif;
      font-size: 0.72rem;
      font-weight: 700;
      padding: 3px 9px;
      border-radius: 12px;
      background: #FFF8EC;
      letter-spacing: 0.02em;
      text-transform: uppercase;
      box-shadow: 0 1px 3px rgba(0,0,0,0.15);
      white-space: nowrap;
      flex-shrink: 0;
      margin-left: auto;
    }}

    @media (max-width: 640px) {{
      body {{
        padding: 8px 8px 0 8px;
      }}
      .outer-frame {{
        padding: 12px 10px 0 10px;
        border-radius: 12px;
      }}
      header {{
        padding: 12px 14px;
      }}
      .header-title-area h1 {{
        font-size: 1.25rem;
      }}
      .card-header {{
        padding: 9px 12px;
      }}
      .medallion-wrap svg {{
        width: 36px;
        height: 36px;
      }}
      .card-title {{
        font-size: 0.95rem;
      }}
      .item-count-badge {{
        font-size: 0.66rem;
        padding: 2px 7px;
      }}
      .card-body {{
        padding: 12px 14px;
      }}
      .theme-infra .card-body,
      .theme-tech .card-body {{
        column-count: 1 !important;
        column-rule: none !important;
      }}
      .theme-infra .subsection,
      .theme-tech .subsection {{
        border-right: none !important;
        padding-right: 0 !important;
      }}
      .scenic-footer, .footer-caption {{
        margin-left: -10px;
        margin-right: -10px;
      }}
    }}

    .theme-infra {{
      grid-column: 1 / -1;
      --sub-color: var(--color-infra);
      --sub-bg: #E4E8EE;
      --sub-text: var(--dark-infra);
    }}
    .theme-infra .card-header {{
      background: repeating-linear-gradient(90deg, var(--color-infra) 0px, var(--color-infra) 14px, var(--dark-infra) 14px, var(--dark-infra) 16px);
    }}
    .theme-infra .item-count-badge {{ color: var(--color-infra); }}
    .theme-infra .card-body {{
      display: block;
      column-count: 3;
      column-width: 320px;
      column-gap: 26px;
      column-rule: 1.5px dotted var(--sand-border);
      column-fill: balance;
    }}
    .theme-infra .subsection {{
      display: contents;
      border: none;
      padding: 0;
    }}

    .theme-estatais {{
      --sub-color: var(--color-estatais);
      --sub-bg: var(--bg-estatais);
      --sub-text: var(--dark-estatais);
    }}
    .theme-estatais .card-header {{
      background: repeating-linear-gradient(90deg, var(--color-estatais) 0px, var(--color-estatais) 14px, var(--dark-estatais) 14px, var(--dark-estatais) 16px);
    }}
    .theme-estatais .item-count-badge {{ color: var(--color-estatais); }}

    .theme-internacional {{
      --sub-color: var(--color-internacional);
      --sub-bg: var(--bg-internacional);
      --sub-text: var(--dark-internacional);
    }}
    .theme-internacional .card-header {{
      background: repeating-linear-gradient(90deg, var(--color-internacional) 0px, var(--color-internacional) 14px, var(--dark-internacional) 14px, var(--dark-internacional) 16px);
    }}
    .theme-internacional .item-count-badge {{ color: var(--color-internacional); }}

    .theme-energia {{
      --sub-color: var(--color-energia);
      --sub-bg: #EBE9F0;
      --sub-text: var(--dark-energia);
    }}
    .theme-energia .card-header {{
      background: repeating-linear-gradient(90deg, var(--color-energia) 0px, var(--color-energia) 14px, var(--dark-energia) 14px, var(--dark-energia) 16px);
    }}
    .theme-energia .item-count-badge {{ color: var(--color-energia); }}

    .theme-seguros {{
      --sub-color: var(--color-seguros);
      --sub-bg: #FAEDE6;
      --sub-text: #8E3A21;
    }}
    .theme-seguros .card-header {{
      background: repeating-linear-gradient(90deg, var(--color-seguros) 0px, var(--color-seguros) 14px, var(--dark-seguros) 14px, var(--dark-seguros) 16px);
    }}
    .theme-seguros .item-count-badge {{ color: var(--color-seguros); }}

    .theme-carbono {{
      --sub-color: var(--color-carbono);
      --sub-bg: #E6F0F0;
      --sub-text: var(--dark-carbono);
    }}
    .theme-carbono .card-header {{
      background: repeating-linear-gradient(90deg, var(--color-carbono) 0px, var(--color-carbono) 14px, var(--dark-carbono) 14px, var(--dark-carbono) 16px);
    }}
    .theme-carbono .item-count-badge {{ color: var(--color-carbono); }}

    .theme-divida {{
      --sub-color: var(--color-divida);
      --sub-bg: #F8F0DF;
      --sub-text: #704F0E;
    }}
    .theme-divida .card-header {{
      background: repeating-linear-gradient(90deg, var(--color-divida) 0px, var(--color-divida) 14px, var(--dark-divida) 14px, var(--dark-divida) 16px);
    }}
    .theme-divida .item-count-badge {{ color: var(--color-divida); }}

    .theme-politica {{
      --sub-color: var(--color-politica);
      --sub-bg: #EFE5E7;
      --sub-text: var(--dark-politica);
    }}
    .theme-politica .card-header {{
      background: repeating-linear-gradient(90deg, var(--color-politica) 0px, var(--color-politica) 14px, var(--dark-politica) 14px, var(--dark-politica) 16px);
    }}
    .theme-politica .item-count-badge {{ color: var(--color-politica); }}

    .theme-economia {{
      --sub-color: var(--color-economia);
      --sub-bg: #E6EFE9;
      --sub-text: var(--dark-economia);
    }}
    .theme-economia .card-header {{
      background: repeating-linear-gradient(90deg, var(--color-economia) 0px, var(--color-economia) 14px, var(--dark-economia) 14px, var(--dark-economia) 16px);
    }}
    .theme-economia .item-count-badge {{ color: var(--color-economia); }}

    .theme-tech {{
      grid-column: 1 / -1;
      --sub-color: var(--color-tech);
      --sub-bg: #E7E9ED;
      --sub-text: var(--dark-tech);
    }}
    .theme-tech .card-header {{
      background: repeating-linear-gradient(90deg, var(--color-tech) 0px, var(--color-tech) 14px, var(--dark-tech) 14px, var(--dark-tech) 16px);
    }}
    .theme-tech .item-count-badge {{ color: var(--color-tech); }}
    .empresa-tag {{
      display: inline-block;
      margin-left: 6px;
      padding: 1px 7px;
      border-radius: 10px;
      background: #E8EEF5;
      border: 1px solid #C6D3E3;
      color: #1F3A5F;
      font-size: 0.72rem;
      font-weight: 600;
      vertical-align: middle;
    }}
    .empresa-tag-nota {{
      font-weight: 400;
      color: #5C6B7C;
      font-size: 0.68rem;
    }}
    /* A-085 (11/12/2026): cartoes sem vertical (Atos do dia, Congresso, Agenda) ganham faixa escura no cabecalho; titulo creme e contador legiveis (contraste >= 6:1) */
    #atos-do-dia .card-header {{ background: #1F3A5F; }}
    #atos-do-dia .item-count-badge {{ color: #1F3A5F; }}
    #congresso .card-header {{ background: #6B2D46; }}
    #congresso .item-count-badge {{ color: #6B2D46; }}
    #agenda-proximos-dias .card-header {{ background: #246670; }}
    #agenda-proximos-dias .item-count-badge {{ color: #246670; }}
    .theme-tech .card-body {{
      display: block;
      column-count: 3;
      column-width: 320px;
      column-gap: 26px;
      column-rule: 1.5px dotted var(--sand-border);
      column-fill: balance;
    }}
    .theme-tech .subsection {{
      display: contents;
      border: none;
      padding: 0;
    }}
    @media (max-width: 1160px) {{
      .theme-infra .card-body,
      .theme-tech .card-body {{
        column-count: 2;
      }}
    }}
    @media (max-width: 960px) {{
      .theme-infra .card-body,
      .theme-tech .card-body {{
        column-count: 1;
        column-rule: none;
      }}
    }}

    .card-body {{
      padding: 14px 18px;
      display: flex;
      flex-direction: column;
      gap: 14px;
      flex: 1;
    }}

    .subsection {{
      border-bottom: 1.5px dotted var(--sand-border);
      padding-bottom: 12px;
      min-width: 0;
      overflow-wrap: break-word;
    }}

    .subsection:last-child {{
      border-bottom: none;
      padding-bottom: 2px;
    }}

    .subsection-head-pair {{
      break-inside: avoid;
      page-break-inside: avoid;
    }}

    .subsection-title {{
      font-family: "Bahnschrift", "Segoe UI", sans-serif;
      font-size: 0.80rem;
      font-weight: 700;
      text-transform: uppercase;
      letter-spacing: 0.06em;
      color: var(--sub-text, var(--kraft));
      background: var(--sub-bg, #F4EFE6);
      border-top: 2px solid var(--sub-color, var(--sand-border));
      border-radius: 3px;
      padding: 5px 9px;
      margin: 14px 0 9px 0;
      break-after: avoid;
      page-break-after: avoid;
    }}

    .subsection:first-child .subsection-title {{
      margin-top: 0;
    }}

    .news-item {{
      margin-bottom: 11px;
      padding-left: 10px;
      border-left: 2.5px solid #E5D7BE;
      break-inside: avoid;
      page-break-inside: avoid;
    }}

    .news-item.is-destaque {{
      border-left: 3px solid #D2694A;
      background: #FFF9EE;
      padding: 6px 10px;
      border-radius: 0 6px 6px 0;
    }}

    .destaque-badge {{
      font-size: 0.65rem;
      font-weight: 700;
      color: #B5462B;
      background: #FBE9E0;
      border: 1px solid #E8B8A4;
      padding: 1px 6px;
      border-radius: 10px;
      letter-spacing: 0.02em;
      text-transform: uppercase;
    }}

    .news-item:last-child {{
      margin-bottom: 0;
    }}

    .news-meta {{
      display: flex;
      align-items: center;
      gap: 6px;
      margin-bottom: 3px;
    }}

    .source-tag {{
      font-size: 0.69rem;
      font-weight: 700;
      color: var(--navy);
      background: #F4EFE6;
      padding: 1px 7px;
      border-radius: 4px;
      border: 1px solid #DECZAA;
    }}

    .news-link {{
      font-size: 0.93rem;
      font-weight: 700;
      color: var(--navy);
      text-decoration: none;
      line-height: 1.35;
      display: block;
    }}

    .news-link:hover {{
      color: #D2694A;
      text-decoration: underline;
    }}

    .news-desc {{
      font-size: 0.84rem;
      color: #4A463F;
      margin: 3px 0 0 0;
      line-height: 1.42;
    }}

    .empty-note {{
      font-size: 0.82rem;
      color: var(--muted);
      font-style: italic;
      padding: 8px 0;
    }}

    /* Gaveta Expansível (Radar Complementar) */
    .radar-drawer {{
      border-top: 1.5px dotted var(--sand-border);
      background: #F8F3E8;
    }}

    .radar-drawer-summary {{
      padding: 9px 18px;
      font-size: 0.8rem;
      font-weight: 700;
      color: var(--navy);
      cursor: pointer;
      display: flex;
      justify-content: space-between;
      align-items: center;
      list-style: none;
      user-select: none;
      transition: background 0.15s ease;
    }}

    .radar-drawer-summary::-webkit-details-marker {{
      display: none;
    }}

    .radar-drawer-summary:hover {{
      background: #EFE6D5;
    }}

    .drawer-chevron {{
      font-size: 0.74rem;
      color: #D2694A;
      font-weight: 700;
    }}

    .radar-drawer-content {{
      padding: 8px 18px 14px 18px;
      display: flex;
      flex-direction: column;
      gap: 9px;
      border-top: 1px dashed var(--sand-border);
      background: #FAF6ED;
    }}

    .radar-compact-item {{
      padding: 7px 11px;
      background: var(--card-paper);
      border: 1px solid #E2D5BE;
      border-radius: 8px;
    }}

    .subsecao-pill {{
      font-size: 0.66rem;
      font-weight: 600;
      color: var(--muted);
      background: #F4EFE6;
      padding: 1px 6px;
      border-radius: 4px;
      border: 1px solid #E2D5BE;
    }}

    /* Faixa Informativa Compacta Brasil Participativo (No Rodapé) */
    .participativo-strip {{
      background: var(--card-paper);
      border: 1px solid var(--sand-border);
      border-left: 5px solid var(--navy);
      border-radius: 10px;
      margin-top: 20px;
      box-shadow: 0 2px 6px rgba(42,32,16,0.05);
      overflow: hidden;
      position: relative;
      z-index: 2;
    }}

    .participativo-summary {{
      padding: 10px 16px;
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 8px;
      cursor: pointer;
      list-style: none;
      user-select: none;
    }}

    .participativo-summary::-webkit-details-marker {{
      display: none;
    }}

    .participativo-summary:hover {{
      background: #F8F3E8;
    }}

    .participativo-title {{
      font-size: 0.84rem;
      font-weight: 600;
      color: var(--navy);
      display: flex;
      align-items: center;
      gap: 8px;
      margin: 0;
    }}

    .participativo-actions {{
      display: flex;
      align-items: center;
      gap: 10px;
    }}

    .participativo-radar-link {{
      font-size: 0.75rem;
      font-weight: 700;
      color: var(--navy);
      background: #E6ECF4;
      border: 1px solid #B8C7DC;
      padding: 4px 11px;
      border-radius: 16px;
      text-decoration: none;
      transition: background 0.15s ease;
    }}

    .participativo-radar-link:hover {{
      background: #D0DCEC;
    }}

    .participativo-list {{
      display: flex;
      flex-direction: column;
      gap: 6px;
      padding: 8px 16px 12px 16px;
      border-top: 1px dashed var(--sand-border);
      background: #FAF6ED;
    }}

    .participativo-item {{
      display: flex;
      align-items: baseline;
      flex-wrap: wrap;
      gap: 8px;
      font-size: 0.83rem;
      padding: 5px 10px;
      background: var(--card-paper);
      border: 1px solid #E5D7BE;
      border-radius: 6px;
    }}

    .part-badge {{
      font-size: 0.68rem;
      font-weight: 700;
      padding: 1px 6px;
      border-radius: 4px;
      background: #E0F1F3;
      color: #226470;
      white-space: nowrap;
    }}

    .part-orgao {{
      font-size: 0.72rem;
      font-weight: 700;
      color: var(--kraft);
      white-space: nowrap;
    }}

    .part-link {{
      font-weight: 600;
      color: var(--navy);
      text-decoration: none;
    }}

    .part-link:hover {{
      color: #D2694A;
      text-decoration: underline;
    }}

    .part-prazo {{
      font-size: 0.75rem;
      color: var(--muted);
      margin-left: auto;
      white-space: nowrap;
    }}

    /* Ilustração Panorâmica Setorial no Rodapé (Portos, Hidrovias, Aviação e Sustentabilidade) */
    .scenic-footer {{
      margin-top: 12px;
      margin-left: -24px;
      margin-right: -24px;
      position: relative;
      line-height: 0;
    }}

    .scenic-footer svg {{
      width: 100%;
      height: auto;
      display: block;
    }}

    .footer-caption {{
      background: #1F3A5F;
      color: #E9DCC3;
      text-align: center;
      font-size: 0.76rem;
      padding: 8px 16px 12px 16px;
      margin-left: -24px;
      margin-right: -24px;
      letter-spacing: 0.04em;
    }}
    /* Aviso de projeto piloto: faixa discreta no topo + texto completo no rodape */
    .aviso-piloto-faixa {{
      background: #FFF4D6;
      color: #6B5314;
      border-bottom: 1px solid #E6D3A0;
      text-align: center;
      font-size: 0.72rem;
      padding: 4px 12px;
      letter-spacing: 0.02em;
    }}
    .aviso-piloto-rodape {{
      background: #16294A;
      color: #D9CDB2;
      text-align: left;
      font-size: 0.68rem;
      line-height: 1.45;
      padding: 8px 20px 12px 20px;
      margin-left: -24px;
      margin-right: -24px;
      border-top: 1px solid #2D4A75;
    }}
  </style>
  <script>
    function navegarHistorico(arquivo) {{
      if (!arquivo) return;
      const inHistorico = window.location.pathname.replace(/\\\\/g, '/').includes('/historico/');
      if (arquivo === 'ATUAL') {{
        window.location.href = inHistorico ? '../clipping.html' : './clipping.html';
      }} else {{
        window.location.href = inHistorico ? ('./' + arquivo) : ('./historico/' + arquivo);
      }}
    }}

    function copyWhatsAppSummary() {{
      const el = document.getElementById('whatsapp-summary-text');
      const btn = document.getElementById('btn-copy-whatsapp');
      if (!el) return;
      navigator.clipboard.writeText(el.value).then(() => {{
        if (btn) {{
          const orig = btn.textContent;
          btn.textContent = '✅ Copiado! (Cole no WhatsApp)';
          btn.style.background = '#2F8291';
          setTimeout(() => {{
            btn.textContent = orig;
            btn.style.background = '';
          }}, 3000);
        }}
      }});
    }}
  </script>
</head>
<body>
  <textarea id="whatsapp-summary-text" style="display:none;" readonly>{resumo_whatsapp_texto}</textarea>
  <div class="aviso-piloto-faixa" role="note">{AVISO_PILOTO_FRASE}</div>
  <div class="outer-frame">
    <header>
      <div class="header-left">
        <!-- Rosa dos Ventos DECON/MPOR -->
        <svg class="compass-icon" width="54" height="54" viewBox="-52 -52 104 104">
          <circle r="46" fill="#F9F5EC" stroke="#CDB892" stroke-width="2"/>
          <circle r="36" fill="none" stroke="#CDB892" stroke-width="1.5" stroke-dasharray="3 5"/>
          <polygon points="0,-40 8,0 0,40 -8,0" fill="#1F3A5F"/>
          <polygon points="-40,0 0,-8 40,0 0,8" fill="#D9A23C"/>
          <polygon points="0,-40 8,0 -8,0" fill="#D2694A"/>
          <circle r="4" fill="#F9F5EC"/>
        </svg>
        <div class="header-title-area">
          <p class="header-kicker">DECON · Inteligência Regulatória, Financeira & Setorial · MPOR</p>
          <h1>Clipping Diário Executivo</h1>
          <div class="header-bars">
            <div class="bar-ochre"></div>
            <div class="bar-coral"></div>
            <div class="bar-teal"></div>
          </div>
        </div>
      </div>
      <div class="header-meta">
        <button id="btn-copy-whatsapp" class="whatsapp-btn" onclick="copyWhatsAppSummary()" title="Copia o resumo executivo formatado para colar no Grupo da Diretoria no WhatsApp">📲 Copiar Resumo WhatsApp</button>
        {badge_participativo_header}
        {seletor_historico_html}
        <span class="date-stamp">📅 {data_formatada}</span>
      </div>
    </header>

    <div class="grid-dashboard">
      {blocos_html}
    </div>

    {secao_atos_dia_html}
    {secao_congresso_html}
    {secao_agenda_html}

    {faixa_participativo_html}

    <!-- Panorama Setorial DECON/MPOR: Terminal Portuário, Navio Porta-Contêineres, Hidrovia, Avião e Torre -->
    <div class="scenic-footer">
      <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 810 1920 270" preserveAspectRatio="xMidYMax slice">
        <defs>
          <filter id="sh" x="-10%" y="-10%" width="120%" height="130%">
            <feDropShadow dx="0" dy="2" stdDeviation="2.5" flood-color="#2a2010" flood-opacity=".22"/>
          </filter>
        </defs>
        <!-- Terminal Portuário, Guindastes e Contêineres -->
        <g transform="translate(0,18)">
          <g filter="url(#sh)">
            <rect x="0" y="972" width="560" height="22" fill="#CDB892"/>
            <g stroke="#00000022" stroke-width="1">
              <rect x="40" y="944" width="64" height="28" fill="#D2694A"/><rect x="104" y="944" width="64" height="28" fill="#2F8291"/><rect x="168" y="944" width="64" height="28" fill="#D9A23C"/>
              <rect x="56" y="916" width="64" height="28" fill="#1F3A5F"/><rect x="120" y="916" width="64" height="28" fill="#D2694A"/>
              <rect x="88" y="888" width="64" height="28" fill="#D9A23C"/>
            </g>
            <g transform="translate(37.5,148.5) scale(0.85)">
              <g fill="#D2694A">
                <rect x="300" y="880" width="9" height="92"/><rect x="362" y="880" width="9" height="92"/>
                <rect x="292" y="876" width="88" height="10"/><rect x="250" y="858" width="250" height="8"/>
                <polygon points="318,858 336,818 344,818 356,858"/>
                <rect x="430" y="866" width="18" height="10" fill="#1F3A5F"/>
              </g>
              <g stroke="#D2694A" stroke-width="2"><line x1="340" y1="818" x2="498" y2="860"/><line x1="340" y1="818" x2="252" y2="860"/></g>
              <g fill="#B85A3E" transform="translate(165,97.2) scale(0.9)">
                <rect x="300" y="880" width="9" height="92"/><rect x="362" y="880" width="9" height="92"/>
                <rect x="292" y="876" width="88" height="10"/><rect x="250" y="858" width="250" height="8"/>
                <polygon points="318,858 336,818 344,818 356,858"/>
              </g>
            </g>
          </g>
          <!-- Navio Porta-Contêineres -->
          <g filter="url(#sh)" transform="translate(0,-26)">
            <rect x="600" y="958" width="44" height="20" fill="#D9A23C"/><rect x="644" y="958" width="44" height="20" fill="#2F8291"/><rect x="688" y="958" width="44" height="20" fill="#D2694A"/><rect x="732" y="958" width="44" height="20" fill="#E9DCC3"/>
            <rect x="622" y="938" width="44" height="20" fill="#1F3A5F"/><rect x="666" y="938" width="44" height="20" fill="#D9A23C"/>
            <rect x="790" y="930" width="26" height="48" fill="#F4EFE6"/><rect x="794" y="936" width="18" height="6" fill="#1F3A5F"/>
            <polygon points="575,978 840,978 815,1012 595,1012" fill="#16304F"/>
            <rect x="580" y="984" width="250" height="5" fill="#D2694A"/>
          </g>
          <!-- Aviação e Torre de Controle -->
          <path d="M1060,1000 C1160,980 1250,930 1330,880" fill="none" stroke="#1F3A5F" stroke-width="3" stroke-dasharray="2 10" stroke-linecap="round" opacity=".55"/>
          <g transform="translate(1352,866) rotate(-28) scale(1.15)" fill="#1F3A5F" filter="url(#sh)">
            <path d="M-34,0 C-34,-5 30,-6 36,-1 C38,1 36,4 30,4 L-30,5 C-33,5 -34,3 -34,0 Z"/>
            <path d="M-4,-2 L-22,-26 L-13,-26 L14,-2 Z"/><path d="M-4,3 L-22,27 L-13,27 L14,3 Z" fill="#2F8291"/>
            <path d="M-30,-1 L-38,-14 L-32,-14 L-22,-2 Z"/>
          </g>
          <g filter="url(#sh)">
            <rect x="1530" y="890" width="24" height="88" fill="#E9DCC3"/>
            <polygon points="1514,868 1570,868 1562,892 1522,892" fill="#1F3A5F"/>
            <rect x="1520" y="874" width="44" height="8" fill="#A9CBD8"/>
            <rect x="1538" y="852" width="8" height="16" fill="#1F3A5F"/>
            <rect x="1380" y="972" width="540" height="12" fill="#CDB892"/>
            <rect x="1580" y="944" width="110" height="28" fill="#F4EFE6"/><rect x="1580" y="944" width="110" height="7" fill="#2F8291"/>
          </g>
        </g>
        <!-- Ondas Marítimas e Hidroviárias -->
        <g transform="translate(0,40)">
          <path d="M0,968 C160,940 320,995 480,968 S800,940 960,968 S1280,995 1440,968 S1760,940 1920,968 L1920,1080 L0,1080 Z" fill="#A9CBD8"/>
          <path d="M0,1000 C200,978 380,1022 600,998 S980,975 1200,1000 S1600,1025 1920,996 L1920,1080 L0,1080 Z" fill="#3E8E9C"/>
          <path d="M0,1035 C240,1015 420,1055 700,1035 S1100,1012 1400,1036 S1750,1052 1920,1030 L1920,1080 L0,1080 Z" fill="#1F3A5F"/>
        </g>
      </svg>
    </div>
    <div class="footer-caption">
      DECON / MPOR • Curadoria Autônoma de Inteligência Regulatória, Financeira e Tecnológica • Portos, Aeroportos, Hidrovias, Seguros, Clima & Mercado de Capitais
    </div>
    <div class="aviso-piloto-rodape">{AVISO_PILOTO_TEXTO}</div>
  </div>
</body>
</html>
"""


def _render_etiqueta_empresa_painel(item: dict) -> str:
    """Renderiza etiqueta discreta de empresa no painel (Decisões 64, 67 e 105, A-080)."""
    etq = (item.get("empresa_etiqueta") or "").strip()
    if not etq:
        return ""
    etq_esc = etq.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if item.get("empresa_etiqueta_mercado"):
        return (
            f'<span class="empresa-tag" title="Nome de imprensa, não oficial">'
            f'{etq_esc} <span class="empresa-tag-nota">(nome de imprensa, não oficial)</span></span>'
        )
    return f'<span class="empresa-tag">{etq_esc}</span>'


def _render_etiqueta_empresa_email(item: dict) -> str:
    """Renderiza etiqueta discreta de empresa no e-mail (Decisões 64, 67 e 105, A-080)."""
    etq = (item.get("empresa_etiqueta") or "").strip()
    if not etq:
        return ""
    etq_esc = etq.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    if item.get("empresa_etiqueta_mercado"):
        return f' <span class="et">{etq_esc} (nome de imprensa, não oficial)</span>'
    return f' <span class="et">{etq_esc}</span>'


def render_bloco(chave_tema, titulo, itens):
    """Renderiza um bloco temático com Medalhão Setorial e todas as matérias abertas (destaques primeiro, sem gaveta)."""
    destaques_marcados = [it for it in itens if it.get("camada") == "destaque"]
    ids_destaques = {id(it) for it in destaques_marcados}

    n_total = len(itens)
    badge_texto = f"{n_total} matéria{'s' if n_total != 1 else ''}"

    medalhao_svg = MEDALHOES_SVG.get(chave_tema, "")

    # Agrupa todas as matérias por subseção; em cada subseção, destaques vêm primeiro
    subsecoes = {}
    for it in itens:
        sub = it.get("subsecao", "Geral")
        if sub not in subsecoes:
            subsecoes[sub] = []
        subsecoes[sub].append(it)

    corpo_html = []
    if not itens:
        corpo_html.append('<div class="empty-note">Nenhum evento relevante registrado no período.</div>')
    else:
        for sub_nome, lista in subsecoes.items():
            lista_ordenada = [it for it in lista if id(it) in ids_destaques] + [
                it for it in lista if id(it) not in ids_destaques
            ]
            itens_sub_html = []
            for item in lista_ordenada:
                eh_dest = id(item) in ids_destaques
                fonte = item.get("fonte", "Fonte")
                link = item.get("link", "#")
                titulo_item = item.get("titulo", "")
                resumo = item.get("resumo", "")
                classe_item = "news-item is-destaque" if eh_dest else "news-item"
                selo_dest = ""
                etiqueta_emp = _render_etiqueta_empresa_painel(item)

                itens_sub_html.append(f"""
            <div class="{classe_item}">
              <div class="news-meta">
                <span class="source-tag">{fonte}</span>{selo_dest}{etiqueta_emp}
              </div>
              <a class="news-link" href="{link}" target="_blank" rel="noopener noreferrer">{titulo_item}</a>
              <p class="news-desc">{resumo}</p>
            </div>""")

            primeiro_item = itens_sub_html[0] if itens_sub_html else ""
            demais_itens = "".join(itens_sub_html[1:]) if len(itens_sub_html) > 1 else ""
            corpo_html.append(f"""
          <div class="subsection">
            <div class="subsection-head-pair">
              <div class="subsection-title">{sub_nome}</div>
              {primeiro_item}
            </div>
            {demais_itens}
          </div>""")

    return f"""
      <div id="vertical-{chave_tema}" class="theme-card theme-{chave_tema}">
        <div class="card-header">
          <div class="card-header-left">
            <div class="medallion-wrap">{medalhao_svg}</div>
            <h2 class="card-title">{titulo}</h2>
          </div>
          <span class="item-count-badge">{badge_texto}</span>
        </div>
        <div class="card-body">
          {''.join(corpo_html)}
        </div>
      </div>"""


def render_faixa_participativo(processos_recentes, caminho_radar_html=None, aviso_indisponivel=None):
    """Renderiza barra discreta e recolhível no fundo do painel + pílula rápida para o cabeçalho."""
    link_radar = caminho_radar_html or "https://brasilparticipativo.presidencia.gov.br/processes"
    qtd = len(processos_recentes)

    if aviso_indisponivel:
        aviso_esc = _esc_html_ato(str(aviso_indisponivel))
        header_pill = f'<a class="participativo-radar-link" href="{link_radar}" target="_blank" rel="noopener noreferrer" title="Abrir Radar de Participação, Estruturação & Leilões">🏛️ Radar: Participação, EVTEAs & Leilões ↗</a>'
        rodape_strip = f"""
    <div class="participativo-strip">
      <div class="participativo-summary" style="cursor:default;">
        <span class="participativo-title">🏛️ <strong>Radar Integrado DECON/MPor:</strong> <span style="color:#8A5A12;background:#FFF4D6;padding:2px 8px;border-radius:6px;border:1px solid #E6D3A0;">⚠️ {aviso_esc}</span> • Estruturação/EVTEAs & Carteira de Leilões</span>
        <div class="participativo-actions">
          <a class="participativo-radar-link" href="{link_radar}#estruturacao" target="_blank" rel="noopener noreferrer">📐 EVTEAs & Contratações ↗</a>
          <a class="participativo-radar-link" href="{link_radar}#leiloes" target="_blank" rel="noopener noreferrer">🔔 Leilões ↗</a>
          <a class="participativo-radar-link" href="{link_radar}#sfn" target="_blank" rel="noopener noreferrer">🛡️ SFN, Seguros & Capitais ↗</a>
          <a class="participativo-radar-link" href="{link_radar}" target="_blank" rel="noopener noreferrer">Abrir Painel Completo ↗</a>
        </div>
      </div>
    </div>"""
        return header_pill, rodape_strip

    if qtd == 0:
        header_pill = f'<a class="participativo-radar-link" href="{link_radar}" target="_blank" rel="noopener noreferrer" title="Abrir Radar de Participação, Estruturação & Leilões">🏛️ Radar: Participação, EVTEAs & Leilões ↗</a>'
        rodape_strip = f"""
    <div class="participativo-strip">
      <div class="participativo-summary" style="cursor:default;">
        <span class="participativo-title">🏛️ <strong>Radar Integrado DECON/MPor:</strong> Brasil Participativo (0 novos 48h) • Estruturação/EVTEAs & Carteira de Leilões</span>
        <div class="participativo-actions">
          <a class="participativo-radar-link" href="{link_radar}#estruturacao" target="_blank" rel="noopener noreferrer">📐 EVTEAs & Contratações ↗</a>
          <a class="participativo-radar-link" href="{link_radar}#leiloes" target="_blank" rel="noopener noreferrer">🔔 Leilões ↗</a>
          <a class="participativo-radar-link" href="{link_radar}#sfn" target="_blank" rel="noopener noreferrer">🛡️ SFN, Seguros & Capitais ↗</a>
          <a class="participativo-radar-link" href="{link_radar}" target="_blank" rel="noopener noreferrer">Abrir Painel Completo ↗</a>
        </div>
      </div>
    </div>"""
        return header_pill, rodape_strip

    orgaos_unicos = []
    for p in processos_recentes:
        org = (p.get("orgao_sigla") or p.get("orgao_informado") or "Gov").split("/")[0].strip()
        if org not in orgaos_unicos:
            orgaos_unicos.append(org)
    resumo_orgaos = ", ".join(orgaos_unicos[:4])

    header_pill = f'<a class="participativo-radar-link" href="{link_radar}" target="_blank" rel="noopener noreferrer" title="Abrir Radar de Participação, Estruturação & Leilões">🏛️ Radar: {qtd} novo{"s" if qtd != 1 else ""} ({resumo_orgaos}) | EVTEAs & Leilões ↗</a>'

    linhas = []
    for p in processos_recentes:
        modalidade = p.get("modalidade_exibicao") or p.get("tipo_catalogo") or "Processo"
        orgao = p.get("orgao_sigla") or p.get("orgao_informado") or "Governo Federal"
        titulo = p.get("titulo", "")
        url = p.get("url", "#")
        fim_br = p.get("data_fim_br", "—")
        pub_br = p.get("data_publicacao_br", "Recente")
        badge_st = "📡 Pré-Publicação" if p.get("status_ciclo") == "PRE_PUBLICACAO" else f"🆕 {modalidade}"

        linhas.append(f"""
        <div class="participativo-item">
          <span class="part-badge">{badge_st}</span>
          <span class="part-orgao">[{orgao}]</span>
          <a class="part-link" href="{url}" target="_blank" rel="noopener noreferrer">{titulo}</a>
          <span class="part-prazo">Abertura: {pub_br} • Até: <strong>{fim_br}</strong></span>
        </div>""")

    rodape_strip = f"""
    <details class="participativo-strip">
      <summary class="participativo-summary">
        <span class="participativo-title">🏛️ <strong>Radar Integrado DECON/MPor (48h):</strong> {qtd} novo{'s' if qtd != 1 else ''} processo{'s' if qtd != 1 else ''} ({resumo_orgaos}) + Monitoramento de EVTEAs & Leilões</span>
        <div class="participativo-actions">
          <span class="drawer-chevron">Espiar lista ▾</span>
          <a class="participativo-radar-link" href="{link_radar}#estruturacao" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation();">📐 EVTEAs & Contratações ↗</a>
          <a class="participativo-radar-link" href="{link_radar}#leiloes" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation();">🔔 Leilões ↗</a>
          <a class="participativo-radar-link" href="{link_radar}#sfn" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation();">🛡️ SFN, Seguros & Capitais ↗</a>
          <a class="participativo-radar-link" href="{link_radar}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation();">Abrir Radar Completo ↗</a>
        </div>
      </summary>
      <div class="participativo-list">
        {''.join(linhas)}
      </div>
    </details>"""

    return header_pill, rodape_strip


def _formatar_data_iso_br(iso_str):
    partes = iso_str.split("-")
    if len(partes) == 3:
        return f"{partes[2]}/{partes[1]}/{partes[0]}"
    return iso_str


def gerar_catalogo_historico(pasta_historico, datas_iso):
    """Gera a página historico/index.html listando todas as edições diárias salvas."""
    itens_html = []
    for i, dt_iso in enumerate(datas_iso):
        dt_br = _formatar_data_iso_br(dt_iso)
        tag_atual = ' <span style="background:#D2694A;color:#FFF8EC;padding:2px 8px;border-radius:10px;font-size:0.7rem;margin-left:8px;">MAIS RECENTE</span>' if i == 0 else ""
        itens_html.append(f"""
        <a class="hist-card" href="./clipping_{dt_iso}.html">
          <div>
            <span class="hist-date">📅 Edição de {dt_br}</span>{tag_atual}
            <p class="hist-sub">Clipping Diário Regulatório, Financeiro & Tecnológico (DECON / MPOR)</p>
          </div>
          <span class="hist-arrow">Abrir Edição →</span>
        </a>""")

    catalogo_html = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Acervo Histórico de Clippings — DECON / MPOR</title>
  <style>
    body {{
      font-family: "Segoe UI", -apple-system, sans-serif;
      background-color: #F4EFE6;
      color: #2C2B28;
      margin: 0;
      padding: 28px 20px;
    }}
    .wrap {{
      max-width: 860px;
      margin: 0 auto;
      background: #FFFCF6;
      border: 2px dotted #CDB892;
      border-radius: 16px;
      padding: 28px;
      box-shadow: 0 4px 16px rgba(42,32,16,0.07);
    }}
    .top-bar {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
      border-bottom: 2px solid #CDB892;
      padding-bottom: 16px;
      margin-bottom: 20px;
    }}
    .kicker {{
      font-size: 0.74rem;
      font-weight: 700;
      letter-spacing: 0.14em;
      text-transform: uppercase;
      color: #8A7350;
      margin: 0 0 4px 0;
    }}
    h1 {{
      margin: 0;
      font-size: 1.45rem;
      color: #1F3A5F;
    }}
    .btn-back {{
      text-decoration: none;
      font-size: 0.82rem;
      font-weight: 700;
      color: #FFF8EC;
      background: #1F3A5F;
      padding: 8px 16px;
      border-radius: 20px;
    }}
    .btn-back:hover {{ background: #2F8291; }}
    .hist-list {{
      display: flex;
      flex-direction: column;
      gap: 12px;
    }}
    a.hist-card {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      text-decoration: none;
      background: #FAF6ED;
      border: 1px solid #E2D5BE;
      border-left: 5px solid #1F3A5F;
      border-radius: 10px;
      padding: 14px 18px;
      color: #1F3A5F;
      transition: transform 0.12s ease, background 0.12s ease;
    }}
    a.hist-card:hover {{
      transform: translateX(3px);
      background: #F3EBD9;
      border-left-color: #D2694A;
    }}
    .hist-date {{
      font-size: 1rem;
      font-weight: 700;
    }}
    .hist-sub {{
      margin: 4px 0 0 0;
      font-size: 0.82rem;
      color: #6B6457;
    }}
    .hist-arrow {{
      font-size: 0.82rem;
      font-weight: 700;
      color: #D2694A;
      white-space: nowrap;
    }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="top-bar">
      <div>
        <p class="kicker">DECON · DIRETORIA DE ASSUNTOS ECONÔMICOS · MPOR</p>
        <h1>📚 Repositório Histórico de Clippings Diários</h1>
      </div>
      <a class="btn-back" href="../clipping.html">← Voltar ao Clipping Atual</a>
    </div>
    <div class="hist-list">
      {''.join(itens_html)}
    </div>
  </div>
</body>
</html>"""

    caminho_catalogo = os.path.join(pasta_historico, "index.html")
    with open(caminho_catalogo, "w", encoding="utf-8") as f:
        f.write(catalogo_html)
    return caminho_catalogo


def gerar_resumo_whatsapp(dados_curados, data_formatada, processos_recentes=None):
    """Gera o texto executivo formatado para colar no Grupo da Diretoria no WhatsApp."""
    linhas = [
        f"🧭 *CLIPPING DIÁRIO EXECUTIVO — DECON / MPOR*",
        f"📅 _{data_formatada}_",
        "",
    ]
    icones = {
        "infra": ("⚓", "Transportes, Logística & Outorgas"),
        "estatais": ("🏢", "Estatais & Autoridades Portuárias"),
        "internacional": ("🌐", "Infraestrutura Internacional"),
        "energia": ("⚡", "Energia"),
        "seguros": ("🛡️", "Seguros & Grandes Riscos"),
        "carbono": ("🍃", "Carbono & Transição Climática"),
        "divida": ("📈", "Dívida & Mercado de Capitais"),
        "politica": ("🏛️", "Política & Articulação Institucional"),
        "economia": ("💵", "Economia & Política Fiscal/Tributária"),
        "tech": ("🔍", "Tecnologia, IA & Gestão"),
    }
    for chave, (emoji, nome) in icones.items():
        itens = dados_curados.get(chave, [])
        if not itens:
            continue
        destaques = [it for it in itens if it.get("camada") == "destaque"][:2] or itens[:2]
        linhas.append(f"{emoji} *{nome}*")
        for it in destaques:
            linhas.append(f"• [{it.get('fonte', '')}] {it.get('titulo', '')}")
        linhas.append("")

    qtd_part = len(processos_recentes or [])
    if qtd_part > 0:
        linhas.append(f"🏛️ *Brasil Participativo (48h):* {qtd_part} novo(s) processo(s) aberto(s).")
        linhas.append("")

    linhas.append("🔗 *Acesse o Painel Completo:*")
    linhas.append("https://mdagavea.github.io/inteligencia-regulatoria/clipping.html")
    return "\n".join(linhas)


ORDEM_ORGAOS_ATOS_DIA = [
    "ANTT",
    "ANTAQ",
    "ANAC",
    "ANP",
    "Presidência da República",
    "Ministério de Portos e Aeroportos",
    "Ministério dos Transportes",
    "Programa de Parcerias de Investimentos (PPI)",
]

ORDEM_OUTROS_MINISTERIOS_DEBENTURES = [
    "Ministério das Cidades",
    "Ministério de Minas e Energia",
    "Ministério das Comunicações",
    "Ministério da Integração e do Desenvolvimento Regional",
]

AVISO_FONTE_PDF_DOU = (
    "Fonte: PDF das seções do Diário Oficial (INLABS indisponível); "
    "órgão e texto podem ter imprecisão."
)


def _esc_html_ato(texto: str) -> str:
    return (texto or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _truncar_rotulo_curto(texto: str, limite: int = 90) -> str:
    limpa = " ".join(str(texto or "").split()).strip(" ,;-")
    if len(limpa) <= limite:
        return limpa
    corte = limpa[: limite - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (corte or limpa[: limite - 1]) + "…"


def _rotulo_ato_informativo_debentures(ato: dict) -> str:
    """Extrai o nome do projeto (ou da empresa, se o projeto não vier no título/ementa) para o bloco enxuto."""
    titulo = str(ato.get("titulo") or "").strip()
    ementa = str(ato.get("ementa") or "").strip()
    empresa = str(ato.get("empresa") or "").strip()
    base = f"{titulo} {ementa}".strip()

    if not empresa and base:
        for padrao_emp in (
            r"propost[oa]\s+pel[oa]\s+([A-ZÀ-Ú0-9][^;\(\)]{3,110}?)(?:\s*\(|,\s*(?:CNPJ|inscrit|nos\s+termos|para\s+fins|com\s+sede)|;|\.\s|\.$|$)",
            r"apresentad[oa]\s+pel[oa]\s+([A-ZÀ-Ú0-9][^;\(\)]{3,110}?)(?:\s*\(|,\s*(?:CNPJ|inscrit|nos\s+termos|para\s+fins|com\s+sede)|;|\.\s|\.$|$)",
            r"titularidade\s+d[aeo]\s+(?:empresa\s+)?([A-ZÀ-Ú0-9][^;\(\)]{3,110}?)(?:\s*\(|,\s*(?:CNPJ|inscrit|nos\s+termos|para\s+fins|com\s+sede)|;|\.\s|\.$|$)",
            r"da\s+empresa\s+([A-ZÀ-Ú0-9][^;\(\)]{3,110}?)(?:\s*\(|,\s*(?:CNPJ|inscrit|nos\s+termos|para\s+fins|com\s+sede)|;|\.\s|\.$|$)",
            r"pessoa\s+jur[íi]dica\s+([A-ZÀ-Ú0-9][^;\(\)]{3,110}?)(?:\s*\(|,\s*(?:CNPJ|inscrit|nos\s+termos|para\s+fins|com\s+sede)|;|\.\s|\.$|$)",
        ):
            m_emp = re.search(padrao_emp, base, re.I)
            if m_emp:
                cand_emp = m_emp.group(1).strip(" ,;-")
                if re.search(r"\bS\.A$", cand_emp, re.I):
                    cand_emp += "."
                empresa = cand_emp
                break

    projeto = ""
    if base:
        m_den = re.search(
            r"denominad[oa]s?\s+[\"“']?([^\"”';\.\(\)]+?)(?=[\"”']?(?:,|\.|;|\(|\s+de\s+titularidade|\s+propost[oa]|\s+apresentad[oa]|\s+localizad[oa]|\s+para\s+fins|$))",
            base,
            re.I,
        )
        if m_den and len(m_den.group(1).strip()) > 3:
            projeto = m_den.group(1).strip(" ,;-.\"'“”")

    if not projeto and ementa:
        m_proj = re.search(
            r"\b(?:do|o)\s+(?!projeto\s+priorit[áa]rio\b)(Projeto(?:\s+[^\.,;\(\)]{3,110}?)?)(?=\s+propost[oa]\s+pel|\s+apresentad[oa]\s+pel|\s+de\s+titularidade|\s+da\s+empresa|\s+para\s+fins|\s+nos\s+termos|,|\.|;|\(|$)",
            ementa,
            re.I,
        )
        if m_proj:
            cand = m_proj.group(1).strip(" ,;-.")
            eh_generico = bool(
                re.match(
                    r"^projeto(?:\s+de\s+investimento)?(?:\s+(?:em|na\s+área\s+de|no\s+setor\s+de)\s+(?:infraestrutura\s+(?:de\s+)?)?[\wÀ-ú\s]{3,45})?$",
                    cand,
                    re.I,
                )
            )
            if cand and (not eh_generico or not empresa):
                projeto = cand

    escolhido = projeto or empresa or titulo or "Portaria"
    return _truncar_rotulo_curto(escolhido, 90)


def _agrupar_atos_informativos_debentures(atos_info):
    grupos = {}
    for a in atos_info:
        org = a.get("orgao") or "Outros"
        grupos.setdefault(org, []).append(a)
    orgaos_ordenados = [o for o in ORDEM_OUTROS_MINISTERIOS_DEBENTURES if o in grupos] + [
        o for o in grupos if o not in ORDEM_OUTROS_MINISTERIOS_DEBENTURES
    ]
    return [(org, grupos[org]) for org in orgaos_ordenados]


def _render_bloco_informativo_debentures_painel(atos_info):
    if not atos_info:
        return ""
    linhas = []
    for org, lista in _agrupar_atos_informativos_debentures(atos_info):
        links = []
        for a in lista:
            rotulo = _esc_html_ato(_rotulo_ato_informativo_debentures(a))
            lk = _esc_html_ato(a.get("link", "#"))
            tit_title = _esc_html_ato(a.get("titulo", ""))
            id_ato = _esc_html_ato(a.get("id_ato", ""))
            attr_id = f' data-ato-id="{id_ato}"' if id_ato else ""
            attr_title = f' title="{tit_title}"' if tit_title else ""
            marca = _esc_html_ato(a.get("marca", ""))
            marca_txt = f" {marca}" if marca else ""
            links.append(
                f'<a href="{lk}" target="_blank" rel="noopener noreferrer" '
                f'style="color:#1F3A5F;text-decoration:underline;"{attr_id}{attr_title}>{rotulo}</a>{marca_txt}'
            )
        linhas.append(
            f'<div style="font-size:13px;line-height:1.45;margin:3px 0;color:#2C2B28;">'
            f'<strong>{_esc_html_ato(org)} ({len(lista)}):</strong> '
            f'{" · ".join(links)}</div>'
        )
    return (
        '<div class="subsection" data-bloco-informativo="debentures-outros-ministerios" '
        'style="margin-top:14px;padding:10px 12px;background:#FAF6ED;border:1px solid #E2D5BE;'
        'border-left:3px solid #8A7350;border-radius:6px;">'
        '<div class="subsection-title" style="margin-bottom:6px;color:#6B5314;">'
        'Debêntures incentivadas — outros ministérios (informativo)</div>'
        f'{"".join(linhas)}</div>'
    )


def _render_bloco_informativo_debentures_email(atos_info):
    if not atos_info:
        return ""
    linhas = []
    for org, lista in _agrupar_atos_informativos_debentures(atos_info):
        links = []
        for a in lista:
            rotulo = _esc_html_ato(_rotulo_ato_informativo_debentures(a))
            lk = _esc_html_ato(a.get("link", "#"))
            marca = _esc_html_ato(a.get("marca", ""))
            marca_txt = f" {marca}" if marca else ""
            links.append(f'<a href="{lk}">{rotulo}</a>{marca_txt}')
        linhas.append(
            f'<div class="ail"><strong>{_esc_html_ato(org)} ({len(lista)}):</strong> '
            f'{" · ".join(links)}</div>'
        )
    return (
        '<div class="ai" data-bloco-informativo="debentures-outros-ministerios">'
        '<div class="ait">Debêntures — outros ministérios (informativo)</div>'
        f'{"".join(linhas)}</div>'
    )


def _render_blocos_atos_painel(atos):
    atos_principais = [a for a in atos if not a.get("informativo")]
    atos_informativos = [a for a in atos if a.get("informativo")]
    grupos = {}
    for a in atos_principais:
        org = a.get("orgao") or "Outros"
        grupos.setdefault(org, []).append(a)
    orgaos_ordenados = [o for o in ORDEM_ORGAOS_ATOS_DIA if o in grupos] + [
        o for o in grupos if o not in ORDEM_ORGAOS_ATOS_DIA
    ]
    blocos_org = []
    for org in orgaos_ordenados:
        itens_org = []
        for a in grupos[org]:
            tit = _esc_html_ato(a.get("titulo", ""))
            em = _esc_html_ato(a.get("ementa", ""))
            lk = _esc_html_ato(a.get("link", "#"))
            tp = _esc_html_ato(a.get("tipo", ""))
            marca = _esc_html_ato(a.get("marca", ""))
            id_ato = _esc_html_ato(a.get("id_ato", ""))
            attr_id = f' data-ato-id="{id_ato}"' if id_ato else ""
            marca_html = (
                f' <span style="font-size:11.5px;font-weight:600;color:#8A5A12;">{marca}</span>'
                if marca
                else ""
            )
            em_html = f'<p class="news-desc" style="margin-top:3px;">{em}</p>' if em else ""
            itens_org.append(f"""
              <div class="news-item" style="margin-bottom:8px;"{attr_id}>
                <div class="news-meta">
                  <span class="source-tag">{tp or 'Ato DOU'}</span>
                </div>
                <a class="news-link" href="{lk}" target="_blank" rel="noopener noreferrer">{tit}</a>{marca_html}
                {em_html}
              </div>""")
        blocos_org.append(f"""
            <div class="subsection" style="margin-bottom:12px;">
              <div class="subsection-title">{_esc_html_ato(org)} ({len(grupos[org])})</div>
              {''.join(itens_org)}
            </div>""")
    return "".join(blocos_org) + _render_bloco_informativo_debentures_painel(atos_informativos)


def _data_curta_vespera(atos_vespera: dict) -> str:
    dc = str(atos_vespera.get("data_curta") or "").strip()
    if dc:
        return dc
    dbr = str(atos_vespera.get("data_br") or "").strip()
    if len(dbr) >= 5 and dbr[2] == "/":
        return dbr[:5]
    diso = str(atos_vespera.get("data") or "").strip()
    if len(diso) >= 10 and diso[4] == "-":
        p = diso[:10].split("-")
        return f"{p[2]}/{p[1]}"
    return ""


def render_secao_atos_do_dia(atos_do_dia):
    """Renderiza a seção 'Atos do dia' (DOU Seção 1, lista fechada) no painel web, agrupada por órgão."""
    if atos_do_dia is None:
        return ""
    disponivel = bool(atos_do_dia.get("disponivel", False))
    atos = atos_do_dia.get("atos") or []
    data_br = _esc_html_ato(atos_do_dia.get("data_br") or "")

    aviso_pdf_html = ""
    if disponivel and (atos_do_dia.get("fonte") or "").strip().lower() == "pdf":
        aviso_pdf_html = (
            f'<div class="empty-note" style="padding:10px 14px;margin-bottom:12px;color:#8A5A12;'
            f'background:#FFF4D6;border-radius:8px;border:1px solid #E6D3A0;">⚠️ {_esc_html_ato(AVISO_FONTE_PDF_DOU)}</div>'
        )

    if disponivel and atos_do_dia.get("aviso_parcial"):
        aviso_pdf_html += (
            f'<div class="empty-note" style="padding:10px 14px;margin-bottom:12px;color:#8A5A12;'
            f'background:#FFF4D6;border-radius:8px;border:1px solid #E6D3A0;">⚠️ {_esc_html_ato(atos_do_dia["aviso_parcial"])}</div>'
        )

    if not disponivel:
        aviso_txt = _esc_html_ato(atos_do_dia.get("aviso") or "Diário Oficial indisponível hoje.")
        corpo = f'<div class="empty-note" style="padding:12px 16px;color:#8A5A12;background:#FFF4D6;border-radius:8px;border:1px solid #E6D3A0;">⚠️ {aviso_txt}</div>'
        badge = "DOU indisponível"
    elif not atos:
        corpo = aviso_pdf_html + '<div class="empty-note" style="padding:12px 16px;">Nenhum ato da lista no Diário Oficial de hoje.</div>'
        badge = "0 atos"
    else:
        corpo = aviso_pdf_html + _render_blocos_atos_painel(atos)
        badge = f"{len(atos)} ato{'s' if len(atos) != 1 else ''}"

    titulo_data = f" ({data_br})" if data_br else ""
    secao_principal = f"""
    <section id="atos-do-dia" class="theme-card" style="margin:0 0 18px 0;border-top:4px solid #1F3A5F;">
      <div class="card-header">
        <div class="card-header-left">
          <h2 class="card-title">📜 Atos do dia — Diário Oficial da União{titulo_data}</h2>
        </div>
        <span class="item-count-badge">{badge}</span>
      </div>
      <div class="card-body">
        {corpo}
      </div>
    </section>"""

    atos_vesp = atos_do_dia.get("atos_vespera")
    if isinstance(atos_vesp, dict) and atos_vesp.get("disponivel") and atos_vesp.get("atos"):
        lista_v = atos_vesp.get("atos") or []
        data_curta = _esc_html_ato(_data_curta_vespera(atos_vesp))
        badge_v = f"{len(lista_v)} ato{'s' if len(lista_v) != 1 else ''}"
        corpo_v = _render_blocos_atos_painel(lista_v)
        secao_vesp = f"""
    <section id="atos-vespera" class="theme-card" style="margin:0 0 18px 0;border-top:4px solid #1F3A5F;">
      <div class="card-header" style="background:#1F3A5F;">
        <div class="card-header-left">
          <h2 class="card-title">📜 Atos de {data_curta} que chegaram depois</h2>
        </div>
        <span class="item-count-badge" style="color:#1F3A5F;">{badge_v}</span>
      </div>
      <div class="card-body">
        {corpo_v}
      </div>
    </section>"""
        return secao_principal + secao_vesp

    return secao_principal


LIMITE_EMAIL_BYTES = 92_000
ULTIMO_ORCAMENTO_EMAIL = {}


def obter_orcamento_email() -> dict:
    """Retorna os dados do último orçamento de tamanho do e-mail gerado (bytes, limite, degrau)."""
    return dict(ULTIMO_ORCAMENTO_EMAIL)


def _registrar_orcamento_email_no_diagnostico(info: dict):
    """Acrescenta o degrau/orçamento do e-mail ao diagnostico_AAAA-MM-DD.json do dia, se já existir."""
    try:
        import json
        from pathlib import Path
        hoje_iso = datetime.now().strftime("%Y-%m-%d")
        arq_diag = Path(__file__).resolve().parent / "diagnostico" / f"diagnostico_{hoje_iso}.json"
        if not arq_diag.exists():
            return
        dados = json.loads(arq_diag.read_text(encoding="utf-8"))
        if isinstance(dados, dict):
            dados["orcamento_email"] = dict(info)
            arq_diag.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _render_blocos_atos_email(atos, incluir_ementa=True):
    atos_principais = [a for a in atos if not a.get("informativo")]
    atos_informativos = [a for a in atos if a.get("informativo")]
    grupos = {}
    for a in atos_principais:
        grupos.setdefault(a.get("orgao") or "Outros", []).append(a)
    orgaos_ordenados = [o for o in ORDEM_ORGAOS_ATOS_DIA if o in grupos] + [
        o for o in grupos if o not in ORDEM_ORGAOS_ATOS_DIA
    ]
    partes = []
    for org in orgaos_ordenados:
        linhas_a = []
        for a in grupos[org]:
            tit = _esc_html_ato(a.get("titulo", ""))
            texto_em_email = a.get("resumo_email") or a.get("ementa", "")
            em = _esc_html_ato(texto_em_email) if incluir_ementa else ""
            lk = _esc_html_ato(a.get("link", "#"))
            marca = _esc_html_ato(a.get("marca", ""))
            marca_span = f' <span class="am">{marca}</span>' if marca else ""
            em_div = f'<div class="ae">{em}</div>' if em else ""
            linhas_a.append(
                f'<div class="ato"><a href="{lk}" class="al">{tit}</a>{marca_span}{em_div}</div>'
            )
        partes.append(f'<div class="ao">{_esc_html_ato(org)}</div>' + "".join(linhas_a))
    return "".join(partes) + _render_bloco_informativo_debentures_email(atos_informativos)


def render_secao_atos_do_dia_email(atos_do_dia, incluir_ementa=True):
    """Renderiza a seção 'Atos do dia' no corpo do e-mail corporativo (enxuto; opcionalmente sem ementa longa)."""
    if atos_do_dia is None:
        return ""
    disponivel = bool(atos_do_dia.get("disponivel", False))
    atos = atos_do_dia.get("atos") or []
    aviso_pdf_email = ""
    if disponivel and (atos_do_dia.get("fonte") or "").strip().lower() == "pdf":
        aviso_pdf_email = (
            f'<div style="font-size:12.5px;color:#8A5A12;margin-bottom:8px;">⚠️ {_esc_html_ato(AVISO_FONTE_PDF_DOU)}</div>'
        )
    if disponivel and atos_do_dia.get("aviso_parcial"):
        aviso_pdf_email += (
            f'<div style="font-size:12.5px;color:#8A5A12;margin-bottom:8px;">⚠️ {_esc_html_ato(atos_do_dia["aviso_parcial"])}</div>'
        )
    if not disponivel:
        aviso_txt = _esc_html_ato(atos_do_dia.get("aviso") or "Diário Oficial indisponível hoje.")
        conteudo = f'<div style="font-size:13px;color:#8A5A12;">⚠️ {aviso_txt}</div>'
    elif not atos:
        conteudo = aviso_pdf_email + '<div style="font-size:13px;color:#6B6457;">Nenhum ato da lista no Diário Oficial de hoje.</div>'
    else:
        conteudo = aviso_pdf_email + _render_blocos_atos_email(atos, incluir_ementa=incluir_ementa)

    bloco_principal = (
        '<div class="card" style="border-top:4px solid #1F3A5F;">'
        '<h3 class="vh" style="color:#1F3A5F;">📜 Atos do dia — Diário Oficial da União</h3>'
        f'{conteudo}</div>'
    )

    atos_vesp = atos_do_dia.get("atos_vespera")
    if isinstance(atos_vesp, dict) and atos_vesp.get("disponivel") and atos_vesp.get("atos"):
        data_curta = _esc_html_ato(_data_curta_vespera(atos_vesp))
        conteudo_v = _render_blocos_atos_email(atos_vesp.get("atos") or [], incluir_ementa=incluir_ementa)
        bloco_vesp = (
            '<div class="card" style="border-top:4px solid #1F3A5F;">'
            f'<h3 class="vh" style="color:#1F3A5F;">📜 Atos de {data_curta} que chegaram depois</h3>'
            f'{conteudo_v}</div>'
        )
        return bloco_principal + bloco_vesp

    return bloco_principal


def _truncar_ementa_congresso(texto: str, limite: int = 240) -> str:
    limpa = " ".join(str(texto or "").split())
    if len(limpa) <= limite:
        return limpa
    corte = limpa[: limite - 1].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return (corte or limpa[: limite - 1]) + "…"


def _formatar_data_congresso(data_iso: str) -> str:
    if len(str(data_iso or "")) >= 10 and str(data_iso)[4] == "-":
        p = str(data_iso)[:10].split("-")
        return f"{p[2]}/{p[1]}/{p[0]}"
    return str(data_iso or "")


def _obter_blocos_exibicao_congresso(congresso):
    """A-102: retorna (blocos_cfg, total_exibidos, texto_fora) usando 'exibicao' quando presente ou fallback legado."""
    exib = congresso.get("exibicao")
    if isinstance(exib, dict):
        props = exib.get("proposicoes") or []
        reqs_ex = exib.get("requerimentos_exibidos") or []
        fora_cfg = exib.get("requerimentos_fora_contagem") or congresso.get("requerimentos_fora_contagem") or {}
        texto_fora = str(fora_cfg.get("texto_resumo") or "").strip()
        blocos = [
            ("Proposições em movimentação", props),
            ("Requerimentos e fiscalização", reqs_ex),
        ]
        return blocos, len(props) + len(reqs_ex), texto_fora

    tram = congresso.get("tramitacao") or []
    novas = congresso.get("novas") or []
    reqs = congresso.get("requerimentos") or []
    blocos = [
        ("Tramitação", tram),
        ("Novas proposições", novas),
        ("Requerimentos e fiscalização", reqs),
    ]
    return blocos, len(tram) + len(novas) + len(reqs), ""


def render_secao_congresso(congresso):
    """Renderiza a seção 'Congresso' (Câmara e Senado) no painel web, após 'Atos do dia'."""
    if congresso is None:
        return ""
    disponivel = bool(congresso.get("disponivel", False))
    aviso_falha = _esc_html_ato(congresso.get("aviso_falha") or "")
    janela_br = _esc_html_ato(congresso.get("janela_br") or "")
    blocos_cfg, total, texto_fora = _obter_blocos_exibicao_congresso(congresso)
    usa_exibicao = isinstance(congresso.get("exibicao"), dict)
    limite_em = 400 if usa_exibicao else 240

    partes = []
    if not disponivel:
        msg = aviso_falha or "Falha na consulta às interfaces oficiais da Câmara e do Senado."
        partes.append(
            f'<div class="empty-note" style="padding:12px 16px;color:#8A5A12;background:#FFF4D6;'
            f'border-radius:8px;border:1px solid #E6D3A0;">⚠️ {msg}</div>'
        )
        badge = "Fonte indisponível"
    else:
        if aviso_falha:
            partes.append(
                f'<div class="empty-note" style="padding:10px 14px;margin-bottom:12px;color:#8A5A12;'
                f'background:#FFF4D6;border-radius:8px;border:1px solid #E6D3A0;">⚠️ Aviso de fonte: {aviso_falha}</div>'
            )
        if total == 0 and not texto_fora:
            partes.append(
                '<div class="empty-note" style="padding:12px 16px;">Sem movimentação dos temas acompanhados na véspera.</div>'
            )
            badge = "0 itens"
        else:
            for titulo_bloco, itens_bloco in blocos_cfg:
                if not itens_bloco:
                    continue
                itens_html = []
                for it in itens_bloco:
                    casa = _esc_html_ato(it.get("casa") or "")
                    ident = _esc_html_ato(it.get("identificacao") or "")
                    texto_base = it.get("texto_oficial") or it.get("ementa") or ""
                    em = _esc_html_ato(_truncar_ementa_congresso(texto_base, limite_em))
                    ev = _esc_html_ato(it.get("evento") or "")
                    dt_br = _esc_html_ato(_formatar_data_congresso(it.get("data_evento") or ""))
                    org = _esc_html_ato(it.get("orgao") or "")
                    ant = _esc_html_ato(it.get("anteriores_resumo") or "")
                    lk = _esc_html_ato(it.get("url") or "#")
                    meta_org = f" · {org}" if org else ""
                    meta_ev = f"{ev} · {dt_br}" if dt_br else ev
                    ant_html = (
                        f'<div style="font-size:11.5px;color:#6B6457;margin-top:2px;">antes: {ant}</div>'
                        if ant
                        else ""
                    )
                    itens_html.append(f"""
              <div class="news-item" style="margin-bottom:10px;">
                <div class="news-meta">
                  <span class="source-tag">{casa}</span>
                  <span style="font-size:11.5px;color:#5B5548;font-weight:600;">{meta_ev}{meta_org}</span>
                </div>
                <a class="news-link" href="{lk}" target="_blank" rel="noopener noreferrer">{ident}</a>
                {ant_html}
                <p class="news-desc" style="margin-top:3px;">{em}</p>
              </div>""")
                partes.append(f"""
            <div class="subsection" style="margin-bottom:12px;">
              <div class="subsection-title">{titulo_bloco} ({len(itens_bloco)})</div>
              {''.join(itens_html)}
            </div>""")
            if texto_fora:
                partes.append(
                    f'<div class="empty-note" style="padding:8px 12px;margin-top:6px;font-size:12px;color:#6B6457;">'
                    f'{_esc_html_ato(texto_fora)}</div>'
                )
            badge = f"{total} ite{'ns' if total != 1 else 'm'}"

    titulo_data = f" ({janela_br})" if janela_br else ""
    return f"""
    <section id="congresso" class="theme-card" style="margin:0 0 18px 0;border-top:4px solid #6B2D46;">
      <div class="card-header">
        <div class="card-header-left">
          <h2 class="card-title">🏛️ Congresso — Câmara e Senado{titulo_data}</h2>
        </div>
        <span class="item-count-badge">{badge}</span>
      </div>
      <div class="card-body">
        {''.join(partes)}
      </div>
    </section>"""


def render_secao_congresso_email(congresso, incluir_ementa=True):
    """Renderiza a seção 'Congresso' no corpo do e-mail corporativo, após 'Atos do dia'."""
    if congresso is None:
        return ""
    disponivel = bool(congresso.get("disponivel", False))
    aviso_falha = _esc_html_ato(congresso.get("aviso_falha") or "")
    janela_br = _esc_html_ato(congresso.get("janela_br") or "")
    blocos_cfg, total, texto_fora = _obter_blocos_exibicao_congresso(congresso)

    partes = []
    if not disponivel:
        msg = aviso_falha or "Falha na consulta às interfaces oficiais da Câmara e do Senado."
        partes.append(f'<div style="font-size:13px;color:#8A5A12;">⚠️ {msg}</div>')
    else:
        if aviso_falha:
            partes.append(f'<div style="font-size:12.5px;color:#8A5A12;margin-bottom:8px;">⚠️ Aviso de fonte: {aviso_falha}</div>')
        if total == 0 and not texto_fora:
            partes.append('<div style="font-size:13px;color:#6B6457;">Sem movimentação dos temas acompanhados na véspera.</div>')
        else:
            for titulo_bloco, itens_bloco in blocos_cfg:
                if not itens_bloco:
                    continue
                linhas = []
                for it in itens_bloco:
                    casa = _esc_html_ato(it.get("casa") or "")
                    ident = _esc_html_ato(it.get("identificacao") or "")
                    texto_base = it.get("texto_oficial") or it.get("ementa") or ""
                    em = _esc_html_ato(_truncar_ementa_congresso(texto_base, 180)) if incluir_ementa else ""
                    ev = _esc_html_ato(it.get("evento") or "")
                    dt_br = _esc_html_ato(_formatar_data_congresso(it.get("data_evento") or ""))
                    org = _esc_html_ato(it.get("orgao") or "")
                    ant = _esc_html_ato(it.get("anteriores_resumo") or "")
                    lk = _esc_html_ato(it.get("url") or "#")
                    meta_org = f" · {org}" if org else ""
                    meta_ev = f"{ev} · {dt_br}" if dt_br else ev
                    ant_span = f' <span class="am">(antes: {ant})</span>' if ant else ""
                    em_div = f'<div class="ae">{em}</div>' if em else ""
                    linhas.append(
                        f'<div class="ato" style="border-left-color:#6B2D46;">'
                        f'<a href="{lk}" class="al">[{casa}] {ident}</a> '
                        f'<span class="am">{meta_ev}{meta_org}</span>{ant_span}{em_div}</div>'
                    )
                partes.append(f'<div class="ao">{titulo_bloco} ({len(itens_bloco)})</div>' + "".join(linhas))
            if texto_fora:
                partes.append(
                    f'<div style="font-size:12px;color:#6B6457;margin-top:8px;">{_esc_html_ato(texto_fora)}</div>'
                )

    titulo_data = f" ({janela_br})" if janela_br else ""
    return (
        '<div class="card" style="border-top:4px solid #6B2D46;">'
        f'<h3 class="vh" style="color:#6B2D46;">🏛️ Congresso — Câmara e Senado{titulo_data}</h3>'
        f'{"".join(partes)}</div>'
    )


_DIAS_SEMANA_PT = ("Segunda-feira", "Terça-feira", "Quarta-feira", "Quinta-feira", "Sexta-feira", "Sábado", "Domingo")


def _formatar_dia_agenda(data_iso: str) -> str:
    try:
        dt = datetime.strptime(str(data_iso)[:10], "%Y-%m-%d")
        return f"{dt.strftime('%d/%m/%Y')} — {_DIAS_SEMANA_PT[dt.weekday()]}"
    except Exception:
        return _formatar_data_congresso(data_iso)


def render_secao_agenda(agenda):
    """Renderiza a seção 'Agenda dos próximos dias' (STF, TCU e Congresso) no painel web, após 'Congresso'."""
    if agenda is None:
        return ""
    disponivel = bool(agenda.get("disponivel", False))
    avisos = agenda.get("avisos_falha") or ([] if not agenda.get("aviso_falha") else [agenda["aviso_falha"]])
    janela_br = _esc_html_ato(agenda.get("janela_br") or "")
    eventos = agenda.get("eventos") or []

    partes = []
    if not disponivel:
        msg = _esc_html_ato(" | ".join(avisos) if avisos else "Falha na consulta às fontes oficiais da Agenda (STF, TCU, Câmara e Senado).")
        partes.append(
            f'<div class="empty-note" style="padding:12px 16px;color:#8A5A12;background:#FFF4D6;'
            f'border-radius:8px;border:1px solid #E6D3A0;">⚠️ {msg}</div>'
        )
        badge = "Fontes indisponíveis"
    else:
        if avisos:
            aviso_txt = _esc_html_ato(" | ".join(avisos))
            partes.append(
                f'<div class="empty-note" style="padding:10px 14px;margin-bottom:12px;color:#8A5A12;'
                f'background:#FFF4D6;border-radius:8px;border:1px solid #E6D3A0;">⚠️ Aviso de fonte: {aviso_txt}</div>'
            )
        if not eventos:
            partes.append(
                '<div class="empty-note" style="padding:12px 16px;">Sem eventos dos temas acompanhados nos próximos 7 dias.</div>'
            )
            badge = "0 eventos"
        else:
            por_dia = {}
            for ev in eventos:
                por_dia.setdefault(ev.get("data") or "", []).append(ev)
            for dt_iso in sorted(por_dia.keys()):
                itens_dia = []
                for ev in por_dia[dt_iso]:
                    id_ev = _esc_html_ato(ev.get("id_evento") or "")
                    attr_id = f' data-agenda-id="{id_ev}"' if id_ev else ""
                    casa = _esc_html_ato(ev.get("casa") or "")
                    org_sig = _esc_html_ato(ev.get("orgao_sigla") or "")
                    hora = _esc_html_ato(ev.get("hora") or "")
                    tipo = _esc_html_ato(ev.get("tipo") or "")
                    assunto = _esc_html_ato(_truncar_ementa_congresso(ev.get("assunto") or "", 240))
                    lk = _esc_html_ato(ev.get("link") or "#")
                    selo_novo = (
                        ' <span style="background:#D2694A;color:#FFF8EC;padding:1px 6px;border-radius:8px;'
                        'font-size:10.5px;font-weight:700;letter-spacing:0.04em;">NOVO</span>'
                        if ev.get("novo")
                        else ""
                    )
                    meta_partes = [p for p in (hora, org_sig, tipo) if p]
                    meta_str = " · ".join(meta_partes)
                    procs = ev.get("processos") or []
                    total_pauta = int(ev.get("total_itens_pauta") or 0)
                    outros_pauta = ev.get("outros_itens_pauta") or []
                    procs_html = ""
                    if procs:
                        linhas_p = [
                            f"<li><strong>{_esc_html_ato(p.get('identificacao') or '')}</strong>: "
                            f"{_esc_html_ato(_truncar_ementa_congresso(p.get('ementa') or '', 150))}</li>"
                            for p in procs
                        ]
                        n_outros = max(0, total_pauta - len(procs)) if total_pauta > len(procs) else len(outros_pauta)
                        outros_li = ""
                        if n_outros > 0:
                            amostra = ", ".join(_esc_html_ato(x) for x in outros_pauta[:4])
                            sufixo = f" (ex.: {amostra})" if amostra else ""
                            outros_li = f'<li style="color:#6B6457;">+ outros {n_outros} item(ns) na pauta{sufixo}</li>'
                        procs_html = f'<ul style="margin:4px 0 0 18px;padding:0;font-size:12px;color:#4B463D;">{"".join(linhas_p)}{outros_li}</ul>'
                    convs = ev.get("convidados") or []
                    conv_html = ""
                    if convs:
                        conv_txt = _esc_html_ato("; ".join(convs[:3]))
                        conv_html = f'<div style="font-size:11.5px;color:#6B6457;margin-top:3px;"><strong>Convidados:</strong> {conv_txt}</div>'
                    itens_dia.append(f"""
              <div class="news-item" style="margin-bottom:10px;"{attr_id}>
                <div class="news-meta">
                  <span class="source-tag">{casa}</span>
                  <span style="font-size:11.5px;color:#5B5548;font-weight:600;">{meta_str}</span>{selo_novo}
                </div>
                <a class="news-link" href="{lk}" target="_blank" rel="noopener noreferrer">{assunto}</a>
                {procs_html}
                {conv_html}
              </div>""")
                partes.append(f"""
            <div class="subsection" style="margin-bottom:12px;">
              <div class="subsection-title">📅 {_esc_html_ato(_formatar_dia_agenda(dt_iso))} ({len(por_dia[dt_iso])})</div>
              {''.join(itens_dia)}
            </div>""")
            badge = f"{len(eventos)} evento{'s' if len(eventos) != 1 else ''}"

    titulo_data = f" ({janela_br})" if janela_br else ""
    return f"""
    <section id="agenda-proximos-dias" class="theme-card" style="margin:0 0 18px 0;border-top:4px solid #2F8291;">
      <div class="card-header">
        <div class="card-header-left">
          <h2 class="card-title">🗓️ Agenda Institucional e Regulatória{titulo_data}</h2>
        </div>
        <span class="item-count-badge">{badge}</span>
      </div>
      <div class="card-body">
        {''.join(partes)}
      </div>
    </section>"""


def render_secao_agenda_email(agenda, incluir_detalhes=True):
    """Renderiza a seção 'Agenda dos próximos dias' no e-mail corporativo, após 'Congresso'."""
    if agenda is None:
        return ""
    disponivel = bool(agenda.get("disponivel", False))
    avisos = agenda.get("avisos_falha") or ([] if not agenda.get("aviso_falha") else [agenda["aviso_falha"]])
    janela_br = _esc_html_ato(agenda.get("janela_br") or "")
    eventos = agenda.get("eventos") or []

    partes = []
    if not disponivel:
        msg = _esc_html_ato(" | ".join(avisos) if avisos else "Falha na consulta às fontes oficiais da Agenda.")
        partes.append(f'<div style="font-size:13px;color:#8A5A12;">⚠️ {msg}</div>')
    else:
        if avisos:
            aviso_txt = _esc_html_ato(" | ".join(avisos))
            partes.append(f'<div style="font-size:12.5px;color:#8A5A12;margin-bottom:8px;">⚠️ Aviso de fonte: {aviso_txt}</div>')
        if not eventos:
            partes.append('<div style="font-size:13px;color:#6B6457;">Sem eventos dos temas acompanhados nos próximos 7 dias.</div>')
        else:
            por_dia = {}
            for ev in eventos:
                por_dia.setdefault(ev.get("data") or "", []).append(ev)
            for dt_iso in sorted(por_dia.keys()):
                linhas = []
                for ev in por_dia[dt_iso]:
                    casa = _esc_html_ato(ev.get("casa") or "")
                    org_sig = _esc_html_ato(ev.get("orgao_sigla") or "")
                    hora = _esc_html_ato(ev.get("hora") or "")
                    tipo = _esc_html_ato(ev.get("tipo") or "")
                    assunto = _esc_html_ato(_truncar_ementa_congresso(ev.get("assunto") or "", 180))
                    lk = _esc_html_ato(ev.get("link") or "#")
                    selo_novo = ' <span style="color:#D2694A;font-weight:bold;">[NOVO]</span>' if ev.get("novo") else ""
                    meta_str = " · ".join(p for p in (hora, org_sig, tipo) if p)
                    detalhe_div = ""
                    if incluir_detalhes:
                        procs = ev.get("processos") or []
                        if procs:
                            p_txt = "; ".join(_esc_html_ato(p.get("identificacao") or "") for p in procs[:4])
                            total_pauta = int(ev.get("total_itens_pauta") or 0)
                            n_extra_match = max(0, len(procs) - 4)
                            n_outros = max(0, total_pauta - len(procs)) if total_pauta > len(procs) else 0
                            n_rest = n_extra_match + n_outros
                            suf_p = f" (+{n_rest} na pauta)" if n_rest > 0 else ""
                            detalhe_div = f'<div class="ae">Pauta: {p_txt}{suf_p}</div>'
                        elif ev.get("convidados"):
                            c_txt = _esc_html_ato("; ".join(ev["convidados"][:2]))
                            detalhe_div = f'<div class="ae">Convidados: {c_txt}</div>'
                    linhas.append(
                        f'<div class="ato" style="border-left-color:#2F8291;">'
                        f'<a href="{lk}" class="al">[{casa}] {assunto}</a>{selo_novo} '
                        f'<span class="am">{meta_str}</span>{detalhe_div}</div>'
                    )
                partes.append(f'<div class="ao">{_esc_html_ato(_formatar_dia_agenda(dt_iso))} ({len(por_dia[dt_iso])})</div>' + "".join(linhas))

    titulo_data = f" ({janela_br})" if janela_br else ""
    return (
        '<div class="card" style="border-top:4px solid #2F8291;">'
        f'<h3 class="vh" style="color:#2F8291;">🗓️ Agenda Institucional e Regulatória{titulo_data}</h3>'
        f'{"".join(partes)}</div>'
    )


def _montar_html_email_compacto(
    dados_curados,
    data_formatada,
    processos_recentes=None,
    atos_do_dia=None,
    congresso=None,
    agenda=None,
    incluir_ementa_atos=True,
    limites_demais=None,
    aviso_participativo=None,
):
    """Monta o HTML enxuto do e-mail com estilos no <head> e sem indentação extra."""
    configs = [
        ("infra", "⚓ Transportes, Logística & Outorgas", "#1F3A5F"),
        ("estatais", "🏢 Estatais & Autoridades Portuárias", "#7A5230"),
        ("internacional", "🌐 Infraestrutura Internacional", "#1E5C78"),
        ("energia", "⚡ Energia", "#5B4B8A"),
        ("seguros", "🛡️ Seguros de Grandes Riscos", "#D2694A"),
        ("carbono", "🍃 Mercado de Carbono & Transição Climática", "#2F8291"),
        ("divida", "📈 Instrumentos de Dívida & Mercado de Capitais", "#C18C24"),
        ("politica", "🏛️ Política & Articulação Institucional", "#6B2D46"),
        ("economia", "💵 Economia & Política Fiscal/Tributária", "#2E6B4F"),
        ("tech", "🔍 Tecnologia, IA & Gestão Aplicada", "#3B4D6B"),
    ]
    url_painel = "https://mdagavea.github.io/inteligencia-regulatoria/clipping.html"

    blocos_email = []
    omitidas_por_vertical = {}
    for chave, titulo, cor in configs:
        itens = dados_curados.get(chave, [])
        if not itens:
            continue
        destaques = [it for it in itens if it.get("camada") == "destaque"]
        if not destaques:
            destaques = itens[:3]
        ids_dest = {id(it) for it in destaques}
        demais = [it for it in itens if id(it) not in ids_dest]

        n_tot = len(itens)
        n_dest = len(destaques)
        nota_qtd = f' <span class="vq">({n_tot} matéria{"s" if n_tot != 1 else ""}, {n_dest} destaque{"s" if n_dest != 1 else ""})</span>'

        linhas_it = []
        for it in destaques:
            et_em = _render_etiqueta_empresa_email(it)
            linhas_it.append(
                f'<div class="it" style="border-left:3px solid {cor};">'
                f'<div class="mt">★ [{it.get("fonte", "Fonte")}] • {it.get("subsecao", "")}{et_em}</div>'
                f'<a href="{it.get("link", "#")}" class="tl">{it.get("titulo", "")}</a>'
                f'<div class="rs">{it.get("resumo", "")}</div></div>'
            )

        bloco_demais = ""
        if demais:
            lim = len(demais) if (limites_demais is None or chave not in limites_demais) else max(0, int(limites_demais[chave]))
            exibidos = demais[:lim]
            n_omit = len(demais) - len(exibidos)
            if n_omit > 0:
                omitidas_por_vertical[chave] = n_omit

            partes_dm = []
            if exibidos:
                itens_compactos = [
                    f'<li><span class="src">[{it.get("fonte", "Fonte")}]</span>{_render_etiqueta_empresa_email(it)} '
                    f'<a href="{it.get("link", "#")}" class="cl">{it.get("titulo", "")}</a></li>'
                    for it in exibidos
                ]
                partes_dm.append(f'<ul class="dml">{"".join(itens_compactos)}</ul>')
            if n_omit > 0:
                partes_dm.append(
                    f'<div class="dm-more"><a href="{url_painel}#vertical-{chave}" class="dm-link">'
                    f'+{n_omit} matéria{"s" if n_omit != 1 else ""} desta vertical no painel completo ↗</a></div>'
                )
            bloco_demais = (
                '<div class="dm"><div class="dmt">Demais matérias</div>'
                f'{"".join(partes_dm)}</div>'
            )

        blocos_email.append(
            f'<div class="card" style="border-top:4px solid {cor};">'
            f'<h3 class="vh" style="color:{cor};">{titulo}{nota_qtd}</h3>'
            f'{"".join(linhas_it)}{bloco_demais}</div>'
        )

    qtd_part = len(processos_recentes or [])
    bloco_part = ""
    if aviso_participativo:
        aviso_part_esc = _esc_html_ato(str(aviso_participativo))
        bloco_part = (
            '<div class="part" style="color:#8A5A12;border-left-color:#D2694A;background:#FFF4D6;">'
            f'⚠️ <strong>Radar Brasil Participativo:</strong> {aviso_part_esc} '
            '<a href="https://mdagavea.github.io/inteligencia-regulatoria/radar.html" class="part-a">Abrir Painel do Radar ↗</a></div>'
        )
    elif qtd_part > 0:
        bloco_part = (
            '<div class="part">🏛️ <strong>Radar Brasil Participativo (Últimas 48h):</strong> '
            f'{qtd_part} novo(s) processo(s) detectado(s). '
            '<a href="https://mdagavea.github.io/inteligencia-regulatoria/radar.html" class="part-a">Abrir Painel do Radar ↗</a></div>'
        )

    bloco_atos_email = render_secao_atos_do_dia_email(atos_do_dia, incluir_ementa=incluir_ementa_atos)
    bloco_congresso_email = render_secao_congresso_email(congresso, incluir_ementa=incluir_ementa_atos)
    bloco_agenda_email = render_secao_agenda_email(agenda, incluir_detalhes=incluir_ementa_atos)

    css = (
        "body{margin:0;padding:16px;background:#F4EFE6;font-family:'Segoe UI',Arial,sans-serif;color:#2C2B28}"
        ".av{max-width:740px;margin:0 auto 10px;background:#FFF4D6;border:1px solid #E6D3A0;border-radius:6px;padding:4px 10px;text-align:center;font-size:11px;color:#6B5314}"
        ".wr{max-width:740px;margin:0 auto;background:#F4EFE6}"
        ".hd{background:#FFFCF6;border:1px solid #CDB892;border-bottom:3px solid #1F3A5F;border-radius:10px;padding:18px 22px;margin-bottom:16px}"
        ".hk{font-size:11px;font-weight:bold;letter-spacing:1.5px;color:#8A7350;text-transform:uppercase}"
        ".ht{margin:4px 0 8px;font-size:21px;color:#1F3A5F}"
        ".hb{margin-top:12px}"
        ".bp{display:inline-block;background:#1F3A5F;color:#FFF8EC;text-decoration:none;font-size:13px;font-weight:bold;padding:9px 18px;border-radius:20px;margin:0 8px 6px 0}"
        ".bs{display:inline-block;background:#F4EFE6;color:#1F3A5F;border:1px solid #CDB892;text-decoration:none;font-size:12px;font-weight:bold;padding:8px 14px;border-radius:20px}"
        ".card{background:#FFFCF6;border:1px solid #E2D5BE;border-radius:8px;padding:14px 18px;margin-bottom:14px}"
        ".vh{margin:0 0 12px;font-size:15px}"
        ".vq{font-size:11px;color:#6B6457;font-weight:normal}"
        ".it{margin-bottom:12px;padding-left:10px}"
        ".mt{font-size:11px;font-weight:bold;color:#6B6457;margin-bottom:2px}"
        ".tl{font-size:14px;font-weight:bold;color:#1F3A5F;text-decoration:none}"
        ".rs{font-size:13px;color:#3B3A36;margin-top:3px;line-height:1.4}"
        ".dm{margin-top:10px;padding-top:8px;border-top:1px dotted #CDB892}"
        ".dmt{font-size:11px;font-weight:bold;color:#8A7350;text-transform:uppercase;margin-bottom:6px}"
        ".dml{margin:0;padding-left:18px}"
        ".dml li{margin-bottom:5px;line-height:1.35}"
        ".src{font-size:11px;font-weight:bold;color:#6B6457}"
        ".et{display:inline-block;background:#E8EEF5;border:1px solid #C6D3E3;color:#1F3A5F;font-size:10px;font-weight:bold;padding:1px 5px;border-radius:8px;margin-left:4px}"
        ".cl{font-size:13px;color:#1F3A5F;text-decoration:none}"
        ".dm-more{margin-top:7px;font-size:12px;font-weight:bold}"
        ".dm-link{color:#D2694A;text-decoration:none}"
        ".ao{font-size:12px;font-weight:bold;color:#8A7350;text-transform:uppercase;margin:10px 0 6px}"
        ".ato{margin-bottom:8px;padding-left:10px;border-left:3px solid #1F3A5F}"
        ".al{font-size:13.5px;font-weight:bold;color:#1F3A5F;text-decoration:none}"
        ".am{font-size:12px;color:#8A5A12;font-weight:normal}"
        ".ae{font-size:12.5px;color:#3B3A36;margin-top:2px;line-height:1.4}"
        ".ai{margin-top:10px;padding:8px 10px;background:#FAF6ED;border:1px solid #E2D5BE;border-left:3px solid #8A7350;border-radius:6px;font-size:12px;line-height:1.45}"
        ".ait{font-size:11px;font-weight:bold;color:#6B5314;text-transform:uppercase;margin-bottom:4px}"
        ".ail{margin:2px 0}"
        ".ai a{color:#1F3A5F;text-decoration:underline}"
        ".part{background:#FAF6ED;border:1px solid #CDB892;border-left:4px solid #1F3A5F;border-radius:8px;padding:12px 16px;margin-top:16px;font-size:13px;color:#1F3A5F}"
        ".part-a{color:#D2694A;font-weight:bold;margin-left:8px;text-decoration:none}"
        ".ft{text-align:center;font-size:11px;color:#6B6457;margin-top:18px;padding-top:10px;border-top:1px dotted #CDB892}"
        ".ap{font-size:10.5px;line-height:1.45;color:#6B6457;margin-top:10px;text-align:left}"
        "@media(max-width:600px){body{padding:8px}.hd,.card{padding:12px 14px}.ht{font-size:18px}}"
    )

    html = (
        f'<!DOCTYPE html><html lang="pt-BR"><head><meta charset="UTF-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1.0">'
        f'<style>{css}</style></head><body>'
        f'<div class="av">{AVISO_PILOTO_FRASE}</div>'
        f'<div class="wr"><div class="hd">'
        '<div class="hk">DECON · Diretoria de Assuntos Econômicos · MPOR</div>'
        f'<h1 class="ht">Clipping Diário Executivo — {data_formatada}</h1>'
        f'<div class="hb"><a href="{url_painel}" class="bp">👉 Abrir Painel Completo ↗</a>'
        '<a href="https://mdagavea.github.io/inteligencia-regulatoria/historico/index.html" class="bs">📚 Acervo de Edições</a></div>'
        f'</div>{"".join(blocos_email)}{bloco_atos_email}{bloco_congresso_email}{bloco_agenda_email}{bloco_part}'
        '<div class="ft">DECON / MPOR • Curadoria Autônoma de Inteligência Regulatória, Financeira e Tecnológica</div>'
        f'<div class="ap">{AVISO_PILOTO_TEXTO}</div></div></body></html>'
    )
    return html, omitidas_por_vertical


def gerar_html_email_resumo(
    dados_curados,
    data_formatada,
    processos_recentes=None,
    atos_do_dia=None,
    congresso=None,
    agenda=None,
    registrar_diagnostico=True,
    aviso_participativo=None,
):
    """Gera o corpo HTML executivo enxuto (Gmail/Outlook) com trava de orçamento em LIMITE_EMAIL_BYTES (92 KB)."""
    global ULTIMO_ORCAMENTO_EMAIL

    # Degrau 0: e-mail integral
    html, omitidas = _montar_html_email_compacto(
        dados_curados, data_formatada, processos_recentes=processos_recentes,
        atos_do_dia=atos_do_dia, congresso=congresso, agenda=agenda, incluir_ementa_atos=True, limites_demais=None,
        aviso_participativo=aviso_participativo,
    )
    tam = len(html.encode("utf-8"))
    degrau = 0
    detalhe = "integral"

    # Degrau 1: se exceder LIMITE_EMAIL_BYTES, retira ementa longa dos Atos do dia, Congresso e Agenda (mantém título + link)
    tem_ementa_extra = bool(
        (atos_do_dia and atos_do_dia.get("atos"))
        or (congresso and (congresso.get("tramitacao") or congresso.get("novas") or congresso.get("requerimentos")))
        or (agenda and agenda.get("eventos"))
    )
    if tam > LIMITE_EMAIL_BYTES and tem_ementa_extra:
        html, omitidas = _montar_html_email_compacto(
            dados_curados, data_formatada, processos_recentes=processos_recentes,
            atos_do_dia=atos_do_dia, congresso=congresso, agenda=agenda, incluir_ementa_atos=False, limites_demais=None,
            aviso_participativo=aviso_participativo,
        )
        tam = len(html.encode("utf-8"))
        degrau = 1
        detalhe = "atos_sem_ementa"

    # Degrau 2: se ainda exceder LIMITE_EMAIL_BYTES, reduz complementares das verticais mais cheias com link à âncora
    if tam > LIMITE_EMAIL_BYTES:
        chaves_ordem = ("infra", "estatais", "internacional", "energia", "seguros", "carbono", "divida", "politica", "economia", "tech")
        limites_demais = {}
        for ch in chaves_ordem:
            itens = dados_curados.get(ch, [])
            if not itens:
                continue
            dest = [it for it in itens if it.get("camada") == "destaque"] or itens[:3]
            limites_demais[ch] = max(0, len(itens) - len(dest))

        incluir_em = (degrau == 0)
        degrau = 2
        detalhe = "atos_sem_ementa_e_complementares_limitadas" if not incluir_em else "complementares_limitadas"
        while tam > LIMITE_EMAIL_BYTES and any(v > 0 for v in limites_demais.values()):
            # Escolhe a vertical mais cheia; reduz em passo adaptativo para convergir rápido sem excesso
            ch_max = max(limites_demais, key=lambda k: limites_demais[k])
            excesso = tam - LIMITE_EMAIL_BYTES
            passo = max(1, min(limites_demais[ch_max], excesso // 900))
            limites_demais[ch_max] = max(0, limites_demais[ch_max] - passo)
            html, omitidas = _montar_html_email_compacto(
                dados_curados, data_formatada, processos_recentes=processos_recentes,
                atos_do_dia=atos_do_dia, congresso=congresso, agenda=agenda, incluir_ementa_atos=incluir_em, limites_demais=limites_demais,
                aviso_participativo=aviso_participativo,
            )
            tam = len(html.encode("utf-8"))

    ULTIMO_ORCAMENTO_EMAIL = {
        "bytes": tam,
        "kb": round(tam / 1024, 1),
        "limite_bytes": LIMITE_EMAIL_BYTES,
        "degrau": degrau,
        "detalhe": detalhe,
        "omitidas_por_vertical": omitidas,
    }
    if registrar_diagnostico:
        _registrar_orcamento_email_no_diagnostico(ULTIMO_ORCAMENTO_EMAIL)
    return html


def _estimar_altura_vertical(itens):
    """Estima altura relativa (px) de uma vertical no painel para equilibrar as duas colunas do meio."""
    subsecoes = {it.get("subsecao", "Geral") for it in itens}
    peso = 76.0 + len(subsecoes) * 42.0
    for it in itens:
        t_len = len(str(it.get("titulo") or ""))
        d_len = len(str(it.get("resumo") or ""))
        peso += 46.0 + 0.55 * t_len + 0.42 * d_len
    return peso


def gerar_html_dashboard(dados_curados, pasta_saida, processos_recentes=None, caminho_radar_html=None, atos_do_dia=None, congresso=None, agenda=None, aviso_participativo=None):
    """Gera o arquivo HTML com data de hoje, salva no repositório histórico e atualiza clipping_atual.html."""
    hoje = datetime.now()
    hoje_iso = hoje.strftime("%Y-%m-%d")
    data_formatada = hoje.strftime("%d de %B de %Y").replace(
        "January", "Janeiro").replace("February", "Fevereiro").replace("March", "Março").replace(
        "April", "Abril").replace("May", "Maio").replace("June", "Junho").replace(
        "July", "Julho").replace("August", "Agosto").replace("September", "Setembro").replace(
        "October", "Outubro").replace("November", "Novembro").replace("December", "Dezembro")

    pasta_historico = os.path.join(pasta_saida, "historico")
    os.makedirs(pasta_historico, exist_ok=True)

    # Descobre todas as datas salvas no repositório histórico (local e raiz do repo)
    datas_set = {hoje_iso}
    pastas_busca_hist = [pasta_historico]
    pasta_hist_raiz_repo = os.path.join(os.path.dirname(os.path.abspath(pasta_saida)), "historico")
    if os.path.isdir(pasta_hist_raiz_repo) and pasta_hist_raiz_repo not in pastas_busca_hist:
        pastas_busca_hist.append(pasta_hist_raiz_repo)

    for p_hist in pastas_busca_hist:
        if not os.path.isdir(p_hist):
            continue
        for nome_arq in os.listdir(p_hist):
            if nome_arq.startswith("clipping_") and nome_arq.endswith(".html"):
                dt_parte = nome_arq.replace("clipping_", "").replace(".html", "")
                if len(dt_parte) == 10:
                    datas_set.add(dt_parte)
    datas_ordenadas = sorted(datas_set, reverse=True)

    opcoes_select = ['<option value="">📚 Acervo de Edições (' + str(len(datas_ordenadas)) + ')</option>']
    opcoes_select.append('<option value="index.html">🗂️ Ver Catálogo Completo de Datas...</option>')
    for dt_iso in datas_ordenadas[:30]:
        dt_br = _formatar_data_iso_br(dt_iso)
        sufixo = " (Hoje)" if dt_iso == hoje_iso else ""
        opcoes_select.append(f'<option value="clipping_{dt_iso}.html">📄 Edição de {dt_br}{sufixo}</option>')

    seletor_historico_html = (
        '<select class="history-select" onchange="navegarHistorico(this.value); this.selectedIndex=0;" '
        'title="Consultar edições anteriores por data">'
        + "".join(opcoes_select)
        + "</select>"
    )

    # 1. Topo em largura inteira: Transportes, Logística & Outorgas (chave interna 'infra')
    blocos = []
    itens_infra = dados_curados.get("infra", [])
    if itens_infra:
        blocos.append(render_bloco("infra", "Transportes, Logística & Outorgas", itens_infra))

    # 2. Demais verticais (exceto tech) em 2 colunas empilhadas e equilibradas por altura estimada (partição ótima exata)
    configs_meio = [
        ("estatais", "Estatais & Autoridades Portuárias"),
        ("internacional", "Infraestrutura Internacional"),
        ("energia", "Energia"),
        ("seguros", "Seguros de Grandes Riscos"),
        ("carbono", "Mercado de Carbono & Transição Climática"),
        ("divida", "Instrumentos de Dívida & Mercado de Capitais"),
        ("politica", "Política & Articulação Institucional"),
        ("economia", "Economia & Política Fiscal/Tributária"),
    ]
    ativas_meio = []
    for chave, titulo in configs_meio:
        itens = dados_curados.get(chave, [])
        if not itens:
            continue
        ativas_meio.append((chave, render_bloco(chave, titulo, itens), _estimar_altura_vertical(itens)))

    col_esq, col_dir = [], []
    if ativas_meio:
        n_m = len(ativas_meio)
        melhor_mask = 1
        melhor_diff = float("inf")
        for mask in range(1 << n_m):
            if not (mask & 1):
                continue
            p_esq = sum(ativas_meio[i][2] for i in range(n_m) if (mask & (1 << i)))
            p_dir = sum(ativas_meio[i][2] for i in range(n_m) if not (mask & (1 << i)))
            diff = abs(p_esq - p_dir)
            if diff < melhor_diff:
                melhor_diff = diff
                melhor_mask = mask
        col_esq = [ativas_meio[i][1] for i in range(n_m) if (melhor_mask & (1 << i))]
        col_dir = [ativas_meio[i][1] for i in range(n_m) if not (melhor_mask & (1 << i))]

    if col_esq or col_dir:
        blocos.append(
            '<div class="masonry-two-cols">'
            f'<div class="masonry-col">{"".join(col_esq)}</div>'
            f'<div class="masonry-col">{"".join(col_dir)}</div>'
            '</div>'
        )

    # 3. Rodapé em largura inteira: Tecnologia, IA & Gestão Aplicada
    itens_tech = dados_curados.get("tech", [])
    if itens_tech:
        blocos.append(render_bloco("tech", "Tecnologia, IA & Gestão Aplicada", itens_tech))

    header_pill, faixa_html = render_faixa_participativo(
        processos_recentes or [],
        caminho_radar_html=caminho_radar_html,
        aviso_indisponivel=aviso_participativo,
    )
    secao_atos_html = render_secao_atos_do_dia(atos_do_dia)
    secao_congresso_html = render_secao_congresso(congresso)
    secao_agenda_html = render_secao_agenda(agenda)
    resumo_wpp = gerar_resumo_whatsapp(dados_curados, data_formatada, processos_recentes=processos_recentes)

    html_final = TEMPLATE_HTML.format(
        AVISO_PILOTO_FRASE=AVISO_PILOTO_FRASE,
        AVISO_PILOTO_TEXTO=AVISO_PILOTO_TEXTO,
        data_formatada=data_formatada,
        resumo_whatsapp_texto=resumo_wpp.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"),
        badge_participativo_header=header_pill,
        seletor_historico_html=seletor_historico_html,
        secao_atos_dia_html=secao_atos_html,
        secao_congresso_html=secao_congresso_html,
        secao_agenda_html=secao_agenda_html,
        faixa_participativo_html=faixa_html,
        blocos_html="\n".join(blocos),
    )

    nome_arquivo_data = f"clipping_{hoje_iso}.html"
    caminho_data_raiz = os.path.join(pasta_saida, nome_arquivo_data)
    caminho_data_hist = os.path.join(pasta_historico, nome_arquivo_data)
    caminho_atual = os.path.join(pasta_saida, "clipping_atual.html")

    with open(caminho_data_raiz, "w", encoding="utf-8") as f:
        f.write(html_final)

    with open(caminho_data_hist, "w", encoding="utf-8") as f:
        f.write(html_final)

    with open(caminho_atual, "w", encoding="utf-8") as f:
        f.write(html_final)

    gerar_catalogo_historico(pasta_historico, datas_ordenadas)

    return caminho_data_hist, caminho_atual
