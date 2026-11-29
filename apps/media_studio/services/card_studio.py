"""Estúdio de Cards Informativos 1200x1200 via Templates HTML/CSS (Light, Dark, MP072 Light e MP072 Dark) + Playwright."""
import base64
from pathlib import Path
from typing import Any

from django.template.loader import render_to_string
from playwright.sync_api import sync_playwright

from apps.catalog.models import OptimizationProposal
from apps.marketplaces.sanitizer import FORBIDDEN_ATTRIBUTE_IDS

ALLOWED_CARD_THEMES: tuple[str, ...] = (
    "light",
    "dark",
    "mp072_light",
    "mp072_dark",
)

FACT_LABELS_PT: list[tuple[str, str]] = [
    ("brand", "Marca"),
    ("model", "Modelo"),
    ("material", "Material"),
    ("color", "Cor"),
    ("voltage", "Voltagem"),
    ("dimensions", "Dimensões"),
    ("weight", "Peso"),
]


def resolve_card_theme(
    card_theme: str | None = None,
    fallback: str = "light",
) -> str:
    """Normaliza o tema do card para 'light', 'dark', 'mp072_light' ou 'mp072_dark'."""
    candidate = str(card_theme or "").strip().lower()
    if candidate in ALLOWED_CARD_THEMES:
        return candidate
    if fallback in ALLOWED_CARD_THEMES:
        return fallback
    return "light"


def image_bytes_to_data_uri(
    image_bytes: bytes,
    mime_type: str = "image/png",
) -> str:
    """Converte bytes de imagem em Data URI base64 para embutir nos templates HTML."""
    encoded = base64.b64encode(image_bytes).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def _extract_store_branding(proposal: OptimizationProposal) -> dict[str, str]:
    """
    Extrai logo (em Data URI base64) e tagline da MarketplaceAccount para os 4 cards informativos.
    (Jamais utilizado na WHITE_BG_COVER, que permanece 100% fundo #FFFFFF puro).
    """
    listing = getattr(proposal, "listing", None)
    account = getattr(listing, "account", None) if listing else None
    if account is None:
        return {
            "brand_logo_data_uri": "",
            "brand_tagline": "",
            "store_name": "",
        }

    brand_tagline = str(getattr(account, "brand_tagline", "") or "").strip()
    store_name = str(getattr(account, "name", "") or "").strip()
    brand_logo_data_uri = ""

    logo_field = getattr(account, "brand_logo", None)
    if logo_field and getattr(logo_field, "name", ""):
        try:
            ext = Path(str(logo_field.name)).suffix.lower()
            mime = "image/jpeg" if ext in {".jpg", ".jpeg"} else "image/png"
            if ext == ".webp":
                mime = "image/webp"
            with logo_field.open("rb") as f:
                logo_bytes = f.read()
            if logo_bytes:
                brand_logo_data_uri = image_bytes_to_data_uri(logo_bytes, mime)
        except Exception:
            brand_logo_data_uri = ""

    return {
        "brand_logo_data_uri": brand_logo_data_uri,
        "brand_tagline": brand_tagline,
        "store_name": store_name,
    }


def _clean_verified_specs(proposal: OptimizationProposal) -> list[dict[str, str]]:
    """Extrai apenas atributos e fatos técnicos não nulos, bloqueando estritamente SELLER_SKU."""
    specs: list[dict[str, str]] = []
    seen_labels: set[str] = set()
    sku_readonly = str(getattr(proposal.listing, "sku_readonly", "") or "").strip()

    for attr in proposal.proposed_attributes_json or []:
        if not isinstance(attr, dict):
            continue
        attr_id = str(attr.get("id") or "").strip()
        if not attr_id or attr_id.upper() in FORBIDDEN_ATTRIBUTE_IDS:
            continue
        name = str(attr.get("name") or attr_id).strip()
        if name.upper() in FORBIDDEN_ATTRIBUTE_IDS:
            continue
        val = attr.get("value_name")
        if val is None:
            continue
        val_str = str(val).strip()
        if not val_str or val_str.lower() in ("none", "null", "n/a", "-"):
            continue
        if sku_readonly and val_str == sku_readonly:
            continue
        key_lower = name.lower()
        if key_lower not in seen_labels:
            seen_labels.add(key_lower)
            specs.append({"label": name, "value": val_str})

    facts: dict[str, Any] = (
        proposal.extracted_facts_json
        if isinstance(proposal.extracted_facts_json, dict)
        else {}
    )
    for field_key, label_pt in FACT_LABELS_PT:
        raw_val = facts.get(field_key)
        if raw_val is None:
            continue
        val_str = str(raw_val).strip()
        if not val_str or val_str.lower() in ("none", "null", "n/a", "-"):
            continue
        if sku_readonly and val_str == sku_readonly:
            continue
        if label_pt.lower() not in seen_labels:
            seen_labels.add(label_pt.lower())
            specs.append({"label": label_pt, "value": val_str})

    return specs[:6]


def _clean_included_items(proposal: OptimizationProposal) -> list[str]:
    """Retorna itens inclusos comprovados na embalagem (sem valores nulos ou SELLER_SKU)."""
    facts: dict[str, Any] = (
        proposal.extracted_facts_json
        if isinstance(proposal.extracted_facts_json, dict)
        else {}
    )
    raw_items = facts.get("included_items")
    if not isinstance(raw_items, list):
        return []
    sku_readonly = str(getattr(proposal.listing, "sku_readonly", "") or "").strip()
    cleaned: list[str] = []
    for item in raw_items:
        if item is None:
            continue
        text = str(item).strip()
        if (
            text
            and text.lower() not in ("none", "null")
            and "seller_sku" not in text.lower()
            and (not sku_readonly or sku_readonly not in text)
        ):
            cleaned.append(text)
    return cleaned[:5]


def _clean_usage_and_compatibility(proposal: OptimizationProposal) -> list[str]:
    """Extrai usos práticos/compatibilidade comprovados de extracted_facts_json sem inventar dados."""
    facts: dict[str, Any] = (
        proposal.extracted_facts_json
        if isinstance(proposal.extracted_facts_json, dict)
        else {}
    )
    sku_readonly = str(getattr(proposal.listing, "sku_readonly", "") or "").strip()
    items: list[str] = []
    for key in ("compatibility", "verified_features"):
        raw_list = facts.get(key)
        if isinstance(raw_list, list):
            for entry in raw_list:
                if entry is None:
                    continue
                text = str(entry).strip()
                if (
                    text
                    and text.lower() not in ("none", "null")
                    and "seller_sku" not in text.lower()
                    and (not sku_readonly or sku_readonly not in text)
                    and text not in items
                ):
                    items.append(text)
    if not items and isinstance(proposal.card_highlights_json, list):
        for hl in proposal.card_highlights_json:
            text = str(hl or "").strip()
            if (
                text
                and "seller_sku" not in text.lower()
                and (not sku_readonly or sku_readonly not in text)
                and text not in items
            ):
                items.append(text)
    return items[:4]


def _clean_compatibility_list(proposal: OptimizationProposal) -> list[str]:
    """Extrai a lista de compatibilidades técnicas/aplicações para o 4º Card Informativo."""
    facts: dict[str, Any] = (
        proposal.extracted_facts_json
        if isinstance(proposal.extracted_facts_json, dict)
        else {}
    )
    sku_readonly = str(getattr(proposal.listing, "sku_readonly", "") or "").strip()
    compat_items: list[str] = []
    raw_compat = facts.get("compatibility")
    if isinstance(raw_compat, list):
        for entry in raw_compat:
            if entry is None:
                continue
            text = str(entry).strip()
            if (
                text
                and text.lower() not in ("none", "null")
                and "seller_sku" not in text.lower()
                and (not sku_readonly or sku_readonly not in text)
                and text not in compat_items
            ):
                compat_items.append(text)

    if not compat_items:
        compat_items = _clean_usage_and_compatibility(proposal)

    return compat_items[:5]


def build_benefits_card_html(
    proposal: OptimizationProposal,
    cutout_png_bytes: bytes,
    card_theme: str = "light",
) -> str:
    """Renderiza o HTML do Card 1 (Benefícios) nos temas light, dark, mp072_light ou mp072_dark."""
    theme = resolve_card_theme(card_theme)
    branding = _extract_store_branding(proposal)
    highlights_raw = (
        proposal.card_highlights_json
        if isinstance(proposal.card_highlights_json, list)
        else []
    )
    highlights = [
        str(h).strip()
        for h in highlights_raw
        if h is not None and str(h).strip()
    ][:4]

    if not highlights:
        facts = (
            proposal.extracted_facts_json
            if isinstance(proposal.extracted_facts_json, dict)
            else {}
        )
        verified = facts.get("verified_features") or []
        highlights = [
            str(f).strip()
            for f in verified
            if f is not None and str(f).strip()
        ][:4]

    facts_dict = (
        proposal.extracted_facts_json
        if isinstance(proposal.extracted_facts_json, dict)
        else {}
    )
    product_type = str(
        facts_dict.get("product_type") or proposal.proposed_title
    ).strip()

    context = {
        "card_theme": theme,
        "product_title": proposal.proposed_title,
        "product_type": product_type,
        "cutout_data_uri": image_bytes_to_data_uri(cutout_png_bytes, "image/png"),
        "highlights": highlights,
        **branding,
    }
    return render_to_string("media_studio/card_benefits.html", context)


def build_specs_card_html(
    proposal: OptimizationProposal,
    cutout_png_bytes: bytes,
    card_theme: str = "light",
) -> str:
    """Renderiza o HTML do Card 2 (Ficha Técnica) sem SELLER_SKU."""
    theme = resolve_card_theme(card_theme)
    branding = _extract_store_branding(proposal)
    specs = _clean_verified_specs(proposal)
    included_items = _clean_included_items(proposal)
    facts_dict = (
        proposal.extracted_facts_json
        if isinstance(proposal.extracted_facts_json, dict)
        else {}
    )
    product_type = str(
        facts_dict.get("product_type") or proposal.proposed_title
    ).strip()

    context = {
        "card_theme": theme,
        "product_title": proposal.proposed_title,
        "product_type": product_type,
        "cutout_data_uri": image_bytes_to_data_uri(cutout_png_bytes, "image/png"),
        "specs": specs,
        "included_items": included_items,
        **branding,
    }
    return render_to_string("media_studio/card_specs.html", context)


def build_package_card_html(
    proposal: OptimizationProposal,
    cutout_png_bytes: bytes,
    card_theme: str = "light",
) -> str:
    """Renderiza o HTML do Card 3 (O Que Vem na Embalagem & Uso Prático)."""
    theme = resolve_card_theme(card_theme)
    branding = _extract_store_branding(proposal)
    included_items = _clean_included_items(proposal)
    usage_items = _clean_usage_and_compatibility(proposal)

    facts_dict = (
        proposal.extracted_facts_json
        if isinstance(proposal.extracted_facts_json, dict)
        else {}
    )
    product_type = str(
        facts_dict.get("product_type") or proposal.proposed_title
    ).strip()

    if not included_items:
        included_items = usage_items[:3] if usage_items else [product_type]

    context = {
        "card_theme": theme,
        "product_title": proposal.proposed_title,
        "product_type": product_type,
        "cutout_data_uri": image_bytes_to_data_uri(cutout_png_bytes, "image/png"),
        "included_items": included_items,
        "usage_items": usage_items,
        **branding,
    }
    return render_to_string("media_studio/card_package.html", context)


def build_compatibility_card_html(
    proposal: OptimizationProposal,
    cutout_png_bytes: bytes,
    card_theme: str = "light",
) -> str:
    """Renderiza o HTML do Card 4 (Compatibilidade & Tabela de Especificações-Chave) sem SELLER_SKU."""
    theme = resolve_card_theme(card_theme)
    branding = _extract_store_branding(proposal)
    compatibility_items = _clean_compatibility_list(proposal)
    specs = _clean_verified_specs(proposal)

    facts_dict = (
        proposal.extracted_facts_json
        if isinstance(proposal.extracted_facts_json, dict)
        else {}
    )
    product_type = str(
        facts_dict.get("product_type") or proposal.proposed_title
    ).strip()

    if not compatibility_items:
        compatibility_items = [product_type]

    context = {
        "card_theme": theme,
        "product_title": proposal.proposed_title,
        "product_type": product_type,
        "cutout_data_uri": image_bytes_to_data_uri(cutout_png_bytes, "image/png"),
        "compatibility_items": compatibility_items,
        "specs": specs,
        **branding,
    }
    return render_to_string("media_studio/card_compatibility.html", context)


def render_html_to_image(
    html_content: str,
    width: int = 1200,
    height: int = 1200,
) -> bytes:
    """Renderiza uma string HTML em imagem PNG nítida usando Playwright Chromium headless."""
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            page = browser.new_page(
                viewport={"width": int(width), "height": int(height)},
                device_scale_factor=1,
            )
            page.set_content(html_content, wait_until="load")
            image_bytes = page.screenshot(
                type="png",
                clip={
                    "x": 0,
                    "y": 0,
                    "width": int(width),
                    "height": int(height),
                },
            )
            return image_bytes
        finally:
            browser.close()
