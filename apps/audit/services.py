from __future__ import annotations

from typing import Any
from uuid import UUID

from apps.audit.models import AuditLog
from apps.core.middleware import get_current_request_ip


def record_audit_event(
    *,
    actor: Any,
    action: str,
    entity_type: str,
    entity_id: str | UUID = "",
    business_unit_id: UUID | None = None,
    before_data: dict[str, Any] | None = None,
    after_data: dict[str, Any] | None = None,
) -> AuditLog:
    user = actor if getattr(actor, "is_authenticated", False) else None
    ip = get_current_request_ip() or None
    return AuditLog.objects.create(
        actor=user,
        actor_role=getattr(user, "role", "") if user else "",
        business_unit_id=business_unit_id,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id else "",
        before_data=before_data,
        after_data=after_data,
        ip_address=ip,
    )
