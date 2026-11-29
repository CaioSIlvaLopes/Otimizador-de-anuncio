"""Pipeline sequencial dos 4 sub-agentes de IA com travas determinísticas WeDrop, Anti-Alucinação e Anti-Clichê."""
import json
import re
from typing import Any

from apps.catalog.models import (
    Listing,
    ListingSnapshot,
    ListingStatus,
    OptimizationProposal,
    ProposalStatus,
)
from apps.governance.defaults import DEFAULT_FORBIDDEN_TERMS, DEFAULT_PROMPTS
from apps.governance.models import (
    AgentNameChoices,
    AuditEventTypeChoices,
    AuditSeverityChoices,
    PromptChannelChoices,
    PromptConfig,
)
from apps.governance.services.audit import record_audit_event
from apps.marketplaces.autosuggest import extract_seed_query, fetch_ml_autosuggest

from .client import GeminiStructuredClient, download_listing_images
from .schemas import (
    AttributesOutput,
    AuditorOutput,
    ExtractedFacts,
    SeoCopyOutput,
)

# IDs de atributos estritamente bloqueados para proteger o vínculo WeDrop
PROTECTED_ATTRIBUTE_IDS: set[str] = {
    "SELLER_SKU",
    "SKU",
    "SELLER_CUSTOM_FIELD",
}

ML_MAX_TITLE_LENGTH = 60
ML_MIN_RECOMMENDED_TITLE_LENGTH = 30
ML_IDEAL_MIN_TITLE_LENGTH = 45
CARD_HIGHLIGHT_MAX_CHARS = 55

AUDITOR_PENALTY_MAX_SCORE = 60
AI_CLICHE_MAX_SCORE = 85

# Expressões genéricas com "cara de IA" proibidas na copy profissional (Item 28)
AI_CLICHE_PATTERNS: list[str] = [
    "cansado de",
    "descubra o poder",
    "eleve sua rotina",
    "transforme seu dia",
    "revolucione",
    "apresentamos o",
    "o melhor do mercado",
    "perfeito para você",
    "perfeito para voce",
]

_VOLTAGE_CLAIM_RE = re.compile(r"\b(110\s?v|127\s?v|220\s?v|bivolt)\b", re.IGNORECASE)
_POWER_CLAIM_RE = re.compile(r"\b(\d+)\s?(?:w|watts?)\b", re.IGNORECASE)
_WARRANTY_CLAIM_RE = re.compile(r"\b(garantia\s+de\s+(\d+))\b", re.IGNORECASE)


def detect_ai_cliches(
    text: str,
    patterns: list[str] | None = None,
) -> list[str]:
    """Retorna a lista de clichês genéricos de IA encontrados no texto (case-insensitive)."""
    if not text:
        return []
    text_lower = text.lower()
    active_patterns = patterns if patterns is not None else AI_CLICHE_PATTERNS
    found: list[str] = []
    seen: set[str] = set()
    for pattern in active_patterns:
        clean_pat = str(pattern or "").strip()
        if not clean_pat:
            continue
        key = clean_pat.lower()
        if key in text_lower and key not in seen:
            seen.add(key)
            found.append(clean_pat)
    return found


def build_consolidated_source_text(
    extracted_facts: ExtractedFacts | dict[str, Any] | None = None,
    raw_item_json: dict[str, Any] | None = None,
    raw_description_json: dict[str, Any] | None = None,
) -> str:
    """
    Consolida o texto comprovado da fonte (ExtractedFacts sem missing_critical_info + snapshot bruto).
    """
    parts: list[str] = []

    if isinstance(extracted_facts, ExtractedFacts):
        facts_dict = extracted_facts.model_dump()
    elif isinstance(extracted_facts, dict):
        facts_dict = dict(extracted_facts)
    else:
        facts_dict = {}

    if facts_dict:
        # Remove missing_critical_info e _ml_autosuggest_terms para não validar alucinações
        facts_dict.pop("missing_critical_info", None)
        facts_dict.pop("_ml_autosuggest_terms", None)
        parts.append(json.dumps(facts_dict, ensure_ascii=False))

    if isinstance(raw_item_json, dict) and raw_item_json:
        parts.append(json.dumps(raw_item_json, ensure_ascii=False))

    if isinstance(raw_description_json, dict) and raw_description_json:
        parts.append(json.dumps(raw_description_json, ensure_ascii=False))

    return "\n".join(parts)


def detect_unverified_technical_claims(
    proposed_text: str,
    extracted_facts: ExtractedFacts | dict[str, Any] | None = None,
    raw_item_json: dict[str, Any] | None = None,
    raw_description_json: dict[str, Any] | None = None,
) -> list[str]:
    """
    Identifica afirmações técnicas críticas (voltagem, potência em W e garantia explícita)
    presentes no texto proposto que não existem em ExtractedFacts nem no anúncio fonte.
    """
    if not proposed_text:
        return []

    source_lower = build_consolidated_source_text(
        extracted_facts=extracted_facts,
        raw_item_json=raw_item_json,
        raw_description_json=raw_description_json,
    ).lower()

    unverified: list[str] = []
    seen_keys: set[str] = set()

    # 1. Voltagem (110V, 127V, 220V, Bivolt)
    for match in _VOLTAGE_CLAIM_RE.finditer(proposed_text):
        raw_token = match.group(1).strip()
        norm_token = re.sub(r"\s+", "", raw_token).lower()
        if norm_token in seen_keys:
            continue

        if norm_token == "bivolt":
            is_verified = bool(re.search(r"\bbivolt\b", source_lower))
        else:
            digits = re.sub(r"\D+", "", norm_token)
            is_verified = bool(
                digits and re.search(rf"\b{re.escape(digits)}\s?v(?:olts?)?\b", source_lower)
            )

        if not is_verified:
            seen_keys.add(norm_token)
            unverified.append(raw_token)

    # 2. Potência elétrica (\b\d+\s?W\b ou Watts)
    for match in _POWER_CLAIM_RE.finditer(proposed_text):
        full_power = match.group(0).strip()
        watts_num = match.group(1).strip()
        norm_key = f"{watts_num}w"
        if norm_key in seen_keys:
            continue

        is_verified = bool(
            re.search(rf"\b{re.escape(watts_num)}\s?(?:w|watts?)\b", source_lower)
        )
        if not is_verified:
            seen_keys.add(norm_key)
            unverified.append(full_power)

    # 3. Garantia explícita (garantia de \d+)
    for match in _WARRANTY_CLAIM_RE.finditer(proposed_text):
        full_warranty = match.group(1).strip()
        warranty_num = match.group(2).strip()
        norm_key = f"garantia_{warranty_num}"
        if norm_key in seen_keys:
            continue

        is_verified = bool(
            re.search(rf"\bgarantia\s+de\s+{re.escape(warranty_num)}\b", source_lower)
            or re.search(
                rf"\b{re.escape(warranty_num)}\s*(?:meses|mês|mes|anos?|dias?)\s+de\s+garantia\b",
                source_lower,
            )
        )
        if not is_verified:
            seen_keys.add(norm_key)
            unverified.append(full_warranty)

    return unverified


def _is_mostly_uppercase(text: str, threshold: float = 0.70) -> bool:
    """Retorna True se mais de threshold (70%) dos caracteres alfabéticos estiverem em MAIÚSCULAS."""
    alpha_chars = [c for c in (text or "") if c.isalpha()]
    if len(alpha_chars) < 6:
        return False
    upper_count = sum(1 for c in alpha_chars if c.isupper())
    return (upper_count / float(len(alpha_chars))) > threshold


def evaluate_proposal_seo_metrics(
    proposal: OptimizationProposal,
    baseline_snapshot: ListingSnapshot | None = None,
) -> dict[str, Any]:
    """
    Calcula o resumo determinístico do Checklist SEO & Qualidade para exibição na revisão da proposta.
    """
    title = (proposal.proposed_title or "").strip()
    description = (proposal.proposed_description or "").strip()
    title_len = len(title)
    title_is_all_caps = _is_mostly_uppercase(title)
    title_is_ideal = (
        ML_IDEAL_MIN_TITLE_LENGTH <= title_len <= ML_MAX_TITLE_LENGTH
        and not title_is_all_caps
    )
    title_is_valid = (
        ML_MIN_RECOMMENDED_TITLE_LENGTH <= title_len <= ML_MAX_TITLE_LENGTH
        and not title_is_all_caps
    )

    attributes = (
        proposal.proposed_attributes_json
        if isinstance(proposal.proposed_attributes_json, list)
        else []
    )
    highlights = [
        str(h).strip()
        for h in (
            proposal.card_highlights_json
            if isinstance(proposal.card_highlights_json, list)
            else []
        )
        if h is not None and str(h).strip()
    ]
    long_highlights = [
        h for h in highlights if len(h) > CARD_HIGHLIGHT_MAX_CHARS
    ]
    highlights_within_limit_count = len(highlights) - len(long_highlights)
    highlights_all_ok = len(highlights) > 0 and len(long_highlights) == 0

    combined_text = f"{title}\n{description}"
    cliches_found = detect_ai_cliches(combined_text)

    snap = baseline_snapshot or proposal.baseline_snapshot
    raw_item = snap.raw_item_json if snap and isinstance(snap.raw_item_json, dict) else {}
    raw_desc = (
        snap.raw_description_json
        if snap and isinstance(snap.raw_description_json, dict)
        else {}
    )
    extracted_facts = (
        proposal.extracted_facts_json
        if isinstance(proposal.extracted_facts_json, dict)
        else {}
    )
    unverified_claims = detect_unverified_technical_claims(
        proposed_text=combined_text,
        extracted_facts=extracted_facts,
        raw_item_json=raw_item,
        raw_description_json=raw_desc,
    )
    auditor_warnings = (
        proposal.auditor_warnings
        if isinstance(proposal.auditor_warnings, list)
        else []
    )
    has_auditor_hallucination_warning = any(
        "alucinação" in str(w).lower() for w in auditor_warnings
    )

    return {
        "title_length": title_len,
        "title_max_length": ML_MAX_TITLE_LENGTH,
        "title_ideal_min": ML_IDEAL_MIN_TITLE_LENGTH,
        "title_is_ideal": title_is_ideal,
        "title_is_valid": title_is_valid,
        "title_is_all_caps": title_is_all_caps,
        "attributes_count": len(attributes),
        "highlights_total": len(highlights),
        "highlights_within_limit_count": highlights_within_limit_count,
        "long_highlights": long_highlights,
        "highlights_all_ok": highlights_all_ok,
        "highlight_max_chars": CARD_HIGHLIGHT_MAX_CHARS,
        "cliches_found": cliches_found,
        "has_zero_cliches": len(cliches_found) == 0,
        "unverified_claims": unverified_claims,
        "has_zero_unverified_claims": (
            len(unverified_claims) == 0 and not has_auditor_hallucination_warning
        ),
    }


def _resolve_prompt_config(
    agent_name: str,
    channel: str = PromptChannelChoices.MERCADO_LIVRE,
) -> tuple[str, list[str]]:
    """Retorna (system_prompt, forbidden_terms) do banco ou fallback dos defaults."""
    config = PromptConfig.get_active(agent_name=agent_name, channel=channel)
    if config is not None:
        terms = (
            list(config.forbidden_terms)
            if isinstance(config.forbidden_terms, list)
            else []
        )
        return config.system_prompt, terms

    for item in DEFAULT_PROMPTS:
        if item["agent_name"] == agent_name:
            return str(item["system_prompt"]), list(item.get("forbidden_terms", []))
    return "", list(DEFAULT_FORBIDDEN_TERMS)


def filter_editable_category_attributes(
    category_attributes_json: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Remove SELLER_SKU e atributos read_only ou hidden antes de enviar ao agente ATTRIBUTES."""
    if not isinstance(category_attributes_json, list):
        return []

    filtered: list[dict[str, Any]] = []
    for attr in category_attributes_json:
        if not isinstance(attr, dict):
            continue
        attr_id = str(attr.get("id") or "").strip().upper()
        if not attr_id or attr_id in PROTECTED_ATTRIBUTE_IDS:
            continue

        tags = attr.get("tags")
        is_read_only = bool(attr.get("read_only"))
        is_hidden = bool(attr.get("hidden"))

        if isinstance(tags, dict):
            is_read_only = is_read_only or bool(tags.get("read_only"))
            is_hidden = is_hidden or bool(tags.get("hidden"))
        elif isinstance(tags, (list, tuple, set)):
            tag_set = {str(t).lower() for t in tags}
            is_read_only = is_read_only or ("read_only" in tag_set)
            is_hidden = is_hidden or ("hidden" in tag_set)

        if is_read_only or is_hidden:
            continue

        filtered.append(attr)

    return filtered


def run_extractor(
    raw_item_json: dict[str, Any],
    raw_description_json: dict[str, Any],
    channel: str = PromptChannelChoices.MERCADO_LIVRE,
    client: GeminiStructuredClient | None = None,
    images: list[tuple[bytes, str]] | None = None,
) -> tuple[ExtractedFacts, dict[str, int]]:
    """Sub-Agente 1 (EXTRACTOR): extrai apenas fatos técnicos comprovados do anúncio e imagens."""
    llm_client = client or GeminiStructuredClient()
    system_prompt, _ = _resolve_prompt_config(AgentNameChoices.EXTRACTOR, channel)

    source_summary = {
        "title": raw_item_json.get("title", ""),
        "condition": raw_item_json.get("condition", ""),
        "plain_text_description": raw_description_json.get("plain_text", ""),
        "existing_attributes": [
            {
                "id": a.get("id"),
                "name": a.get("name"),
                "value_name": a.get("value_name"),
            }
            for a in (raw_item_json.get("attributes") or [])
            if isinstance(a, dict)
            and str(a.get("id") or "").upper() not in PROTECTED_ATTRIBUTE_IDS
        ],
    }
    user_prompt = (
        "Extraia os fatos técnicos estritamente comprovados deste anúncio bruto. "
        "Qualquer campo sem comprovação explícita DEVE ser retornado como null.\n\n"
        f"DADOS DA FONTE:\n{json.dumps(source_summary, ensure_ascii=False, indent=2)}"
    )
    return llm_client.generate_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_schema=ExtractedFacts,
        images=images,
    )


def run_attributes_agent(
    extracted_facts: ExtractedFacts,
    category_attributes_json: list[dict[str, Any]],
    channel: str = PromptChannelChoices.MERCADO_LIVRE,
    client: GeminiStructuredClient | None = None,
) -> tuple[AttributesOutput, dict[str, int]]:
    """Sub-Agente 2 (ATTRIBUTES): preenche ficha técnica bloqueando SELLER_SKU e read-only na entrada e saída."""
    llm_client = client or GeminiStructuredClient()
    system_prompt, _ = _resolve_prompt_config(AgentNameChoices.ATTRIBUTES, channel)

    allowed_attributes = filter_editable_category_attributes(category_attributes_json)
    allowed_ids: set[str] = {
        str(a.get("id")).strip().upper()
        for a in allowed_attributes
        if a.get("id")
    }

    compact_schema = [
        {
            "id": a.get("id"),
            "name": a.get("name"),
            "value_type": a.get("value_type"),
            "tags": a.get("tags"),
            "values": [
                v.get("name")
                for v in (a.get("values") or [])[:15]
                if isinstance(v, dict) and v.get("name")
            ],
        }
        for a in allowed_attributes
    ]

    user_prompt = (
        "Cruze os fatos extraídos (ExtractedFacts) com o schema de atributos permitidos da categoria.\n"
        "Preencha apenas atributos comprovados e JAMAIS inclua SELLER_SKU ou atributos read-only.\n\n"
        f"EXTRACTED_FACTS:\n{extracted_facts.model_dump_json(indent=2)}\n\n"
        f"CATEGORY_ATTRIBUTES_SCHEMA:\n{json.dumps(compact_schema, ensure_ascii=False, indent=2)}"
    )

    output, usage = llm_client.generate_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_schema=AttributesOutput,
    )

    # Filtro determinístico de saída: descarta SELLER_SKU e qualquer ID que não estava permitido
    sanitized_attributes = [
        attr
        for attr in output.attributes
        if attr.id.strip().upper() not in PROTECTED_ATTRIBUTE_IDS
        and (not allowed_ids or attr.id.strip().upper() in allowed_ids)
    ]
    output.attributes = sanitized_attributes
    output.skipped_required_ids = [
        req_id
        for req_id in output.skipped_required_ids
        if str(req_id).strip().upper() not in PROTECTED_ATTRIBUTE_IDS
    ]
    return output, usage


def run_seo_copy_agent(
    extracted_facts: ExtractedFacts,
    filled_attributes: AttributesOutput,
    raw_item_json: dict[str, Any],
    raw_description_json: dict[str, Any],
    sold_quantity: int = 0,
    channel: str = PromptChannelChoices.MERCADO_LIVRE,
    client: GeminiStructuredClient | None = None,
    autosuggest_terms: list[str] | None = None,
) -> tuple[SeoCopyOutput, dict[str, int]]:
    """Sub-Agente 3 (SEO_COPY): gera título (<= 60 chars no ML), descrição em texto puro, cards e vídeo."""
    llm_client = client or GeminiStructuredClient()
    system_prompt, forbidden_terms = _resolve_prompt_config(
        AgentNameChoices.SEO_COPY,
        channel,
    )

    title_lock_note = (
        f"ATENÇÃO: Este anúncio possui sold_quantity={sold_quantity} (> 0). No Mercado Livre o título "
        "ao vivo ficará bloqueado no envio final, mas ainda assim proponha um título SEO válido (<= 60 caracteres) "
        "para referência e capriche na descrição e atributos."
        if sold_quantity > 0
        else "Este anúncio possui sold_quantity=0 (título editável). O título proposto DEVE ter no máximo 60 caracteres."
    )

    autosuggest_block = ""
    if autosuggest_terms:
        autosuggest_block = (
            "TERMOS REAIS BUSCADOS NO MERCADO LIVRE (AUTOSUGGEST PÚBLICO):\n"
            f"{json.dumps(autosuggest_terms, ensure_ascii=False)}\n"
            "INSTRUÇÃO DE USO DO AUTOSUGGEST: Termos reais buscados no Mercado Livre — use apenas termos "
            "100% compatíveis com os fatos comprovados em ExtractedFacts; nunca invente marca, voltagem "
            "ou compatibilidade só porque apareceu no Autosuggest.\n\n"
        )

    user_prompt = (
        f"CANAL: {channel}\n"
        f"{title_lock_note}\n"
        f"TÍTULO ORIGINAL DO FORNECEDOR: {raw_item_json.get('title', '')}\n"
        f"DESCRIÇÃO ORIGINAL DO FORNECEDOR: {raw_description_json.get('plain_text', '')}\n"
        f"TERMOS ESTRITAMENTE PROIBIDOS: {json.dumps(forbidden_terms, ensure_ascii=False)}\n\n"
        f"{autosuggest_block}"
        f"FATOS COMPROVADOS (ExtractedFacts):\n{extracted_facts.model_dump_json(indent=2)}\n\n"
        f"FICHA TÉCNICA PREENCHIDA:\n{filled_attributes.model_dump_json(indent=2)}"
    )

    return llm_client.generate_structured(
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        response_schema=SeoCopyOutput,
    )


def run_auditor(
    extracted_facts: ExtractedFacts,
    filled_attributes: AttributesOutput,
    seo_copy: SeoCopyOutput,
    sold_quantity: int = 0,
    channel: str = PromptChannelChoices.MERCADO_LIVRE,
    client: GeminiStructuredClient | None = None,
    raw_item_json: dict[str, Any] | None = None,
    raw_description_json: dict[str, Any] | None = None,
) -> tuple[AuditorOutput, dict[str, int]]:
    """Sub-Agente 4 (AUDITOR): audita alucinações + aplica travas determinísticas em Python."""
    llm_client = client or GeminiStructuredClient()
    auditor_prompt, auditor_terms = _resolve_prompt_config(
        AgentNameChoices.AUDITOR,
        channel,
    )
    _, seo_terms = _resolve_prompt_config(AgentNameChoices.SEO_COPY, channel)

    # Combina termos proibidos configurados no banco (ou defaults) preservando ordem sem duplicatas
    combined_forbidden_terms: list[str] = []
    seen_lower: set[str] = set()
    for term in [*auditor_terms, *seo_terms]:
        cleaned = str(term).strip()
        if cleaned and cleaned.lower() not in seen_lower:
            seen_lower.add(cleaned.lower())
            combined_forbidden_terms.append(cleaned)

    user_prompt = (
        f"Audite a proposta de otimização para o canal {channel} (sold_quantity={sold_quantity}).\n"
        f"TERMOS PROIBIDOS: {json.dumps(combined_forbidden_terms, ensure_ascii=False)}\n\n"
        f"FATOS EXTRAÍDOS DA FONTE (ExtractedFacts):\n{extracted_facts.model_dump_json(indent=2)}\n\n"
        f"ATRIBUTOS PROPOSTOS:\n{filled_attributes.model_dump_json(indent=2)}\n\n"
        f"SEO & COPY PROPOSTOS:\n{seo_copy.model_dump_json(indent=2)}"
    )

    auditor_output, usage = llm_client.generate_structured(
        system_prompt=auditor_prompt,
        user_prompt=user_prompt,
        response_schema=AuditorOutput,
    )

    # ==========================================================================
    # TRAVAS DETERMINÍSTICAS EM PYTHON (Sobrepor nota otimista do LLM)
    # ==========================================================================
    has_deterministic_violation = False
    has_cliche_violation = False
    proposed_title_clean = (seo_copy.proposed_title or "").strip()
    combined_text = f"{proposed_title_clean}\n{seo_copy.proposed_description}"
    combined_text_lower = combined_text.lower()

    existing_found_lower = {
        t.lower() for t in auditor_output.forbidden_terms_found
    }

    # 1. Blocklist de Termos Proibidos
    for term in combined_forbidden_terms:
        if term.lower() in combined_text_lower:
            has_deterministic_violation = True
            if term.lower() not in existing_found_lower:
                auditor_output.forbidden_terms_found.append(term)
                existing_found_lower.add(term.lower())
            warning_msg = (
                f"[Trava Determinística] Termo proibido detectado no texto proposto: '{term}'."
            )
            if warning_msg not in auditor_output.warnings:
                auditor_output.warnings.append(warning_msg)

    # 2. Limite máximo de 60 caracteres no Mercado Livre
    if (
        channel == PromptChannelChoices.MERCADO_LIVRE
        and len(seo_copy.proposed_title) > ML_MAX_TITLE_LENGTH
    ):
        has_deterministic_violation = True
        len_warning = (
            f"[Trava Determinística] Título proposto possui {len(seo_copy.proposed_title)} "
            f"caracteres (máximo permitido no Mercado Livre: {ML_MAX_TITLE_LENGTH})."
        )
        if len_warning not in auditor_output.warnings:
            auditor_output.warnings.append(len_warning)

    # 3. Detector Determinístico de Alucinação Técnica Crítica (Voltagem, Potência W, Garantia)
    unverified_claims = detect_unverified_technical_claims(
        proposed_text=combined_text,
        extracted_facts=extracted_facts,
        raw_item_json=raw_item_json,
        raw_description_json=raw_description_json,
    )
    if unverified_claims:
        auditor_output.has_hallucination_risk = True
        has_deterministic_violation = True
        for claim in unverified_claims:
            claim_warning = (
                f"[Trava Anti-Alucinação] Afirmação técnica não comprovada na fonte detectada: '{claim}'."
            )
            if claim_warning not in auditor_output.warnings:
                auditor_output.warnings.append(claim_warning)

    if auditor_output.has_hallucination_risk:
        has_deterministic_violation = True
        hallucination_warning = (
            "[Trava Determinística] Risco de alucinação técnica apontado na auditoria."
        )
        if not any("alucinação" in w.lower() for w in auditor_output.warnings):
            auditor_output.warnings.append(hallucination_warning)

    # 4. Detector de Clichês Genéricos de IA (teto máximo = 85)
    detected_cliches = detect_ai_cliches(combined_text)
    if detected_cliches:
        has_cliche_violation = True
        for cliche in detected_cliches:
            cliche_warning = (
                f"Clichê genérico de IA detectado: '{cliche}'."
            )
            if cliche_warning not in auditor_output.warnings:
                auditor_output.warnings.append(cliche_warning)

    # 5. Validador de Qualidade SEO e Mídia (card_highlights > 55 chars, título curto < 30 ou > 70% MAIÚSCULAS)
    for idx, highlight in enumerate(seo_copy.card_highlights or [], start=1):
        hl_clean = str(highlight or "").strip()
        if len(hl_clean) > CARD_HIGHLIGHT_MAX_CHARS:
            hl_warning = (
                f"[Qualidade de Mídia] Destaque #{idx} do card possui {len(hl_clean)} caracteres "
                f"(recomendado <= {CARD_HIGHLIGHT_MAX_CHARS} para não truncar no card 1200x1200): '{hl_clean}'."
            )
            if hl_warning not in auditor_output.warnings:
                auditor_output.warnings.append(hl_warning)

    if (
        channel == PromptChannelChoices.MERCADO_LIVRE
        and 0 < len(proposed_title_clean) < ML_MIN_RECOMMENDED_TITLE_LENGTH
    ):
        short_title_warning = (
            f"[Qualidade SEO] Título proposto possui apenas {len(proposed_title_clean)} caracteres "
            f"(subaproveitado para busca no Mercado Livre; recomendado entre {ML_IDEAL_MIN_TITLE_LENGTH} e {ML_MAX_TITLE_LENGTH})."
        )
        if short_title_warning not in auditor_output.warnings:
            auditor_output.warnings.append(short_title_warning)

    if _is_mostly_uppercase(proposed_title_clean):
        caps_warning = (
            "[Qualidade SEO] Título proposto possui mais de 70% das letras em MAIÚSCULAS "
            "(evite ALL CAPS no Mercado Livre)."
        )
        if caps_warning not in auditor_output.warnings:
            auditor_output.warnings.append(caps_warning)

    # 6. Aviso Pre-Flight de Título Bloqueado por Vendas
    if sold_quantity > 0 and channel == PromptChannelChoices.MERCADO_LIVRE:
        sold_note = (
            f"[Aviso Pre-Flight] Anúncio possui {sold_quantity} venda(s); o campo 'title' "
            "será omitido automaticamente no PATCH da Fase 3."
        )
        if sold_note not in auditor_output.warnings:
            auditor_output.warnings.append(sold_note)

    if has_cliche_violation:
        auditor_output.confidence_score = min(
            int(auditor_output.confidence_score),
            AI_CLICHE_MAX_SCORE,
        )

    if has_deterministic_violation:
        auditor_output.confidence_score = min(
            int(auditor_output.confidence_score),
            AUDITOR_PENALTY_MAX_SCORE,
        )

    return auditor_output, usage


class OptimizationPipelineService:
    """Orquestrador sequencial dos 4 sub-agentes gerando uma OptimizationProposal auditada."""

    @classmethod
    def run_for_listing(
        cls,
        listing: Listing,
        client: GeminiStructuredClient | None = None,
    ) -> OptimizationProposal:
        """Executa o pipeline completo para um Listing e persiste a OptimizationProposal."""
        baseline_snapshot: ListingSnapshot | None = (
            listing.snapshots.filter(is_baseline=True).order_by("-captured_at").first()
            or listing.snapshots.order_by("-captured_at").first()
        )
        if baseline_snapshot is None:
            raise ValueError(
                f"O anúncio {listing.external_id} não possui ListingSnapshot baseline para otimização."
            )

        llm_client = client or GeminiStructuredClient()
        channel = listing.account.channel

        raw_item_json = baseline_snapshot.raw_item_json or {}
        raw_description_json = baseline_snapshot.raw_description_json or {}
        category_attributes_json = baseline_snapshot.category_attributes_json or []

        images = download_listing_images(raw_item_json, max_images=3)

        total_tokens = 0

        # 1. EXTRACTOR
        extracted_facts, usage_1 = run_extractor(
            raw_item_json=raw_item_json,
            raw_description_json=raw_description_json,
            channel=channel,
            client=llm_client,
            images=images,
        )
        total_tokens += usage_1["total_tokens"]

        # 2. ATTRIBUTES
        filled_attributes, usage_2 = run_attributes_agent(
            extracted_facts=extracted_facts,
            category_attributes_json=category_attributes_json,
            channel=channel,
            client=llm_client,
        )
        total_tokens += usage_2["total_tokens"]

        # 3. SEO & COPY (enriquecido com termos reais do Autosuggest público do Mercado Livre)
        raw_title_for_seed = str(
            raw_item_json.get("title") or listing.original_title or ""
        )
        seed_query = extract_seed_query(raw_title_for_seed)
        autosuggest_terms = (
            fetch_ml_autosuggest(seed_query, limit=8)
            if channel == PromptChannelChoices.MERCADO_LIVRE and seed_query
            else []
        )

        seo_copy, usage_3 = run_seo_copy_agent(
            extracted_facts=extracted_facts,
            filled_attributes=filled_attributes,
            raw_item_json=raw_item_json,
            raw_description_json=raw_description_json,
            sold_quantity=listing.sold_quantity,
            channel=channel,
            client=llm_client,
            autosuggest_terms=autosuggest_terms,
        )
        total_tokens += usage_3["total_tokens"]

        # 4. AUDITOR + Travas Determinísticas
        auditor_result, usage_4 = run_auditor(
            extracted_facts=extracted_facts,
            filled_attributes=filled_attributes,
            seo_copy=seo_copy,
            sold_quantity=listing.sold_quantity,
            channel=channel,
            client=llm_client,
            raw_item_json=raw_item_json,
            raw_description_json=raw_description_json,
        )
        total_tokens += usage_4["total_tokens"]

        extracted_facts_payload = extracted_facts.model_dump()
        if autosuggest_terms:
            extracted_facts_payload["_ml_autosuggest_terms"] = list(autosuggest_terms)

        proposal = OptimizationProposal.objects.create(
            listing=listing,
            baseline_snapshot=baseline_snapshot,
            extracted_facts_json=extracted_facts_payload,
            proposed_title=seo_copy.proposed_title[:255],
            proposed_description=seo_copy.proposed_description,
            proposed_attributes_json=[
                attr.model_dump() for attr in filled_attributes.attributes
            ],
            card_highlights_json=list(seo_copy.card_highlights),
            video_script_json=seo_copy.video_script.model_dump(),
            media_assets_json={},
            auditor_warnings=list(auditor_result.warnings),
            confidence_score=auditor_result.confidence_score,
            status=ProposalStatus.PENDING_REVIEW,
            llm_tokens_used=total_tokens,
        )

        listing.confidence_score = auditor_result.confidence_score
        listing.status = ListingStatus.REVIEW
        listing.save(update_fields=["confidence_score", "status", "updated_at"])

        opt_severity = (
            AuditSeverityChoices.INFO
            if int(proposal.confidence_score or 0) >= 80
            else AuditSeverityChoices.WARNING
        )
        record_audit_event(
            listing=listing,
            proposal=proposal,
            event_type=AuditEventTypeChoices.OPTIMIZED,
            severity=opt_severity,
            summary=(
                f"Proposta #{proposal.pk} gerada pelos 4 sub-agentes "
                f"(Nota {proposal.confidence_score}/100, {total_tokens} tokens)."
            ),
            metadata={
                "confidence_score": proposal.confidence_score,
                "llm_tokens_used": total_tokens,
                "warnings_count": len(auditor_result.warnings),
            },
        )

        return proposal
