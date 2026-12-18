import json
from typing import Any
from sqlalchemy.orm import Session
from app.models import AuditLog


def record_audit(
    db: Session,
    *,
    actor_type: str,
    actor_id: str | int,
    action: str,
    target_type: str | None = None,
    target_id: str | int | None = None,
    detail: dict[str, Any] | str | None = None,
    ip_address: str | None = None,
) -> None:
    detail_str = json.dumps(detail, ensure_ascii=False) if isinstance(detail, dict) else detail
    db.add(
        AuditLog(
            actor_type=actor_type,
            actor_id=str(actor_id),
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id is not None else None,
            detail=detail_str,
            ip_address=ip_address,
        )
    )
    db.commit()
