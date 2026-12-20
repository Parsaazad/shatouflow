"""v6.8: supervisor ("section head") team view for the calendar and reports.

A plain user whose colleagues point at him through ``employees.manager_id``
(direct reports) can see, read-only, his own and only those direct reports'
tasks, completed tasks (by Tehran completion day) and daily work reports.
Nothing changes for anyone without direct reports, or for managers/admins.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..core.sessions import COOKIE_NAME, get_employee_by_token
from ..db import get_db
from ..models import DailyWorkReport, Employee, Task, TaskCollaborator
from ..timeutil import TEHRAN, parse_dt
from .auth import FnError
from .calendar_done import _MAX_DAYS, _day

router = APIRouter()

TEAM_SUBJECT = "__team__"


def supervised_employees(db: Session, actor: Employee | None) -> list[Employee]:
    """Active direct reports of a plain user (role 'user'); empty for everyone else."""
    if not actor or actor.role != "user":
        return []
    return (
        db.query(Employee)
        .filter(Employee.manager_id == actor.id, Employee.id != actor.id,
                Employee.is_active.is_(True), Employee.status == "active")
        .order_by(Employee.full_name.asc())
        .all()
    )


def supervised_ids(db: Session, actor: Employee | None) -> set[str]:
    return {e.id for e in supervised_employees(db, actor)}


def _actor(request: Request, db: Session) -> Employee:
    actor = get_employee_by_token(db, request.cookies.get(COOKIE_NAME))
    if not actor:
        raise FnError("Unauthorized", 401)
    return actor


def _members(db: Session, actor: Employee) -> list[dict]:
    team = supervised_employees(db, actor)
    if not team:
        return []
    return [{"id": actor.id, "name": actor.full_name or "", "self": True}] + [
        {"id": e.id, "name": e.full_name or "", "self": False} for e in team
    ]


@router.get("/api/v1/team/members")
def team_members(request: Request, db: Session = Depends(get_db)):
    actor = _actor(request, db)
    return {"members": _members(db, actor)}


@router.get("/api/v1/calendar/team")
def calendar_team(request: Request, start: str = Query(...), end: str = Query(...), db: Session = Depends(get_db)):
    actor = _actor(request, db)
    members = _members(db, actor)
    if not members:
        raise FnError("Forbidden", 403)
    d0, d1 = _day(start), _day(end)
    if d1 < d0 or (d1 - d0).days > _MAX_DAYS:
        raise FnError("بازهٔ تاریخ نامعتبر است", 400)
    ids = [m["id"] for m in members]
    lo = datetime.combine(d0, time.min, TEHRAN).astimezone(timezone.utc)
    hi = datetime.combine(d1 + timedelta(days=1), time.min, TEHRAN).astimezone(timezone.utc)
    wlo = (lo - timedelta(days=1)).date().isoformat()
    whi = (hi + timedelta(days=1)).date().isoformat()

    # Tasks assigned to a team member, placed by deadline or creation day (like the calendar).
    tasks = []
    for t in db.query(Task).filter(Task.assigned_to_id.in_(ids)).filter(or_(
        (Task.deadline >= wlo) & (Task.deadline < whi),
        (Task.created_date >= lo - timedelta(days=1)) & (Task.created_date < hi + timedelta(days=1)),
    )):
        tasks.append({
            "id": t.id, "title": t.title, "status": t.status, "deadline": t.deadline or "",
            "created_date": t.created_date.isoformat() if t.created_date else "",
            "assigned_to_id": t.assigned_to_id, "assigned_to_name": t.assigned_to_name or "",
            "creator_id": t.creator_id, "creator_name": t.creator_name or "",
        })

    # Completed tasks (assignee or active collaborator in the team), by Tehran completion day.
    collab_task_ids = [r.task_id for r in db.query(TaskCollaborator.task_id).filter(
        TaskCollaborator.user_id.in_(ids), TaskCollaborator.status == "active")]
    rows = []
    for task in db.query(Task).filter(
        Task.status == "Done", Task.finished_at != "",
        Task.finished_at >= wlo, Task.finished_at < whi,
        or_(Task.assigned_to_id.in_(ids), Task.id.in_(collab_task_ids or [""])),
    ):
        dt = parse_dt(task.finished_at)
        if dt and lo <= dt < hi:
            rows.append((task, dt))
    collabs: dict[str, list[dict]] = {}
    done_ids = [t.id for t, _ in rows]
    if done_ids:
        for c in db.query(TaskCollaborator).filter(TaskCollaborator.task_id.in_(done_ids), TaskCollaborator.status == "active"):
            collabs.setdefault(c.task_id, []).append({"id": c.user_id, "name": c.user_name or ""})
    done = []
    for task, dt in sorted(rows, key=lambda r: r[1], reverse=True):
        local = dt.astimezone(TEHRAN)
        people = [p for p in collabs.get(task.id, []) if p["id"] != task.assigned_to_id]
        done.append({
            "id": task.id, "title": task.title, "status": task.status, "department": task.department,
            "assigned_to_id": task.assigned_to_id, "assigned_to_name": task.assigned_to_name,
            "collaborators": people, "finished_at": task.finished_at,
            "done_day": local.date().isoformat(), "done_time": local.strftime("%H:%M"),
            "mine": "assignee" if task.assigned_to_id == actor.id else (
                "collaborator" if any(p["id"] == actor.id for p in people) else ""),
        })

    reports = [
        {"id": r.id, "user_id": r.user_id, "user_name": r.user_name or "",
         "report_date": r.report_date, "work_report_text": r.work_report_text or ""}
        for r in db.query(DailyWorkReport).filter(
            DailyWorkReport.user_id.in_(ids), DailyWorkReport.status != "archived",
            DailyWorkReport.report_date >= d0.isoformat(), DailyWorkReport.report_date <= d1.isoformat(),
        )
    ]
    return {"members": members, "tasks": tasks, "done": done, "reports": reports}
