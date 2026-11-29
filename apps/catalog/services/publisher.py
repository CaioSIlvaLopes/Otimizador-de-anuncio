"""Serviço de publicação segura com Pre-Flight Check, modo Dry-Run, plano de mídia e cota diária."""
from typing import Any

from django.conf import settings
from django.utils import timezone

from apps.catalog.models import ListingStatus, OptimizationProposal, ProposalStatus
from apps.governance.models import AuditEventTypeChoices, DailyQuotaLog
from apps.governance.services.audit import record_audit_event
from apps.marketplaces.exceptions import (
    CircuitBreakerOpenError,
    DailyPatchQuotaExceededError,
    WriteDisabledError,
)
from apps.marketplaces.factory import get_adapter_for_account
from apps.marketplaces.sanitizer import sanitize_patch_payload
from apps.media_studio.models import MediaAsset, MediaAssetStatus, MediaAssetType

IMAGE_UPLOAD_PRIORITY: tuple[str, ...] = (
    MediaAssetType.WHITE_BG_COVER,
    MediaAssetType.INFO_CARD_BENEFITS,
    MediaAssetType.INFO_CARD_SPECS,
    MediaAssetType.INFO_CARD_PACKAGE,
    MediaAssetType.INFO_CARD_COMPATIBILITY,
)

VIDEO_ASSET_TYPES: tuple[str, ...] = (
    MediaAssetType.VIDEO_VERTICAL_9_16,
    MediaAssetType.VIDEO_SQUARE_1_1,
)


def _get_ordered_ready_images(proposal: OptimizationProposal) -> list[MediaAsset]:
    """Retorna as imagens prontas na ordem oficial: Capa Fundo Branco (1º) -> Card Benefícios -> Card Ficha Técnica."""
    ready_qs = proposal.media_assets.filter(
        asset_type__in=IMAGE_UPLOAD_PRIORITY,
        status=MediaAssetStatus.READY,
    )
    by_type = {a.asset_type: a for a in ready_qs if a.file}
    ordered: list[MediaAsset] = []
    for asset_type in IMAGE_UPLOAD_PRIORITY:
        if asset_type in by_type:
            ordered.append(by_type[asset_type])
    return ordered


def build_proposal_media_plan(proposal: OptimizationProposal) -> dict[str, Any]:
    """Monta o plano ordenado de imagens (WHITE_BG_COVER em 1º lugar) e vídeos 9:16 / 1:1 disponíveis."""
    ordered_images = _get_ordered_ready_images(proposal)
    ready_videos = list(
        proposal.media_assets.filter(
            asset_type__in=VIDEO_ASSET_TYPES,
            status=MediaAssetStatus.READY,
        ).order_by("id")
    )
    return {
        "ordered_pictures": [
            {
                "position": idx,
                "asset_id": img.pk,
                "asset_type": img.asset_type,
                "label": img.get_asset_type_display(),
                "url": img.file.url if img.file else "",
                "external_media_id": img.external_media_id,
                "dimensions": f"{img.width}x{img.height}",
            }
            for idx, img in enumerate(ordered_images, start=1)
        ],
        "videos": [
            {
                "asset_id": vid.pk,
                "asset_type": vid.asset_type,
                "label": vid.get_asset_type_display(),
                "url": vid.file.url if vid.file else "",
                "dimensions": f"{vid.width}x{vid.height}",
                "duration_seconds": (vid.metadata_json or {}).get(
                    "duration_seconds"
                ),
            }
            for vid in ready_videos
            if vid.file
        ],
    }


def build_safe_patch_payload(
    proposal: OptimizationProposal,
    live_item_data: dict[str, Any] | None = None,
    picture_ids: list[str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Monta o payload de atualização aplicando Pre-Flight Check (sold_quantity > 0) e whitelist."""
    preflight_warnings: list[str] = []

    if isinstance(live_item_data, dict) and "sold_quantity" in live_item_data:
        sold_quantity = int(live_item_data.get("sold_quantity") or 0)
    else:
        sold_quantity = int(proposal.listing.sold_quantity or 0)

    formatted_attributes: list[dict[str, str]] = []
    for attr in proposal.proposed_attributes_json or []:
        if not isinstance(attr, dict):
            continue
        attr_id = str(attr.get("id") or "").strip()
        value_name = str(attr.get("value_name") or "").strip()
        if not attr_id or not value_name or attr_id.upper() == "SELLER_SKU":
            continue
        formatted_attributes.append({"id": attr_id, "value_name": value_name})

    candidate_payload: dict[str, Any] = {
        "title": (proposal.proposed_title or "").strip(),
        "description": (proposal.proposed_description or "").strip(),
    }
    if formatted_attributes:
        candidate_payload["attributes"] = formatted_attributes

    if picture_ids:
        candidate_payload["pictures"] = [
            {"id": str(pid).strip()}
            for pid in picture_ids
            if pid and str(pid).strip()
        ]

    # Regra Inviolável #4: Pre-Flight Check antes de Publicar
    if sold_quantity > 0:
        candidate_payload.pop("title", None)
        preflight_warnings.append(
            f"Título omitido automaticamente no Pre-Flight: anúncio já possui {sold_quantity} venda(s)."
        )

    sanitized_payload = sanitize_patch_payload(candidate_payload)
    return sanitized_payload, preflight_warnings


def simulate_proposal_patch(
    proposal: OptimizationProposal,
    include_media: bool = False,
) -> dict[str, Any]:
    """Executa validação, sanitização e media_plan em modo Dry-Run sem disparar chamadas de escrita."""
    media_plan = build_proposal_media_plan(proposal)
    sim_pic_ids: list[str] | None = None
    if include_media and media_plan["ordered_pictures"]:
        sim_pic_ids = [
            item["external_media_id"] or f"SIMULATED_ML_PIC_{item['asset_id']}"
            for item in media_plan["ordered_pictures"]
        ]

    sanitized_payload, preflight_warnings = build_safe_patch_payload(
        proposal=proposal,
        live_item_data=None,
        picture_ids=sim_pic_ids,
    )
    account = proposal.listing.account
    publish_window_info = {
        "enabled": bool(account.publish_window_enabled),
        "start_hour": int(account.publish_window_start_hour),
        "end_hour": int(account.publish_window_end_hour),
        "is_open_now": bool(account.is_within_publish_window()),
        "next_window_start": account.next_publish_window_start().isoformat(),
    }
    record_audit_event(
        listing=proposal.listing,
        proposal=proposal,
        event_type=AuditEventTypeChoices.DRY_RUN,
        summary=(
            f"Simulação Dry-Run da Proposta #{proposal.pk} executada "
            f"(campos sanitizados: {', '.join(sorted(sanitized_payload.keys()))})."
        ),
        metadata={
            "payload_keys": sorted(sanitized_payload.keys()),
            "preflight_warnings": preflight_warnings,
            "publish_window": publish_window_info,
        },
    )
    return {
        "dry_run": True,
        "proposal_id": proposal.pk,
        "external_id": proposal.listing.external_id,
        "sku_readonly": proposal.listing.sku_readonly,
        "sold_quantity": proposal.listing.sold_quantity,
        "marketplace_write_enabled": bool(
            getattr(settings, "MARKETPLACE_WRITE_ENABLED", False)
        ),
        "publish_window": publish_window_info,
        "payload": sanitized_payload,
        "media_plan": media_plan,
        "preflight_warnings": preflight_warnings,
    }


def publish_proposal(
    proposal: OptimizationProposal,
    include_media: bool = False,
) -> dict[str, Any]:
    """Executa Pre-Flight ao vivo, faz upload opcional de imagens e envia o patch sanitizado."""
    if not bool(getattr(settings, "MARKETPLACE_WRITE_ENABLED", False)):
        raise WriteDisabledError(
            "Publicação bloqueada: MARKETPLACE_WRITE_ENABLED=False (Modo Somente Leitura)."
        )

    listing = proposal.listing
    account = listing.account

    if account.is_paused_by_circuit_breaker:
        raise CircuitBreakerOpenError(
            f"A conta '{account.name}' está pausada pelo circuit-breaker."
        )

    quota_log = DailyQuotaLog.get_today()
    if not quota_log.can_send_patch(account):
        raise DailyPatchQuotaExceededError(
            f"Limite diário de patches atingido para a conta '{account.name}' "
            f"({account.max_daily_patches}/dia)."
        )

    adapter = get_adapter_for_account(account)

    # Pre-Flight Check ao vivo: consulta sold_quantity atualizado antes do PUT
    live_item_data = adapter.get_listing_details(listing.external_id)
    live_sold_qty = int(live_item_data.get("sold_quantity") or 0)
    live_mp_status = str(
        live_item_data.get("status") or listing.marketplace_status
    )

    if (
        listing.sold_quantity != live_sold_qty
        or listing.marketplace_status != live_mp_status
    ):
        listing.sold_quantity = live_sold_qty
        listing.marketplace_status = live_mp_status
        listing.save(
            update_fields=["sold_quantity", "marketplace_status", "updated_at"]
        )

    uploaded_picture_ids: list[str] = []
    if include_media:
        ordered_images = _get_ordered_ready_images(proposal)
        for img_asset in ordered_images:
            if not img_asset.external_media_id and img_asset.file:
                upload_res = adapter.upload_picture(img_asset.file.path)
                ext_pic_id = str(upload_res.get("id") or "").strip()
                if ext_pic_id:
                    img_asset.external_media_id = ext_pic_id
                    img_asset.save(
                        update_fields=["external_media_id", "updated_at"]
                    )
            if img_asset.external_media_id:
                uploaded_picture_ids.append(img_asset.external_media_id)

    sanitized_payload, preflight_warnings = build_safe_patch_payload(
        proposal=proposal,
        live_item_data=live_item_data,
        picture_ids=uploaded_picture_ids if uploaded_picture_ids else None,
    )

    api_result = adapter.patch_content(
        external_id=listing.external_id,
        payload=sanitized_payload,
    )

    patches_today = quota_log.record_patch_sent(account)
    now = timezone.now()

    proposal.status = ProposalStatus.PUBLISHED
    proposal.published_at = now
    proposal.last_patch_payload_json = sanitized_payload
    proposal.error_message = ""
    proposal.save(
        update_fields=[
            "status",
            "published_at",
            "last_patch_payload_json",
            "error_message",
            "updated_at",
        ]
    )

    listing.status = ListingStatus.PUBLISHED
    listing.save(update_fields=["status", "updated_at"])

    record_audit_event(
        listing=listing,
        proposal=proposal,
        event_type=AuditEventTypeChoices.PUBLISHED,
        summary=(
            f"Patch da Proposta #{proposal.pk} publicado no marketplace para {listing.external_id} "
            f"(patch #{patches_today} do dia)."
        ),
        metadata={
            "payload_keys": sorted(sanitized_payload.keys()),
            "patches_sent_today": patches_today,
            "preflight_warnings": preflight_warnings,
        },
    )

    try:
        from apps.catalog.tasks import verify_wedrop_integrity_task

        verify_wedrop_integrity_task.apply_async(
            args=[proposal.pk, "1H"],
            countdown=3600,
        )
        verify_wedrop_integrity_task.apply_async(
            args=[proposal.pk, "24H"],
            countdown=86400,
        )
    except Exception:
        pass

    return {
        "dry_run": False,
        "proposal_id": proposal.pk,
        "external_id": listing.external_id,
        "payload": sanitized_payload,
        "media_plan": build_proposal_media_plan(proposal),
        "preflight_warnings": preflight_warnings,
        "patches_sent_today": patches_today,
        "published_at": now.isoformat(),
        "api_result": api_result,
    }
