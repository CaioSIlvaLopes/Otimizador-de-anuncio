# CONTEXTO_SISTEMA.md — Motor de Otimização de Anúncios (Watcher + Patch)

## 1. Visão Geral e Objetivo
Sistema self-hosted em **Python + Django + PostgreSQL + Celery/Redis** para enriquecer e diferenciar automaticamente anúncios de dropshipping nacional criados pela integração da **WeDrop** nos marketplaces (**Mercado Livre**, **Shopee** e **TikTok Shop**).

O sistema opera no padrão **Watcher + Patch**:
1. A WeDrop cria os anúncios normalmente nos marketplaces e gerencia SKU, preço, estoque e pedidos.
2. O nosso sistema detecta anúncios recém-criados via API dos marketplaces, salva um snapshot imutável do estado original e executa uma esteira de sub-agentes de IA (**Gemini 2.5 Flash** com Structured Outputs) + estúdio local de mídia.
3. Após revisão humana (ou auto-aprovação por nota de confiança na Fase 5), o sistema envia `PUT/PATCH` diretamente aos portais atualizando **exclusivamente campos de conteúdo**.

---

## 2. Regras Invioláveis de Negócio (WeDrop & Blindagem de Contas)
Qualquer agente ou desenvolvedor alterando este repositório DEVE obedecer rigorosamente às regras abaixo:

1. **Proteção ao Vínculo da WeDrop (Whitelist Estrita):**
   * O sistema **JAMAIS** pode enviar, alterar ou sobrescrever os campos: **SKU** (`seller_custom_field`, `seller_sku`), **preço** (`price`), **estoque** (`available_quantity`, `stock`) ou **estrutura de variações** (`variations`).
   * Todo método `patch_content()` deve filtrar o payload por uma *whitelist* explícita de campos permitidos (`title`, `description`, `attributes`, `pictures`, `video`).
2. **Trava Global de Somente Leitura:**
   * A variável de ambiente `MARKETPLACE_WRITE_ENABLED` deve iniciar como `False`. Enquanto estiver `False`, nenhuma requisição `POST/PUT/PATCH/DELETE` de edição de anúncio pode ser disparada contra APIs externas (apenas `GET` e refresh de token OAuth).
3. **Snapshot Imutável Obrigatório:**
   * Nenhum anúncio pode ser modificado sem que exista previamente um registro em `ListingSnapshot` contendo o JSON bruto original (base para Rollback em 1 clique).
4. **Pre-Flight Check antes de Publicar:**
   * Antes de qualquer `PATCH`, consultar o anúncio ao vivo. No Mercado Livre, se `sold_quantity > 0`, remover automaticamente o campo `title` do payload para evitar erro de API.
5. **Anti-Alucinação Técnica:**
   * O Agente Extrator só pode registrar especificações comprovadas no texto/fotos da fonte. Qualquer dado ausente (voltagem, medidas, compatibilidade, garantia) deve ser retornado como `null` — nunca inventado.
6. **Segurança Operacional (Circuit-Breaker, Cotas e Pacing):**
   * Tokens OAuth e chaves de API ficam criptografados em repouso via **Fernet** (`cryptography`).
   * 3 erros consecutivos na API de uma loja acionam `is_paused_by_circuit_breaker = True` na conta.
   * Envios em lote devem respeitar `max_daily_patches` e aplicar atraso aleatório (*jitter*) entre requisições.

---

## 3. Stack Tecnológica
* **Linguagem & Framework:** Python 3.11+ / Django 5.x
* **Banco de Dados:** PostgreSQL
* **Filas e Agendamento:** Celery + Redis (Worker + Celery Beat)
* **Validação e IA:** Pydantic v2 + Google GenAI SDK (`gemini-2.5-flash` com JSON Schema)
* **Estúdio de Mídia (Local / Open-Source):** `rembg`, `Pillow`, `Playwright` (HTML/CSS -> PNG), `FFmpeg`, TTS (`edge-tts`)
* **Infraestrutura Alvo:** Desenvolvimento em Windows; produção em VPS Ubuntu Linux (Nginx + Gunicorn + PM2)

---

## 4. Arquitetura Modular de Pastas
Todos os apps Django residem dentro do diretório `apps/` para manter separação rígida por domínio:

```text
catalog_engine/
├── CONTEXTO_SISTEMA.md
├── manage.py
├── requirements.txt
├── .env.example
├── .gitignore
├── core/                      # Configurações Django (settings, urls, wsgi, asgi, celery.py)
├── apps/
│   ├── accounts_vault/        # Cofre de credenciais OAuth/HMAC (Fernet), cotas e circuit-breaker
│   ├── marketplaces/          # Padrão Adapter: base.py, mercadolivre.py, shopee.py, tiktok.py
│   ├── catalog/               # Listing, ListingSnapshot, OptimizationProposal, Rollback
│   ├── agents/                # Sub-agentes (Extrator, Ficha Técnica, SEO/Copy, Auditor) + Pydantic
│   ├── media_studio/          # rembg, Pillow, Playwright cards e pipeline FFmpeg
│   └── governance/            # PromptConfig, blocklists, DailyQuotaLog e painel de revisão
├── templates/
│   ├── dashboard/             # Telas web (Revisão Antes vs Depois)
│   └── media_cards/           # Templates HTML/CSS para infográficos
└── static/
```

---

## 5. Estratégia de Filas Celery
O processamento é estritamente isolado em **duas filas** para que tarefas pesadas de mídia não bloqueiem o monitoramento nem derrubem a VPS:
* **`queue_fast`:** Watcher (Celery Beat), chamadas de API dos marketplaces, execução dos sub-agentes de texto e envio de patches.
* **`queue_media`:** Remoção de fundo (`rembg`), renderização de cards (`Playwright`) e geração de vídeos (`FFmpeg`). Deve rodar com concorrência reduzida (`--concurrency=1` ou `2`):
  * **Windows (Desenvolvimento):** `celery -A core worker -Q queue_media --concurrency=1 --pool=solo -l info`
  * **Linux VPS (Produção):** `celery -A core worker -Q queue_media --concurrency=1 -l info`

---

## 6. Modelos Principais (Mapa de Dados)
* **`accounts_vault.MarketplaceAccount`:** loja conectada, canal, tokens criptografados, expiração, `max_daily_patches`, `consecutive_errors`, `is_paused_by_circuit_breaker`, identidade visual (`brand_logo`, `card_palette`, `brand_tagline`) e janela segura (`publish_window_enabled`, `publish_window_start_hour`, `publish_window_end_hour`).
* **`catalog.Listing`:** vínculo com a conta, `external_id`, `sku_readonly`, `sold_quantity`, `status` (`DETECTED`, `PROCESSING`, `REVIEW`, `PUBLISHED`, `FAILED`), `confidence_score`.
* **`catalog.ListingSnapshot`:** `listing`, `raw_payload_json`, `captured_at` (imutável).
* **`catalog.OptimizationProposal`:** `listing`, `extracted_facts_json`, `proposed_title`, `proposed_description`, `proposed_attributes_json`, `media_assets_json`, `auditor_warnings`, `status`.
* **`catalog.WeDropIntegrityCheck`:** verificação pós-patch (`1H`, `24H`, `MANUAL`) da integridade de `SELLER_SKU`, `seller_custom_field`, `variations`, `price` e `available_quantity`.
* **`governance.PromptConfig`:** `agent_name`, `channel`, `system_prompt`, `forbidden_terms`, `version`, `is_active`.
* **`governance.DailyQuotaLog`:** `date`, `llm_tokens_used`, `media_jobs_run`, `patches_sent_by_account`.
* **`governance.AuditEvent`:** linha do tempo cronológica de auditoria por anúncio e proposta (`DETECTED`, `OPTIMIZED`, `EDITED`, `MEDIA_GENERATED`, `VIDEO_GENERATED`, `DRY_RUN`, `APPROVED`, `REJECTED`, `WINDOW_DEFERRED`, `PUBLISHED`, `ROLLBACK`, `WEDROP_CHECK_OK`, `WEDROP_CHECK_ALERT`).

---

## 7. Diretrizes de Interface (Painel Web — Tactile UI / Soft 3D & Paleta MP072)
* **Linguagem Visual:** Tactile UI / Soft 3D com 5 níveis de elevação (`.surface--level-1` a `.surface--level-5`), botões pílula com relevo e afundamento físico (`:active`), inputs afundados (`inset`), trilhos de abas segmentadas (`.tabs-pill`) e micro-grade técnica de fundo (`24px x 24px`).
* **Dual Theme (Paleta Oficial MP072 — Sem Verde ou Roxo):**
  * **Dark Mode Padrão (`[data-theme="dark"]` — Abyssal Tactile):** Fundo `#1B2632` (Abyssal Anchorfish Blue), superfícies `#233040` e `#2C3B4D` (Blue Fantastic), texto `#EEE9DF` (Palladian) e `#C9C1B1` (Oatmeal), ação primária/foco `#FFB162` (Burning Flame) e alertas críticos `#A35139` (Truffle Trouble).
  * **Light Mode (`[data-theme="light"]` — Palladian Clay/Porcelain):** Fundo `#EEE9DF` (Palladian), superfícies `#F7F4EE`, cavidades `#E3DDD1`/`#C9C1B1` (Oatmeal), texto `#1B2632` (Abyssal), ação primária `#2C3B4D` (Blue Fantastic) com acento `#FFB162` (Burning Flame) e alertas `#A35139` (Truffle Trouble).

---

## 8. Padrões de Desenvolvimento para Agentes (Antigravity)
1. Sempre ler este `CONTEXTO_SISTEMA.md` antes de planejar ou alterar código.
2. Trabalhar estritamente no escopo da tarefa atual — não antecipar fases futuras nem criar código morto.
3. Nunca hardcodar segredos, tokens ou chaves de API; usar `django-environ` ou `python-dotenv` via `.env`.
4. Todo código novo de regra crítica (whitelist, circuit-breaker, criptografia, validação Pydantic) deve incluir testes unitários básicos.
5. Manter docstrings e comentários curtos em português; nomes de arquivos, classes, variáveis e campos em inglês.

---

## 9. Status Atual de Execução (Sincronizado com `ROADMAP.md`)
* **Progresso:** **27 de 33 itens concluídos (~82%)** — Fases 0 (exceto Item 3 externo), 1, 2, 3 (exceto Item 14 que depende do Item 3), 4 completa (Itens 15 a 19) e 100% da seção de Melhorias & Usabilidade (Itens 24 a 33) concluídos.
* **Testes Automatizados:** **80 testes passando** (`python manage.py test`).
* **Trava Global:** `MARKETPLACE_WRITE_ENABLED=False` ativa por padrão.
* **Próxima Etapa:** Concluir OAuth2 do Mercado Livre (Item 3) e validar ponta a ponta em 3 a 5 anúncios reais monitorando o Guardião WeDrop por 24h (Item 14), ou avançar para a Fase 5 (Multicanal Shopee / TikTok Shop e Produção VPS — Itens 20 a 23).