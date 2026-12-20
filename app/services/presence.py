from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from ..core.rbac import ADMINS, MANAGERS
from ..models import ActivityInterval, Employee, Task, UserPresence
from ..timeutil import is_tehran_today, now_iso, parse_dt, tehran_today
from .auth import FnError, require_employee

STALE_MS = 90_000
IDLE_MS = 5 * 60 * 1000
OPEN_INTERVAL_CAP = 12 * 3600


def compute_real_status(last_heartbeat: str | None, stored: str | None = None) -> str:
    if stored == "hidden":
        return "hidden"
    dt = parse_dt(last_heartbeat)
    if not dt:
        return "offline"
    diff = (datetime.now(dt.tzinfo) - dt).total_seconds() * 1000
    if stored == "idle" or (diff >= STALE_MS and diff < IDLE_MS):
        return "idle"
    if diff < STALE_MS:
        return "active"
    return "offline"


def _close_open(db: Session, user_id: str, now: str, status: str) -> int:
    open_rows = (
        db.query(ActivityInterval)
        .filter(ActivityInterval.user_id == user_id)
        .filter((ActivityInterval.ended_at == "") | (ActivityInterval.ended_at.is_(None)))
        .all()
    )
    for iv in open_rows:
        iv.ended_at = now
        iv.status = status
    return len(open_rows)


def _open_interval(db: Session, user: Employee, now: str):
    db.add(ActivityInterval(
        user_id=user.id, user_name=user.full_name, department=user.department or "",
        started_at=now, status="active", timezone="Asia/Tehran",
    ))


def _team_employees(db: Session, emp: Employee) -> list[Employee]:
    if emp.role in ADMINS:
        return db.query(Employee).filter(Employee.is_active.is_(True)).all()
    if emp.role == "manager":
        return db.query(Employee).filter(
            Employee.is_active.is_(True),
            ((Employee.department == emp.department) | (Employee.manager_id == emp.id) | (Employee.id == emp.id)),
        ).all()
    return [emp]


def handle_presence(db: Session, body: dict, actor: Employee | None = None) -> dict:
    emp = actor or require_employee(db, body.get("employee_id"))
    action = body.get("action")
    now = now_iso()

    if action == "heartbeat":
        status = body.get("status") if body.get("status") in {"idle", "hidden", "offline", "active"} else "active"
        existing = db.query(UserPresence).filter(UserPresence.user_id == emp.id).first()
        if existing:
            prev = existing.status or "offline"
            if status == "active" and prev != "active":
                _close_open(db, emp.id, now, prev or "ended")
                _open_interval(db, emp, now)
            if status != "active" and prev == "active":
                _close_open(db, emp.id, now, status)
            existing.status = status
            existing.visibility = status
            existing.last_heartbeat_at = now
            existing.last_seen_at = now
            if status == "active":
                existing.last_meaningful_activity_at = now
        else:
            db.add(UserPresence(
                user_id=emp.id, user_name=emp.full_name, department=emp.department or "",
                status=status, visibility=status, last_heartbeat_at=now, last_seen_at=now,
                last_meaningful_activity_at=now if status == "active" else "", active_session_count=1,
            ))
            if status == "active":
                _open_interval(db, emp, now)
        db.flush()
        return {"ok": True, "status": status}

    if action == "endSession":
        existing = db.query(UserPresence).filter(UserPresence.user_id == emp.id).first()
        if existing:
            if existing.status == "active":
                _close_open(db, emp.id, now, "ended")
            existing.status = "offline"
            existing.visibility = "offline"
            existing.last_seen_at = now
        db.flush()
        return {"ok": True}

    if action == "getTeamPresence":
        if emp.role not in MANAGERS and emp.role != "viewer":
            raise FnError("Forbidden", 403)
        team = _team_employees(db, emp)
        team_ids = {e.id for e in team}
        emp_map = {e.id: e for e in team}
        all_presence = db.query(UserPresence).filter(UserPresence.user_id.in_(team_ids)).all()
        live_users = []
        active_today_ids = set()
        for p in all_presence:
            real = compute_real_status(p.last_heartbeat_at, p.status)
            person = emp_map.get(p.user_id)
            if real == "active" and person and person.is_active:
                live_users.append({
                    "user_id": p.user_id,
                    "user_name": p.user_name or person.full_name,
                    "department": p.department or person.department or "",
                    "status": "active",
                    "last_activity": p.last_meaningful_activity_at or p.last_heartbeat_at,
                    "current_task_id": p.current_task_id or "",
                    "current_task_title": p.current_task_title or "",
                })
            if real in {"idle", "hidden"} and person:
                active_today_ids.add(p.user_id)
            if (is_tehran_today(p.last_seen_at) or is_tehran_today(p.last_heartbeat_at)) and real != "active":
                if person and person.is_active:
                    active_today_ids.add(p.user_id)

        user_stats = {}
        intervals = db.query(ActivityInterval).filter(ActivityInterval.user_id.in_(team_ids)).all()
        for iv in intervals:
            if not is_tehran_today(iv.started_at):
                continue
            user_stats.setdefault(iv.user_id, {"duration": 0, "user_name": iv.user_name, "department": iv.department, "last_activity": None})
            start = parse_dt(iv.started_at)
            end = parse_dt(iv.ended_at) if iv.ended_at else datetime.now(timezone.utc)
            if start:
                seconds = max(0, (end - start).total_seconds())
                if not iv.ended_at:
                    seconds = min(seconds, OPEN_INTERVAL_CAP)
                user_stats[iv.user_id]["duration"] += seconds
                iv_end = iv.ended_at or iv.started_at
                prev = user_stats[iv.user_id]["last_activity"]
                if not prev or (parse_dt(iv_end) and parse_dt(iv_end) > parse_dt(prev)):
                    user_stats[iv.user_id]["last_activity"] = iv_end

        tasks = db.query(Task).filter(Task.assigned_to_id.in_(team_ids)).all()
        completed_by_user = {}
        in_progress_by_user = {}
        for t in tasks:
            if t.status == "Done" and is_tehran_today(t.finished_at) and t.assigned_to_id:
                completed_by_user.setdefault(t.assigned_to_id, []).append({"id": t.id, "title": t.title, "finished_at": t.finished_at})
            if t.status == "In Progress" and t.assigned_to_id:
                prev = in_progress_by_user.get(t.assigned_to_id)
                if not prev or (t.started_at or "") > (prev.started_at or ""):
                    in_progress_by_user[t.assigned_to_id] = t
        for lu in live_users:
            task = in_progress_by_user.get(lu["user_id"])
            if task:
                lu["current_task_id"] = task.id
                lu["current_task_title"] = task.title

        active_today = []
        for uid in active_today_ids:
            stats = user_stats.get(uid, {"duration": 0, "last_activity": None, "user_name": "", "department": ""})
            person = emp_map.get(uid)
            completed = completed_by_user.get(uid, [])
            if stats["duration"] > 0 or completed:
                active_today.append({
                    "user_id": uid,
                    "user_name": stats.get("user_name") or (person.full_name if person else ""),
                    "department": stats.get("department") or (person.department if person else ""),
                    "active_duration_seconds": int(stats["duration"]),
                    "completed_tasks": completed[:5],
                    "completed_task_count": len(completed),
                    "last_activity": stats.get("last_activity"),
                })
        active_today.sort(key=lambda x: x.get("last_activity") or "", reverse=True)
        return {"live": live_users, "active_today": active_today}

    raise FnError(f"Unknown action: {action}", 400)
