"""Helper resiliente para gravação de eventos na Timeline de Auditoria (AuditEvent — Item 33)."""
from typing import Any

from apps.governance.models import (
    AuditEvent,
    AuditEventTypeChoices,
    AuditSeverityChoices,
)


def record_audit_event(
    listing: Any,
    event_type: str,
    summary: str,
    proposal: Any = None,
    actor: Any = None,
    severity: str = AuditSeverityChoices.INFO,
    metadata: dict[str, Any] | None = None,
) -> AuditEvent | None:
    """
    Registra um AuditEvent de forma resiliente (nunca interrompe o fluxo principal se houver falha).
    """
    try:
        if listing is None and proposal is not None:
            listing = getattr(proposal, "listing", None)
        if listing is None or getattr(listing, "pk", None) is None:
            return None

        safe_actor = (
            actor
            if actor is not None
            and getattr(actor, "is_authenticated", False)
            and getattr(actor, "pk", None) is not None
            else None
        )
        safe_proposal = (
            proposal
            if proposal is not None and getattr(proposal, "pk", None) is not None
            else None
        )

        valid_severities = {c for c, _ in AuditSeverityChoices.choices}
        safe_severity = (
            severity if severity in valid_severities else AuditSeverityChoices.INFO
        )

        valid_event_types = {c for c, _ in AuditEventTypeChoices.choices}
        safe_event_type = (
            event_type
            if event_type in valid_event_types
            else str(event_type or AuditEventTypeChoices.EDITED)[:32]
        )

        safe_meta = dict(metadata) if isinstance(metadata, dict) else {}

        return AuditEvent.objects.create(
            listing=listing,
            proposal=safe_proposal,
            actor=safe_actor,
            event_type=safe_event_type,
            severity=safe_severity,
            summary=str(summary or "")[:255],
            metadata_json=safe_meta,
        )
    except Exception:
        return None
