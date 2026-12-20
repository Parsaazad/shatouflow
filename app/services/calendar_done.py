"""v6.7: completed tasks for the calendar, bucketed by Tehran-local completion day.

Read-only. Visibility: assignee + active collaborators always; managers also
their department; admins/viewers everything (same rules as can_view_task).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..core.rbac import has_permission
from ..core.sessions import COOKIE_NAME, get_employee_by_token
from ..db import get_db
from ..models import Task, TaskCollaborator
from ..timeutil import TEHRAN, parse_dt
from .auth import FnError

router = APIRouter()

_MAX_DAYS = 62


def _day(value: str) -> date:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError as exc:
        raise FnError("تاریخ نامعتبر است", 400) from exc


@router.get("/api/v1/calendar/done")
def calendar_done(request: Request, start: str = Query(...), end: str = Query(...), db: Session = Depends(get_db)):
    actor = get_employee_by_token(db, request.cookies.get(COOKIE_NAME))
    if not actor:
        raise FnError("Unauthorized", 401)
    d0, d1 = _day(start), _day(end)
    if d1 < d0 or (d1 - d0).days > _MAX_DAYS:
        raise FnError("بازهٔ تاریخ نامعتبر است", 400)
    lo = datetime.combine(d0, time.min, TEHRAN).astimezone(timezone.utc)
    hi = datetime.combine(d1 + timedelta(days=1), time.min, TEHRAN).astimezone(timezone.utc)

    q = db.query(Task).filter(
        Task.status == "Done",
        Task.finished_at != "",
        # ISO strings sort lexically; widen by a day and filter precisely below.
        Task.finished_at >= (lo - timedelta(days=1)).date().isoformat(),
        Task.finished_at < (hi + timedelta(days=1)).date().isoformat(),
    )
    see_all = actor.role in {"admin", "super_admin", "viewer"} or has_permission(actor, "task:view_all")
    if not see_all:
        my_collab = [r.task_id for r in db.query(TaskCollaborator.task_id).filter(
            TaskCollaborator.user_id == actor.id, TaskCollaborator.status == "active")]
        conds = [Task.assigned_to_id == actor.id, Task.id.in_(my_collab or [""])]
        if actor.role == "manager":
            if actor.department:
                conds.append(Task.department == actor.department)
            else:
                conds = None  # managers without a department already see every task
        if conds is not None:
            q = q.filter(or_(*conds))

    rows = []
    for task in q.all():
        dt = parse_dt(task.finished_at)
        if not dt or not (lo <= dt < hi):
            continue
        rows.append((task, dt))
    ids = [t.id for t, _ in rows]
    collabs: dict[str, list[dict]] = {}
    if ids:
        for c in db.query(TaskCollaborator).filter(TaskCollaborator.task_id.in_(ids), TaskCollaborator.status == "active"):
            collabs.setdefault(c.task_id, []).append({"id": c.user_id, "name": c.user_name or ""})

    items = []
    for task, dt in sorted(rows, key=lambda r: r[1], reverse=True):
        local = dt.astimezone(TEHRAN)
        people = [p for p in collabs.get(task.id, []) if p["id"] != task.assigned_to_id]
        mine = "assignee" if task.assigned_to_id == actor.id else (
            "collaborator" if any(p["id"] == actor.id for p in people) else "")
        items.append({
            "id": task.id,
            "title": task.title,
            "status": task.status,
            "department": task.department,
            "assigned_to_id": task.assigned_to_id,
            "assigned_to_name": task.assigned_to_name,
            "collaborators": people,
            "finished_at": task.finished_at,
            "done_day": local.date().isoformat(),
            "done_time": local.strftime("%H:%M"),
            "mine": mine,
        })
    return {"items": items}
