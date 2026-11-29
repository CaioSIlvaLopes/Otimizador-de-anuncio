"""Exportador em memória do Kit Completo (.ZIP) de uma OptimizationProposal (Item 30)."""
import io
import re
import zipfile
from typing import Any

from apps.catalog.models import OptimizationProposal
from apps.marketplaces.sanitizer import FORBIDDEN_ATTRIBUTE_IDS
from apps.media_studio.models import MediaAsset, MediaAssetStatus, MediaAssetType
from apps.media_studio.services.card_studio import FACT_LABELS_PT

# Mapeamento oficial de ordem de publicação e nomes padronizados dentro do .ZIP
KIT_MEDIA_EXPORT_ORDER: list[tuple[str, str]] = [
    (MediaAssetType.WHITE_BG_COVER, "01_capa_fundo_branco_1200x1200.jpg"),
    (MediaAssetType.INFO_CARD_BENEFITS, "02_card_beneficios_1200x1200.png"),
    (MediaAssetType.INFO_CARD_SPECS, "03_card_ficha_tecnica_1200x1200.png"),
    (MediaAssetType.INFO_CARD_PACKAGE, "04_card_embalagem_1200x1200.png"),
    (MediaAssetType.INFO_CARD_COMPATIBILITY, "05_card_compatibilidade_1200x1200.png"),
    (MediaAssetType.VIDEO_VERTICAL_9_16, "06_video_9_16_ml_tiktok.mp4"),
    (MediaAssetType.VIDEO_SQUARE_1_1, "07_video_1_1_shopee.mp4"),
]


def _sanitize_filename_token(raw: str) -> str:
    """Remove caracteres especiais para compor o nome seguro do arquivo .zip."""
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(raw or "").strip())
    return cleaned.strip("_") or "anuncio"


def _build_copy_and_specs_txt(proposal: OptimizationProposal) -> str:
    """Gera o conteúdo UTF-8 de 00_copy_e_ficha.txt sem vazar None nem SELLER_SKU."""
    listing = proposal.listing
    title = (proposal.proposed_title or "").strip()
    description = (proposal.proposed_description or "").strip()
    sold_qty = int(getattr(listing, "sold_quantity", 0) or 0)

    lines: list[str] = [
        "==========================================================================",
        f"KIT DE OTIMIZAÇÃO DE ANÚNCIO — {listing.external_id} (Proposta #{proposal.pk})",
        "==========================================================================",
        f"Loja / Conta: {listing.account.name} ({listing.account.get_channel_display()})",
        f"Nota do Auditor IA: {proposal.confidence_score}/100",
        f"Vendas Registradas: {sold_qty}",
        "",
        "--------------------------------------------------------------------------",
        f"1. TÍTULO OTIMIZADO ({len(title)}/60 caracteres)",
        "--------------------------------------------------------------------------",
        title,
    ]

    if sold_qty > 0:
        lines.extend(
            [
                "",
                f"[AVISO PRE-FLIGHT MERCADO LIVRE]: Este anúncio possui {sold_qty} venda(s).",
                "No Mercado Livre, o título fica bloqueado para edição após a 1ª venda.",
                "Atualize apenas a descrição, a ficha técnica e as fotos/vídeo.",
            ]
        )

    lines.extend(
        [
            "",
            "--------------------------------------------------------------------------",
            "2. DESCRIÇÃO OTIMIZADA (TEXTO PURO PRONTO PARA COPIAR E COLAR)",
            "--------------------------------------------------------------------------",
            description or "(Sem descrição proposta)",
            "",
            "--------------------------------------------------------------------------",
            "3. FICHA TÉCNICA / ATRIBUTOS COMPROVADOS",
            "--------------------------------------------------------------------------",
        ]
    )

    seen_labels: set[str] = set()
    attr_lines: list[str] = []

    raw_attrs = (
        proposal.proposed_attributes_json
        if isinstance(proposal.proposed_attributes_json, list)
        else []
    )
    for attr in raw_attrs:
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
        key = name.lower()
        if key not in seen_labels:
            seen_labels.add(key)
            attr_lines.append(f"- {name} ({attr_id}): {val_str}")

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
        if label_pt.lower() not in seen_labels:
            seen_labels.add(label_pt.lower())
            attr_lines.append(f"- {label_pt}: {val_str}")

    if attr_lines:
        lines.extend(attr_lines)
    else:
        lines.append("- (Nenhum atributo técnico adicional preenchido)")

    lines.extend(
        [
            "",
            "--------------------------------------------------------------------------",
            "4. DESTAQUES DOS CARDS INFORMATIVOS (CARD HIGHLIGHTS)",
            "--------------------------------------------------------------------------",
        ]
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
    if highlights:
        for idx, hl in enumerate(highlights, start=1):
            lines.append(f"0{idx}. {hl}")
    else:
        lines.append("- (Sem destaques cadastrados)")

    lines.extend(
        [
            "",
            "--------------------------------------------------------------------------",
            "5. ROTEIRO DO VÍDEO CURTO (9:16 ML CLIPS/TIKTOK & 1:1 SHOPEE)",
            "--------------------------------------------------------------------------",
        ]
    )
    video_script = (
        proposal.video_script_json
        if isinstance(proposal.video_script_json, dict)
        else {}
    )
    hook = str(video_script.get("hook") or "").strip()
    scenes = [
        str(s).strip()
        for s in (
            video_script.get("scenes")
            if isinstance(video_script.get("scenes"), list)
            else []
        )
        if s is not None and str(s).strip()
    ]
    cta = str(video_script.get("cta") or "").strip()

    lines.append(f"Hook (Abertura): {hook or '-'}")
    if scenes:
        for idx, sc in enumerate(scenes, start=1):
            lines.append(f"Cena {idx}: {sc}")
    lines.append(f"CTA (Chamada Final): {cta or '-'}")
    lines.append("")

    return "\n".join(lines)


def _build_readme_ordem_envio_txt(
    proposal: OptimizationProposal,
    included_filenames: list[str],
) -> str:
    """Gera o checklist rápido README_ORDEM_ENVIO.txt com a regra inviolável da WeDrop."""
    listing = proposal.listing
    media_list_str = (
        "\n".join(f"  [x] {fname}" for fname in included_filenames)
        if included_filenames
        else "  (Nenhuma mídia gerada ainda para esta proposta — gere Capa/Cards/Vídeos no painel)"
    )

    lines = [
        "==========================================================================",
        f"GUIA RÁPIDO DE PUBLICAÇÃO MANUAL — {listing.external_id}",
        "==========================================================================",
        "",
        "1. ORDEM OFICIAL DAS FOTOS E VÍDEOS NOS MARKETPLACES:",
        "   - 1ª Foto (Obrigatória): 01_capa_fundo_branco_1200x1200.jpg (Fundo #FFFFFF puro)",
        "   - 2ª Foto: 02_card_beneficios_1200x1200.png (Principais Destaques)",
        "   - 3ª Foto: 03_card_ficha_tecnica_1200x1200.png (Especificações Comprovadas)",
        "   - 4ª Foto: 04_card_embalagem_1200x1200.png (Conteúdo da Embalagem e Uso)",
        "   - Vídeo Vertical (9:16): 05_video_9_16_ml_tiktok.mp4 (Mercado Livre Clips / TikTok Shop)",
        "   - Vídeo Quadrado (1:1): 06_video_1_1_shopee.mp4 (Shopee Vídeo de Capa)",
        "",
        "2. ARQUIVOS DE MÍDIA INCLUÍDOS NESTE PACOTE (.ZIP):",
        media_list_str,
        "",
        "3. REGRA INVIOLÁVEL DE SEGURANÇA (VÍNCULO WEDROP):",
        "   - JAMAIS altere o campo SKU (seller_custom_field / SELLER_SKU).",
        "   - JAMAIS altere Preço, Estoque (available_quantity) ou Estrutura de Variações.",
        "   - A WeDrop depende do SKU original intocado para sincronizar estoque e pedidos.",
        "==========================================================================",
        "",
    ]
    return "\n".join(lines)


def _read_media_asset_bytes(asset: MediaAsset) -> bytes | None:
    """Lê os bytes de um MediaAsset pronto no disco/storage de forma resiliente."""
    if not asset.file:
        return None
    try:
        with asset.file.open("rb") as f:
            return f.read()
    except Exception:
        return None


def build_proposal_kit_zip(proposal: OptimizationProposal) -> tuple[bytes, str]:
    """
    Monta em memória o pacote .ZIP completo da proposta (copy + ficha + mídias + README).

    Retorna (zip_bytes, zip_filename).
    """
    ext_token = _sanitize_filename_token(proposal.listing.external_id)
    zip_filename = f"kit_{ext_token}_proposta_{proposal.pk}.zip"

    ready_assets = list(
        proposal.media_assets.filter(status=MediaAssetStatus.READY).order_by("-id")
    )
    latest_by_type: dict[str, MediaAsset] = {}
    for asset in ready_assets:
        if asset.asset_type not in latest_by_type:
            latest_by_type[asset.asset_type] = asset

    buf = io.BytesIO()
    included_media_files: list[str] = []

    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        # 1. 00_copy_e_ficha.txt
        copy_txt = _build_copy_and_specs_txt(proposal)
        zf.writestr("00_copy_e_ficha.txt", copy_txt.encode("utf-8"))

        # 2. Mídias em ordem oficial de publicação
        for asset_type, archive_name in KIT_MEDIA_EXPORT_ORDER:
            asset_obj = latest_by_type.get(asset_type)
            if asset_obj is None:
                continue
            payload = _read_media_asset_bytes(asset_obj)
            if payload:
                zf.writestr(archive_name, payload)
                included_media_files.append(archive_name)

        # 3. README_ORDEM_ENVIO.txt
        readme_txt = _build_readme_ordem_envio_txt(proposal, included_media_files)
        zf.writestr("README_ORDEM_ENVIO.txt", readme_txt.encode("utf-8"))

    return buf.getvalue(), zip_filename
