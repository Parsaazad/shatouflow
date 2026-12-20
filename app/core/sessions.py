from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta, timezone

from sqlalchemy.orm import Session

from ..config import settings
from ..models import AuthSession, Employee
from ..timeutil import utcnow


COOKIE_NAME = "shatouflow_session"


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def create_session(db: Session, employee: Employee, user_agent: str = "", ip: str = "") -> str:
    raw = secrets.token_urlsafe(32)
    db.add(AuthSession(
        employee_id=employee.id,
        token_hash=hash_token(raw),
        expires_at=utcnow() + timedelta(days=settings.session_days),
        user_agent=(user_agent or "")[:300],
        ip=(ip or "")[:80],
    ))
    db.flush()
    return raw


def _aware(dt):
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def get_employee_by_token(db: Session, raw: str | None) -> Employee | None:
    if not raw:
        return None
    row = (
        db.query(AuthSession)
        .filter(AuthSession.token_hash == hash_token(raw), AuthSession.revoked_at.is_(None))
        .first()
    )
    if not row or _aware(row.expires_at) < utcnow():
        return None
    emp = db.get(Employee, row.employee_id)
    if not emp or not emp.is_active or emp.status == "suspended":
        return None
    return emp


def revoke_session(db: Session, raw: str | None) -> None:
    if not raw:
        return
    row = db.query(AuthSession).filter(AuthSession.token_hash == hash_token(raw)).first()
    if row and row.revoked_at is None:
        row.revoked_at = utcnow()
        db.flush()


def revoke_employee_sessions(db: Session, employee_id: str) -> None:
    now = utcnow()
    rows = db.query(AuthSession).filter(AuthSession.employee_id == employee_id, AuthSession.revoked_at.is_(None)).all()
    for row in rows:
        row.revoked_at = now
    db.flush()
