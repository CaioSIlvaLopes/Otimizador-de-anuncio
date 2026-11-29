"""Serviço Guardião WeDrop Pós-Patch: verifica integridade de SKU, variações, preço e estoque (Item 33)."""
from typing import Any

from apps.catalog.models import (
    Listing,
    ListingSnapshot,
    OptimizationProposal,
    WeDropCheckpointChoices,
    WeDropCheckStatusChoices,
    WeDropIntegrityCheck,
)
from apps.governance.models import AuditEventTypeChoices, AuditSeverityChoices
from apps.governance.services.audit import record_audit_event
from apps.marketplaces.factory import get_adapter_for_account


def _extract_attr_sku(item_payload: dict[str, Any]) -> str:
    """Extrai o valor do atributo SELLER_SKU de um dicionário de item ou variação."""
    attributes = item_payload.get("attributes")
    if not isinstance(attributes, list):
        return ""
    for attr in attributes:
        if not isinstance(attr, dict):
            continue
        attr_id = str(attr.get("id") or "").strip().upper()
        if attr_id == "SELLER_SKU":
            val = attr.get("value_name") or attr.get("value_id")
            if val is not None and str(val).strip():
                return str(val).strip()
    return ""


def _extract_variations_signature(
    item_payload: dict[str, Any],
) -> list[dict[str, str]]:
    """Extrai assinatura estrutural (id + sku) das variações do anúncio para comparação."""
    variations = item_payload.get("variations")
    if not isinstance(variations, list):
        return []
    signature: list[dict[str, str]] = []
    for idx, var in enumerate(variations):
        if not isinstance(var, dict):
            continue
        var_id = str(var.get("id") or f"idx_{idx}").strip()
        var_custom = str(var.get("seller_custom_field") or "").strip()
        var_attr_sku = _extract_attr_sku(var)
        signature.append(
            {
                "id": var_id,
                "seller_custom_field": var_custom,
                "seller_sku": var_attr_sku,
                "effective_sku": var_custom or var_attr_sku,
            }
        )
    return signature


def _fetch_live_item_from_adapter(
    adapter: Any,
    external_id: str,
) -> dict[str, Any]:
    """Consulta os detalhes atuais do anúncio no adapter via get_listing_details (com fallback para get_item_details)."""
    if hasattr(adapter, "get_listing_details") and callable(adapter.get_listing_details):
        res = adapter.get_listing_details(external_id)
        if isinstance(res, dict):
            return res
    if hasattr(adapter, "get_item_details") and callable(adapter.get_item_details):
        res = adapter.get_item_details(external_id)
        if isinstance(res, dict):
            return res
    return {}


def verify_wedrop_integrity(
    listing: Listing,
    proposal: OptimizationProposal | None = None,
    checkpoint: str = WeDropCheckpointChoices.MANUAL,
    adapter: Any = None,
    actor: Any = None,
) -> WeDropIntegrityCheck:
    """
    Compara os campos vitais da sincronização WeDrop entre o ListingSnapshot baseline e o anúncio ao vivo:
    - Detecta divergência crítica (DRIFT_DETECTED) se SELLER_SKU / seller_custom_field mudar ou sumir,
      se houver mudança estrutural em variations, ou se price for zerado/nulo ou available_quantity negativo/nulo.
    - Registra mudanças normais de estoque ou preço positivo como telemetria informativa ('Sincronização WeDrop ativa')
      mantendo status='OK'.
    """
    valid_checkpoints = {c for c, _ in WeDropCheckpointChoices.choices}
    safe_checkpoint = (
        checkpoint
        if checkpoint in valid_checkpoints
        else WeDropCheckpointChoices.MANUAL
    )

    baseline: ListingSnapshot | None = (
        proposal.baseline_snapshot
        if proposal is not None and getattr(proposal, "baseline_snapshot_id", None)
        else None
    )
    if baseline is None:
        baseline = (
            listing.snapshots.filter(is_baseline=True).order_by("captured_at").first()
            or listing.snapshots.order_by("captured_at").first()
        )

    baseline_raw: dict[str, Any] = (
        dict(baseline.raw_item_json)
        if baseline is not None and isinstance(baseline.raw_item_json, dict)
        else {}
    )

    try:
        active_adapter = adapter or get_adapter_for_account(listing.account)
        live_data = _fetch_live_item_from_adapter(active_adapter, listing.external_id)
    except Exception as exc:
        # Fallback amigável apenas para conta Sandbox local sem token real configurado
        if (
            adapter is None
            and not listing.account.encrypted_access_token
            and listing.account.seller_id == "LOCAL_SANDBOX_SELLER"
            and baseline_raw
        ):
            live_data = dict(baseline_raw)
        else:
            check = WeDropIntegrityCheck.objects.create(
                listing=listing,
                proposal=proposal,
                checkpoint=safe_checkpoint,
                status=WeDropCheckStatusChoices.ERROR,
                diff_json={"error": str(exc)},
                notes=f"Falha ao consultar anúncio {listing.external_id} no marketplace: {exc}",
            )
            record_audit_event(
                listing=listing,
                proposal=proposal,
                actor=actor,
                event_type=AuditEventTypeChoices.WEDROP_CHECK_ALERT,
                severity=AuditSeverityChoices.WARNING,
                summary=(
                    f"Guardião WeDrop [{safe_checkpoint}]: erro ao consultar anúncio "
                    f"{listing.external_id} ({exc})."
                ),
                metadata={
                    "check_id": check.pk,
                    "checkpoint": safe_checkpoint,
                    "status": check.status,
                },
            )
            return check

    if not isinstance(live_data, dict):
        live_data = {}

    critical_drifts: dict[str, Any] = {}
    telemetry: dict[str, Any] = {}
    drift_reasons: list[str] = []

    # 1. Verificação de seller_custom_field e SELLER_SKU
    base_custom_field = str(baseline_raw.get("seller_custom_field") or "").strip()
    live_custom_field = str(live_data.get("seller_custom_field") or "").strip()

    base_attr_sku = _extract_attr_sku(baseline_raw)
    live_attr_sku = _extract_attr_sku(live_data)

    base_effective_sku = (
        base_custom_field or base_attr_sku or str(listing.sku_readonly or "").strip()
    )
    live_effective_sku = live_custom_field or live_attr_sku

    if base_custom_field and live_custom_field != base_custom_field:
        critical_drifts["seller_custom_field"] = {
            "baseline": base_custom_field,
            "live": live_custom_field,
        }
        drift_reasons.append(
            f"seller_custom_field alterado/removido ('{base_custom_field}' -> '{live_custom_field or 'VAZIO'}')"
        )

    if base_attr_sku and live_attr_sku != base_attr_sku:
        critical_drifts["SELLER_SKU"] = {
            "baseline": base_attr_sku,
            "live": live_attr_sku,
        }
        drift_reasons.append(
            f"Atributo SELLER_SKU alterado/removido ('{base_attr_sku}' -> '{live_attr_sku or 'VAZIO'}')"
        )

    if (
        not critical_drifts.get("seller_custom_field")
        and not critical_drifts.get("SELLER_SKU")
        and base_effective_sku
        and live_effective_sku != base_effective_sku
    ):
        critical_drifts["effective_sku"] = {
            "baseline": base_effective_sku,
            "live": live_effective_sku,
        }
        drift_reasons.append(
            f"SKU WeDrop divergente ('{base_effective_sku}' -> '{live_effective_sku or 'VAZIO'}')"
        )

    # 2. Verificação estrutural de variations (quantidade, IDs e SKUs das variações)
    base_has_vars = "variations" in baseline_raw
    live_has_vars = "variations" in live_data
    base_vars_sig = _extract_variations_signature(baseline_raw)
    live_vars_sig = _extract_variations_signature(live_data)

    if (base_has_vars or live_has_vars) and base_vars_sig != live_vars_sig:
        # Se o baseline tinha variações (ou se a lista estrutural mudou), acusa divergência
        if base_vars_sig or live_vars_sig:
            critical_drifts["variations"] = {
                "baseline_count": len(base_vars_sig),
                "live_count": len(live_vars_sig),
                "baseline": base_vars_sig,
                "live": live_vars_sig,
            }
            drift_reasons.append(
                f"Mudança estrutural em variations (baseline={len(base_vars_sig)}, ao vivo={len(live_vars_sig)})"
            )

    # 3. Verificação de price e available_quantity (crítico vs sincronização normal WeDrop)
    base_price = baseline_raw.get("price")
    live_price = live_data.get("price")
    if base_price is not None or "price" in live_data:
        try:
            live_price_num = float(live_price) if live_price is not None else None
        except (TypeError, ValueError):
            live_price_num = None

        if live_price_num is None or live_price_num <= 0:
            critical_drifts["price"] = {
                "baseline": base_price,
                "live": live_price,
            }
            drift_reasons.append(
                f"Preço inválido/zerado detectado ao vivo (baseline={base_price}, ao vivo={live_price})"
            )
        elif base_price is not None:
            try:
                base_price_num = float(base_price)
            except (TypeError, ValueError):
                base_price_num = live_price_num
            if round(base_price_num, 2) != round(live_price_num, 2):
                telemetry["price"] = {
                    "baseline": base_price_num,
                    "live": live_price_num,
                    "note": "Sincronização WeDrop ativa",
                }

    base_qty = baseline_raw.get("available_quantity")
    live_qty = live_data.get("available_quantity")
    if base_qty is not None or "available_quantity" in live_data:
        try:
            live_qty_num = int(live_qty) if live_qty is not None else None
        except (TypeError, ValueError):
            live_qty_num = None

        if live_qty_num is None or live_qty_num < 0:
            critical_drifts["available_quantity"] = {
                "baseline": base_qty,
                "live": live_qty,
            }
            drift_reasons.append(
                f"Estoque nulo/negativo detectado ao vivo (baseline={base_qty}, ao vivo={live_qty})"
            )
        elif base_qty is not None:
            try:
                base_qty_num = int(base_qty)
            except (TypeError, ValueError):
                base_qty_num = live_qty_num
            if base_qty_num != live_qty_num:
                telemetry["available_quantity"] = {
                    "baseline": base_qty_num,
                    "live": live_qty_num,
                    "note": "Sincronização WeDrop ativa",
                }

    diff_payload: dict[str, Any] = {
        "baseline_sku": base_effective_sku,
        "live_sku": live_effective_sku,
        "critical_drifts": critical_drifts,
        "telemetry": telemetry,
    }

    if critical_drifts:
        status = WeDropCheckStatusChoices.DRIFT_DETECTED
        notes = "Divergência crítica detectada pelo Guardião WeDrop: " + "; ".join(
            drift_reasons
        )
    else:
        status = WeDropCheckStatusChoices.OK
        if telemetry:
            changed_fields = ", ".join(sorted(telemetry.keys()))
            notes = (
                f"Vínculo WeDrop íntegro (SKU '{live_effective_sku or base_effective_sku}'). "
                f"Sincronização WeDrop ativa ({changed_fields} atualizado normalmente pelo ERP/Hub)."
            )
        else:
            notes = (
                f"Vínculo WeDrop 100% íntegro (SKU '{live_effective_sku or base_effective_sku}' "
                "e estrutura preservados)."
            )

    check = WeDropIntegrityCheck.objects.create(
        listing=listing,
        proposal=proposal,
        checkpoint=safe_checkpoint,
        status=status,
        diff_json=diff_payload,
        notes=notes,
    )

    if status == WeDropCheckStatusChoices.DRIFT_DETECTED:
        record_audit_event(
            listing=listing,
            proposal=proposal,
            actor=actor,
            event_type=AuditEventTypeChoices.WEDROP_CHECK_ALERT,
            severity=AuditSeverityChoices.CRITICAL,
            summary=f"Guardião WeDrop [{safe_checkpoint}]: {notes}"[:255],
            metadata={
                "check_id": check.pk,
                "checkpoint": safe_checkpoint,
                "status": status,
                "critical_drifts": critical_drifts,
            },
        )
    else:
        record_audit_event(
            listing=listing,
            proposal=proposal,
            actor=actor,
            event_type=AuditEventTypeChoices.WEDROP_CHECK_OK,
            severity=AuditSeverityChoices.INFO,
            summary=f"Guardião WeDrop [{safe_checkpoint}]: {notes}"[:255],
            metadata={
                "check_id": check.pk,
                "checkpoint": safe_checkpoint,
                "status": status,
                "telemetry": telemetry,
            },
        )

    return check
