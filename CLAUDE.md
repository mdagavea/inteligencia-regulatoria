# Guia de Arquitetura e Operação Multi-Agente (Claude, Copilot & Gemini)
## Projeto: Hub de Inteligência Regulatória & Financeira (`mdagavea/inteligencia-regulatoria`)

> **Repositório GitHub (Nuvem Oficial):** `https://github.com/mdagavea/inteligencia-regulatoria`  
> **GitHub Pages (Painéis Públicos):** `https://mdagavea.github.io/inteligencia-regulatoria/`  
> **Última Atualização Arquitetural:** 23/11/2026 (curadoria IA v3 ativa no Brasil Participativo do Radar com `GEMINI_API_KEY` em `radar_participativo/.env`, decisão 27 sobre pertinência climática e imparcialidade por órgão, chave de cache estável para publicados, `temperature=0.0` e reaproveitamento de avaliação anterior em falha da IA; mantidas trava de segurança editorial, isolamento do radar no clipping e regra "nenhum dado digitado à mão").

---

## 0. Registro obrigatório de mudanças (qualquer agente, desde 24/11/2026)

Antes de mudar código, termos, regras ou instruções, leia as últimas entradas de `_relatos_controle/DIARIO_DE_MUDANCAS.md` (arquivo local, fora do repositório público). Depois de cada mudança, acrescente uma entrada no fim desse diário, no formato que ele indica: o que mudou, por quê, quem decidiu, cópia de antes, teste e commit. Decisão do Marcos sobre regra de negócio (o que entra, critério, volume, fonte) é marcada "Decisão de Marcos" e vai depois ao Registro de Decisões. Isso vale para Gemini/Antigravity, Claude, Codex e Copilot, para que qualquer um retome o trabalho do outro. Se o arquivo não existir na sua máquina, avise o Marcos antes de mudar algo.

---

## 1. Visão Geral para Agentes de IA (Claude, GitHub Copilot e Gemini)

Este repositório unifica dois sistemas autônomos de inteligência executiva da **DECON / MPOR**:

1. **`clipping/` — Clipping Diário Regulatório, Financeiro & Tecnológico:**
   - Coleta notícias e newsletters nas 5 verticais (`infra`, `seguros`, `carbono`, `divida`, `tech`).
   - Faz curadoria com IA em `curador.py` usando `gemini-2.5-flash`. A chave `GEMINI_API_KEY` foi **reativada por decisão do Marcos em 05/11/2026** (a rodada sem IA trouxe matérias descontextualizadas; o custo é baixo e a decisão está tomada).
   - **Status da chave Gemini por ambiente:**
     - **GitHub Actions (Nuvem):** ATIVA via secret `secrets.GEMINI_API_KEY`.
     - **Clipping Local (`clipping/.env`):** ATIVA.
   - **Resiliência e Fallback:** Se a API Gemini falhar ou ficar sem cota, o fallback determinístico (`curar_noticias_contingencia_sem_ia`) entra automaticamente em ação sem interromper a publicação nem o envio do e-mail.
   - Gera o painel executivo (`clipping.html` e `historico/clipping_AAAA-MM-DD.html`) e dispara o boletim por e-mail via SMTP Gmail.
   - **Documentação detalhada:** leia [`clipping/MEMORIA_PROJETO.md`](clipping/MEMORIA_PROJETO.md).

2. **`radar_participativo/` — Radar DECON/MPOR (Participação Social, Estruturação/EVTEAs & Leilões):**
   - Monitora processos no Brasil Participativo, contratações de estudos/EVTEAs (Infra S.A., BNDES, DNIT, PNCP) e carteira de leilões (ANTAQ, ANAC, ANTT, B3).
   - **Status da chave Gemini no Radar:** desde 23/11/2026, `GEMINI_API_KEY` configurada em `radar_participativo/.env`; a curadoria por IA do Brasil Participativo (`curador_participativo.py`, critério v3, decisão 27) está ativa. Se a IA falhar, reaproveita a última avaliação do processo; sem avaliação anterior, exibe o processo com aviso.
   - **Execução e Agendamento:** O Radar é gerado e publicado pelo pipeline local completo (`radar_participativo/gerar_radar.py --no-browser`), configurado no Agendador de Tarefas do Windows (`RadarInteligenciaRegulatoria`) de **segunda a sexta-feira às 08:00 BRT** (com `StartWhenAvailable` para recuperar caso a máquina esteja desligada).
   - O workflow diário de clipping da nuvem **não toca nem publica `radar.html`**, evitando esvaziamento acidental das abas.
   - **Documentação detalhada e backlog de evolução:** leia [`radar_participativo/MEMORIA_PROJETO.md`](radar_participativo/MEMORIA_PROJETO.md), [`radar_participativo/2026-10-28_Ajustes_Aba_Estruturacao_para_Gemini.md`](radar_participativo/2026-10-28_Ajustes_Aba_Estruturacao_para_Gemini.md) e [`radar_participativo/2026-10-29_Passagem_Aba_SFN_e_Agencias_para_Gemini.md`](radar_participativo/2026-10-29_Passagem_Aba_SFN_e_Agencias_para_Gemini.md).

---

## 2. Como Funciona a Execução Diária na Nuvem (GitHub Actions)

* **Workflow Principal:** [`.github/workflows/clipping_diario_nuvem.yml`](.github/workflows/clipping_diario_nuvem.yml)
* **Agendamento e Gatilho Efetivo:** O gatilho efetivo é o **despertador das 08:10 BRT** (`clipping/executar_automatico.bat` / Apps Script, A-063), que aciona o workflow após o Radar local (08:00), o Valor (08:00) e o DOU no INLABS; o `cron` do GitHub Actions (08:10, 09:03 e 10:18 BRT, seg–sex, dentro da faixa 08:00–12:00 BRT desde 15/12/2026, decisão 99; antes 06:30) atua como salvaguarda.
* **Secrets configurados no GitHub (`Settings -> Secrets and variables -> Actions`):**
  - `GEMINI_API_KEY`: Reativada em 05/11/2026 para a curadoria diária do clipping.
  - `GMAIL_USER`: Conta Gmail para leitura Atom de newsletters e envio SMTP.
  - `GMAIL_APP_PASSWORD`: Senha de aplicativo do Gmail.
  - `EMAIL_DESTINATARIOS`: Lista de destinatários separada por vírgula.
  - `EMAIL_TESTE`: Destinatário exclusivo para execuções de teste (endereço guardado no secret EMAIL_TESTE, não publicado).
* **Execução manual (`workflow_dispatch`):**
  - `forcar_reexecucao`: Permite regenerar e reenviar mesmo que a edição do dia já exista.
  - `modo_teste`: Booleano (`true`/`false`). Quando `true`, o envio é direcionado exclusivamente para o secret `EMAIL_TESTE`.
* **Privacidade e Repositório Público:**
  - Nenhum e-mail de destinatário aparece no console ou logs públicos. O envio no log relata apenas a quantidade (`"E-mail enviado com sucesso na nuvem para X destinatário(s)."`).
  - `email_dispatch.json` fica fora do repositório (não comitado).
* **Fontes do clipping:** o boletim de assinante da Agência iNFRA **não é fonte** (conteúdo pago). O site aberto (`agenciainfra.com/blog`, RSS) continua como fonte.
* **Aviso de projeto piloto:** `AVISO_PILOTO_FRASE` (topo) e `AVISO_PILOTO_TEXTO` (rodapé) mantidos em todas as páginas e no e-mail.
* **Trava Anti-Duplicidade (`check_hoje`):** Encerra sem gastar tokens se a edição do dia já tiver sido enviada e `forcar_reexecucao` não for `true`.
* **Dono de cada arquivo de estado (A-083, 10/12/2026):**

| Arquivo de estado | Dono único (quem grava/publica) | Demais consumidores |
|---|---|---|
| `radar_participativo/historico_processos.json` | Radar no PC (`gerar_radar.py`, via `push` protegido após `radar.html`) | Clipping na nuvem só lê (não comita no repositório) |
| `clipping.html` e `historico/*` | Clipping na nuvem (`clipping_diario_nuvem.yml`) | PC só recebe via `pull` |
| `clipping/dados_legislativo/monitor_legislativo.json` | Clipping na nuvem (`clipping_diario_nuvem.yml`) | PC só recebe via `pull` (nunca grava fora da nuvem; Decisão 73) |
| `radar.html` e `index.html` | Radar no PC (`publicador_web.py`) | Clipping na nuvem não altera |
| `clipping/log_descartados_filtro.txt` e `radar_participativo/log_descartados_filtro.txt` | Locais (PC) | Fora da sincronização (`ARQUIVOS_SINCRONIZADOS`) |

---

## 3. Regras Inegociáveis do Projeto (Respeito Obrigatório por Qualquer Agente)

Sempre que o usuário solicitar manutenção ou evolução (seja pelo **Claude**, **GitHub Copilot** ou **Gemini**):

1. **Nenhum dado digitado à mão (saída bruta antes de qualquer card):**
   - É estritamente proibido inserir informações de contratos, editais, datas, links ou valores de forma manual ou por inferência subjetiva.
   - Todo card deve obrigatoriamente derivar de saída bruta e verificada de coletores oficiais (APIs públicas, PDFs originais, DOU, GraphQL, PNCP, BNDES, TCU Plenário).
   - Se for criar ou alterar cards, exiba a saída bruta da fonte antes da inclusão.

2. **Correções valem na origem (código que gera a página), nunca só no HTML gerado:**
   - Qualquer ajuste em dados, textos, selos, termos proibidos ou formatações deve ser implementado no código Python que renderiza a página (coletores, renderizadores e curadores), nunca apenas no arquivo `.html` gerado, para evitar que novas execuções revertam o que foi corrigido.

3. **Trava de Segurança Editorial e Sanidade Pré-Publicação:**
   - Implementada em [`radar_participativo/validador_publicacao.py`](radar_participativo/validador_publicacao.py).
   - **Radar (decisão nº 23, 17/11/2026):** bloqueia só e-mail `@mpor.gov.br`, `"em execução"` nos selos de situação (`deadline-pill` e `data-fim-br`) e falha de sanidade (Aba Estruturação com 0 cards ou queda de mais de 50% em qualquer aba). O nome do Ministério (`MPor`, por extenso), `decon` e `segurabilidade` são liberados: o aviso de projeto piloto cobre a não representação oficial e o conteúdo é público. `núcleo` e rótulos de prioridade interna (`MPOR_FOCO`, "foco MPor") só geram aviso no log. Número de processo SEI **não** é varrido no radar (todo processo participativo tem número público). Órgão proponente do próprio Ministério aparece por extenso ("Ministério de Portos e Aeroportos / DGH"). Bloqueio da trava: `gerar_radar.py` sai com código diferente de 0 e grava `ULTIMO_BLOQUEIO_RADAR.txt`.
   - **Clipping:** Marca oficial DECON/MPOR mantida por decisão editorial. A trava reprova estritamente vazamento de dados que nunca podem ir a público: endereço institucional `@mpor.gov.br`. **CNPJ e número de processo são públicos e não são restrição, no radar nem no clipping (decisão de Marcos, 29/12/2026); não reintroduzir.**

4. **Selo de Situação em Contratações (Aba Estruturação):**
   - Usar sempre "Contrato assinado em [data]". Nunca rotular como "Em Execução" sem fonte de vigência expressa.

5. **TCU com Colegiado Plenário:**
   - Nenhum acórdão do TCU pode ser incluído sem conferência pela API oficial do TCU, filtrando COLEGIADO "Plenário".

6. **Proibido alucinar URLs:**
   - No Clipping, os links vêm exclusivamente de `_vincular_links_originais` por ID numérico; no Radar, apenas links oficiais governamentais verificados.

7. **Tom 100% Factual:**
   - Proibido opinião, juízo de valor, "ótica DECON" ou recomendações prescritivas ("deve contemplar", "recomenda-se").

8. **Privacidade Absoluta, Sanitização de Links e Bloqueio de E-mails (09/11/2026):**
   - É estritamente proibido expor ou publicar endereços de e-mail (pessoais ou institucionais) em qualquer arquivo, documentação, commit, log ou página HTML pública.
   - Em `clipping/coletor.py`, o parâmetro `account_id` dos links retornados pelo feed Atom do Gmail é sanitizado via regex (`re.sub(r"account_id=[^&]*&", "", ...)`). Essa remoção **nunca deve ser revertida nem o parâmetro account_id reintroduzido nos links**.
   - O arquivo `RULES.md` foi removido do repositório público e excluído da lista de sincronização (`sincronizar_nuvem.py`); **não o recoloque**.

9. **Sincronizar antes e depois de editar:**
   ```powershell
   python3.12 $HOME\testes-gemini\sincronizar_nuvem.py pull
   # ... após editar:
   python3.12 $HOME\testes-gemini\sincronizar_nuvem.py push "Descricao da alteracao"
   ```


9. **Dados pessoais:** nenhum endereço de e-mail, nome de usuário ou caminho local pode ser publicado no repositório. O link do Gmail é limpo do parâmetro `account_id` no `coletor.py` (commit 7782877). **Não reverter.**
