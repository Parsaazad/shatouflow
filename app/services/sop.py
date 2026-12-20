"""Job SOP written by a full admin for one employee."""

from __future__ import annotations

import json

from sqlalchemy.orm import Session

from ..models import Employee
from ..timeutil import now_iso
from .auth import FnError

FULL_ADMINS = {"admin", "super_admin"}


def _items(raw: str | None) -> list[dict]:
    try:
        data = json.loads(raw or "[]")
    except Exception:
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def _score(value):
    if value is None or value == "":
        return None
    try:
        number = round(float(value), 2)
    except (TypeError, ValueError):
        raise FnError("نمره باید عدد باشد.", 400)
    if number < 0 or number > 100:
        raise FnError("نمره هر مورد باید بین ۰ و ۱۰۰ باشد.", 400)
    return number


def _average(items: list[dict]):
    scored = [item["score"] for item in items if isinstance(item.get("score"), (int, float))]
    if not scored:
        return None
    return round(sum(scored) / len(scored), 2)


def _payload(emp: Employee) -> dict:
    items = _items(emp.sop_items)
    return {
        "employee_id": emp.id,
        "full_name": emp.full_name,
        "job_title": emp.job_title or "",
        "department": emp.department or "",
        "overview": emp.sop_overview or "",
        "items": items,
        "average_score": _average(items),
        "updated_at": emp.sop_updated_at or "",
        "updated_by": emp.sop_updated_by or "",
    }


def _active_people(db: Session) -> list[Employee]:
    return (
        db.query(Employee)
        .filter(Employee.is_active.is_(True), Employee.status == "active")
        .order_by(Employee.full_name.asc())
        .all()
    )


def sop_home(db: Session, actor: Employee) -> dict:
    if actor.role in FULL_ADMINS:
        people = []
        for emp in _active_people(db):
            items = _items(emp.sop_items)
            people.append({
                "id": emp.id,
                "full_name": emp.full_name,
                "job_title": emp.job_title or "",
                "department": emp.department or "",
                "has_sop": bool((emp.sop_overview or "").strip() or items),
                "average_score": _average(items),
            })
        return {"can_edit": True, "people": people}
    return {"can_edit": False, "sop": _payload(actor)}


def sop_for(db: Session, actor: Employee, employee_id: str) -> dict:
    emp = db.get(Employee, employee_id)
    if not emp or not emp.is_active:
        raise FnError("کاربر یافت نشد", 404)
    if actor.role not in FULL_ADMINS and actor.id != emp.id:
        raise FnError("فقط رویه شغلی خودتان را می‌توانید ببینید.", 403)
    return {"can_edit": actor.role in FULL_ADMINS, "sop": _payload(emp)}


def save_sop(db: Session, actor: Employee, employee_id: str, body: dict) -> dict:
    if actor.role not in FULL_ADMINS:
        raise FnError("فقط مدیر با دسترسی کامل می‌تواند رویه شغلی را بنویسد.", 403)
    emp = db.get(Employee, employee_id)
    if not emp or not emp.is_active:
        raise FnError("کاربر یافت نشد", 404)
    overview = str(body.get("overview") or "").strip()
    if len(overview) > 20000:
        raise FnError("متن کلی رویه شغلی بیش از حد بلند است.", 400)
    clean = []
    for raw in body.get("items") or []:
        if not isinstance(raw, dict):
            continue
        title = str(raw.get("title") or "").strip()
        detail = str(raw.get("detail") or "").strip()
        if not title and not detail:
            continue
        if len(title) > 200 or len(detail) > 4000:
            raise FnError("یکی از موارد رویه شغلی بیش از حد بلند است.", 400)
        clean.append({"title": title or "مورد", "detail": detail, "score": _score(raw.get("score"))})
        if len(clean) > 80:
            raise FnError("بیش از ۸۰ مورد نمی‌توان ثبت کرد.", 400)
    emp.sop_overview = overview
    emp.sop_items = json.dumps(clean, ensure_ascii=False)
    emp.sop_updated_at = now_iso()
    emp.sop_updated_by = actor.full_name
    db.flush()
    return {"sop": _payload(emp)}
