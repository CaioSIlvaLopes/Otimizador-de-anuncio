# ROADMAP.md — Motor de Otimização de Anúncios (Watcher + Patch)

## Status Geral do Projeto
- **Progresso atual:** **27 de 33 itens concluídos (~82%)**
- **Suíte de testes atual:** **80 testes automatizados passando (`python manage.py test`)**
- **Trava de segurança ativa:** **`MARKETPLACE_WRITE_ENABLED=False`** (modo somente leitura até a validação da Fase 3 no Mercado Livre real)
- **Bloqueio externo em aberto:** **Item 3** (aguardando aprovação da OpenPlatform no Mercado Livre Developers para liberar OAuth2 na conta PJ e concluir o **Item 14**)

---

## Checklist Completo das 6 Fases

### Fase 0: Fundação e Contexto (2/3)
- [x] **1.** Criar repositório e escrever o `CONTEXTO_SISTEMA.md` (arquitetura modular, regras invioláveis da WeDrop e padrões de código)
- [x] **2.** Estruturar projeto Django + PostgreSQL + Celery/Redis (`queue_fast` e `queue_media`)
- [ ] **3.** Criar aplicativo no Mercado Livre Developers e concluir OAuth2 *(em espera: formulário enviado para a OpenPlatform)*

### Fase 1: Cofre OAuth e Watcher — Mercado Livre (4/4)
- [x] **4.** Implementar `apps.accounts_vault` com criptografia Fernet, refresh automático de tokens, teto diário de patches e circuit-breaker
- [x] **5.** Criar interface `MarketplaceAdapter` e `MercadoLivreAdapter` (somente leitura)
- [x] **6.** Modelar `Listing` e `ListingSnapshot` imutável em `apps.catalog` (protegido contra edição/exclusão)
- [x] **7.** Criar `WatcherService` e task no Celery Beat (a cada 10 min) + comando `run_watcher` e `CSRF_TRUSTED_ORIGINS`

### Fase 2: Sub-Agentes de IA e Governança (3/3)
- [x] **8.** Criar `apps.governance` (`PromptConfig` com fallback por canal, blocklist `forbidden_terms`, `DailyQuotaLog` atômico e `seed_default_prompts`)
- [x] **9.** Implementar schemas Pydantic v2 e os 4 sub-agentes com `google-genai` (`gemini-2.5-flash`, `api_version="v1beta"`): Extrator Multimodal → Atributos → SEO/Copy → Auditor (com trava determinística em Python)
- [x] **10.** Modelar `OptimizationProposal`, task `optimize_listing_task` na `queue_fast` e comandos `seed_mock_wedrop_listings` e `optimize_listing`

### Fase 3: Revisão Humana e Patch Seguro (3/4)
- [x] **11.** Construir painel web Dark Mode de revisão Antes vs Depois (`/dashboard/` e `/dashboard/proposals/<id>/`, BEM CSS, paleta `#0b0f19`/`#182030`/`#3b82f6`/`#f97316`)
- [x] **12.** Implementar `sanitize_patch_payload()` com whitelist estrita WeDrop, `patch_content()` real no `MercadoLivreAdapter`, Pre-Flight Check (`sold_quantity > 0` omite `title`) e simulação Dry-Run
- [x] **13.** Implementar Rollback em 1 clique para `ListingSnapshot` baseline e `publish_proposal_task` com jitter (`45s–150s`) e circuit-breaker
- [ ] **14.** Validar ponta a ponta em 3 a 5 anúncios reais no Mercado Livre e monitorar sincronização de estoque da WeDrop por 24h *(depende do Item 3)*

### Fase 4: Estúdio Local de Mídia (5/5)
- [x] **15.** Criar `apps.media_studio` (`MediaAsset`) roteado estritamente na fila `queue_media` e contabilização `DailyQuotaLog.record_media_job()`
- [x] **16.** Implementar capa fundo branco `#FFFFFF` 1200x1200 local com `rembg` (modelo leve `u2netp` em CPU) e `Pillow` + recorte transparente PNG
- [x] **17.** Criar templates HTML/CSS de cards informativos (`card_benefits.html` e `card_specs.html`) renderizados em 1200x1200 via `Playwright` Chromium headless + comando `generate_media` (com suporte a `--source-image` arquivo/pasta e `--use-sample-image`)
- [x] **18.** Construir pipeline de vídeo curto com `FFmpeg` (`imageio-ffmpeg`), TTS PT-BR (`edge-tts`) e legendas em 9:16 (ML Clips/TikTok, `1080x1920`) e 1:1 (Shopee, `1080x1080`)
- [x] **19.** Conectar upload de imagens (`upload_picture` + `media_plan`) no `MercadoLivreAdapter` e preview completo com player HTML5 `<video controls>` no painel

### Melhorias & Usabilidade — Antes da Produção (10/10)
- [x] **24.** Painel Operacional Zero-Terminal: login próprio Dark Mode (`/dashboard/login/`), sidebar responsiva global, tela de Catálogo & Laboratório de Produtos com upload de foto real (`/dashboard/catalog/` e `/dashboard/catalog/new/`), edição de `card_highlights`/`video_script` e disparo de IA/capa/cards/vídeos direto no navegador
- [x] **25.** Painel de Gestão Zero-Admin: telas dedicadas no `/dashboard/` para Contas & Conexões (OAuth, teto diário, circuit-breaker e Watcher manual), Prompts & Blocklist (versionamento e termos proibidos) e Cotas & Saúde do Sistema (histórico de tokens, patches e jobs de mídia sem abrir `/admin/`)
- [x] **26.** Evolução Visual da Capa e Cards (`rembg` + `Playwright`): testar modelos de recorte com bordas mais limpas, adicionar sombra suave de contato no produto, criar novos layouts de cards (embalagem/uso) e opção de tema claro/escuro por produto
- [x] **27.** Acabamento dos Vídeos (`FFmpeg` + `edge-tts`): efeito de zoom suave (Ken Burns), transições sem corte seco, legendas `.ass` estilizadas para mobile, controle de voz/velocidade do TTS e opção de trilha sonora de fundo em volume baixo
- [x] **28.** Calibragem dos Sub-Agentes de IA com produtos reais das lojas: refinar prompts (`v2`) para eliminar frases genéricas com "cara de IA", melhorar títulos SEO para busca real no Mercado Livre, aumentar precisão da ficha técnica, travas determinísticas anti-clichê/anti-alucinação e comparador de versões no painel
- [x] **29.** Redesign Tactile UI / Soft 3D com Paleta MP072 (Dual Theme Dark Abyssal `#1B2632`/`#2C3B4D` & Light Palladian `#EEE9DF`/`#C9C1B1`, acentos `#FFB162` e `#A35139`) em todo o painel `/dashboard/` com toggle salvo em `localStorage`
- [x] **30.** Valor Imediato: Exportar Kit Completo `.ZIP` em 1 clique (copy + capa + cards + vídeos), consulta ao Autosuggest público do Mercado Livre para SEO e Simulador de Vitrine Comprador (mobile/desktop)
- [x] **31.** Produtividade em Lote: ações em lote na Fila e Catálogo, importação em lote via CSV/pasta, Diff visual palavra por palavra e atalhos de teclado na revisão
- [x] **32.** Estúdio de Mídia v2: múltiplas fotos fonte por peça, Presets de Estúdio + Biblioteca de Trilhas BGM, 4º card de Compatibilidade/Tabela e identidade visual por loja (incluindo paleta MP072 nos cards)
- [x] **33.** Governança Pós-Patch: Timeline de auditoria completa na proposta, janela de horário segura para envio de patches e Guardião WeDrop (checagem automática 1h e 24h pós-patch)

### Fase 5: Multicanal e Produção (0/4)
- [ ] **20.** Cadastrar apps na Shopee Open Platform (v2) e TikTok Shop Seller API + suporte HMAC-SHA256 no `accounts_vault`
- [ ] **21.** Implementar `ShopeeAdapter` (com Media Space) e `TikTokAdapter` no padrão `MarketplaceAdapter`
- [ ] **22.** Configurar prompts específicos por canal e ligar auto-aprovação apenas para propostas com nota do Auditor >= 95 e zero alertas
- [ ] **23.** Subir em produção na VPS Ubuntu (Nginx, Gunicorn, Celery `queue_fast`/`queue_media`, Celery Beat, PM2, backup PostgreSQL e alertas)

---

## Decisões Técnicas Consolidadas & Comandos Úteis

### Decisões Técnicas Críticas Validadas
1. **Google GenAI SDK (`google-genai`):** Instanciação padronizada em `GeminiStructuredClient` com `http_options=types.HttpOptions(api_version="v1beta")`, `response_mime_type="application/json"` e `response_schema` Pydantic v2, vinculada ao orçamento diário `DailyQuotaLog`.
2. **Economia de RAM no `rembg` (`u2netp`):** O `rembg 2.0.88` usa por padrão `bria-rmbg-2.0` (`1.02 GB`, exigindo >800 MB por buffer de camada). O projeto fixa uma sessão explícita e em cache com `REMBG_MODEL_NAME="u2netp"` (`4.57 MB`) em `CPUExecutionProvider`, garantindo execução rápida sem estouro de memória tanto no Windows quanto na VPS Linux.
3. **Blindagem Estrita Anti-Quebra da WeDrop:** Dupla camada de proteção — os sub-agentes filtram `SELLER_SKU` e atributos `read_only`/`hidden` na entrada e na saída, e `sanitize_patch_payload()` lança `ForbiddenPayloadFieldError` caso `price`, `available_quantity`, `stock`, `variations`, `seller_custom_field` ou `seller_sku` apareçam no payload.
4. **Pre-Flight Check & Rollback Imutável:** `ListingSnapshot` bloqueia `save()` de atualização e `delete()` direto no model; antes de qualquer `patch_content()` ou rollback, `sold_quantity > 0` remove automaticamente o campo `title` do payload no Mercado Livre.
5. **Isolamento da `queue_media`:** Tarefas pesadas (`rembg`, `Playwright`, e futuramente `FFmpeg`) rodam exclusivamente na `queue_media` com concorrência reduzida (`--concurrency=1`).

### Principais Comandos de Gerenciamento (Windows PowerShell)
```powershell
# 1. Validar conexão somente leitura com conta real do Mercado Livre
.\venv\Scripts\python.exe manage.py test_ml_connection --account-id=1 --limit=5

# 2. Executar o Watcher manualmente de forma síncrona
.\venv\Scripts\python.exe manage.py run_watcher --account-id=1 --limit=5

# 3. Popular/atualizar os 4 prompts padrão (v1) ou promover para os prompts calibrados (v2)
.\venv\Scripts\python.exe manage.py seed_default_prompts
.\venv\Scripts\python.exe manage.py seed_default_prompts --upgrade-v2

# 4. Popular conta sandbox e 2 anúncios mockados no padrão WeDrop (idempotente)
.\venv\Scripts\python.exe manage.py seed_mock_wedrop_listings

# 5. Executar o pipeline dos 4 sub-agentes (Gemini 2.5 Flash) em um anúncio
.\venv\Scripts\python.exe manage.py optimize_listing --external-id=MLB9000000001

# 6. Gerar Capa Fundo Branco 1200x1200 + 3 Cards HTML/Playwright (com foto/pasta local ou sample)
.\venv\Scripts\python.exe manage.py generate_media --proposal-id=1 --source-image="C:\caminho\para\foto_ou_pasta"
.\venv\Scripts\python.exe manage.py generate_media --proposal-id=1 --use-sample-image

# 7. Gerar Vídeos MP4 9:16 (1080x1920) e 1:1 (1080x1080) com FFmpeg + TTS PT-BR
.\venv\Scripts\python.exe manage.py generate_media --proposal-id=1 --videos-only

# 8. Executar toda a suíte de testes automatizados (80 testes)
.\venv\Scripts\python.exe manage.py test
```
