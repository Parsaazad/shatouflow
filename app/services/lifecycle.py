from __future__ import annotations

from sqlalchemy.orm import Session

from ..core.rbac import ADMINS, MANAGERS
from ..domains import time_ledger
from ..models import ActivityLog, AuditLog, Employee, Notification, PauseLog, Task, TaskCollaborator, TaskComment, UserPresence
from ..serialize import to_dict
from ..timeutil import now_iso, seconds_since, utcnow
from .auth import FnError, require_employee

VALID_TRANSITIONS = {
    "start": {"To Do", "Paused", "Blocked", "Delayed"},
    "resume": {"Paused", "To Do"},
    "pause": {"In Progress", "To Do", "Blocked"},
    "finish": {"In Progress", "Paused", "Blocked", "To Do"},
    "block": {"To Do", "In Progress", "Paused"},
    "unblock": {"Blocked"},
    "queue": {"In Progress", "Paused", "Blocked"},
}

COLLAB_ROLES = {"contributor", "reviewer", "observer"}

# v6.5.1: a Done task can be moved to any other column (board drag, etc.).
REOPEN_ACTIONS = {"start", "resume", "pause", "block", "queue"}
REOPEN_TARGET = {"start": "In Progress", "resume": "In Progress", "pause": "Paused", "block": "Blocked", "queue": "To Do"}


def _reopen_done(db: Session, task: Task, actor: Employee, action: str):
    """Leave Done: clear completion state, keep all time entries/history, audit it.
    The task becomes a plain 'To Do' so the requested transition then runs normally
    (start opens a timer as usual; pause/block/queue do not)."""
    before = {"status": task.status, "finished_at": task.finished_at, "progress": task.progress,
              "calendar_duration": task.calendar_duration}
    task.status = "To Do"
    task.finished_at = ""
    task.calendar_duration = 0
    if (task.progress or 0) >= 100:
        task.progress = 0
    target = REOPEN_TARGET.get(action, "To Do")
    _log(db, task, actor, "task_reopened", f"بازگشایی وظیفه تکمیل‌شده ← {target}")
    _audit(db, task, actor, "task_reopened", f"بازگشایی وظیفه تکمیل‌شده ← {target}",
           before=before, after={"status": target, "finished_at": "", "progress": task.progress, "calendar_duration": 0})


def _log(db: Session, task: Task, actor: Employee, action: str, details: str = ""):
    db.add(ActivityLog(
        task_id=task.id, task_title=task.title, user_id=actor.id, user_name=actor.full_name,
        department=task.department or actor.department or "", action=action, details=details or "",
    ))


def _audit(db: Session, task: Task, actor: Employee, action: str, details: str = "", severity: str = "info", before=None, after=None):
    db.add(AuditLog(
        actor_id=actor.id, actor_name=actor.full_name, actor_role=actor.role,
        action=action, entity_type="Task", entity_id=task.id, entity_name=task.title,
        details=details or "", severity=severity,
        before_state=before or {}, after_state=after or {},
    ))


def _notify(db: Session, user_id: str, title: str, message: str, ntype: str, task_id: str, urgent: bool = False):
    if not user_id:
        return
    db.add(Notification(
        user_id=user_id, title=title, message=message, type=ntype,
        is_urgent=urgent, task_id=task_id, link=f"/tasks/{task_id}",
    ))


def _collaborator_ids(db: Session, task_id: str) -> set[str]:
    rows = db.query(TaskCollaborator).filter(TaskCollaborator.task_id == task_id, TaskCollaborator.status == "active").all()
    return {r.user_id for r in rows}


def can_view_task(db: Session, actor: Employee, task: Task) -> bool:
    if actor.role in {"admin", "super_admin", "viewer"}:
        return True
    if actor.role == "manager" and task.department and task.department == actor.department:
        return True
    if task.assigned_to_id == actor.id or task.creator_id == actor.id:
        return True
    return actor.id in _collaborator_ids(db, task.id)


def _can_act(db: Session, actor: Employee, task: Task) -> bool:
    if actor.role in ADMINS:
        return True
    if actor.role == "manager" and task.department and task.department == actor.department:
        return True
    if task.assigned_to_id == actor.id or task.creator_id == actor.id:
        return True
    collab = (
        db.query(TaskCollaborator)
        .filter(TaskCollaborator.task_id == task.id, TaskCollaborator.user_id == actor.id, TaskCollaborator.status == "active")
        .first()
    )
    return bool(collab and collab.role in {"contributor", "reviewer"})


def _history(task: Task, status: str, actor_id: str) -> list:
    hist = list(task.status_history or [])
    hist.append({"status": status, "timestamp": now_iso(), "user_id": actor_id})
    return hist


def _close_pause(db: Session, task_id: str):
    log = (
        db.query(PauseLog)
        .filter(PauseLog.task_id == task_id)
        .filter((PauseLog.ended_at == "") | (PauseLog.ended_at.is_(None)))
        .order_by(PauseLog.created_date.desc())
        .first()
    )
    if log and not log.ended_at:
        log.ended_at = now_iso()
        log.duration = seconds_since(log.started_at)


def _set_presence_task(db: Session, user_id: str, task: Task | None):
    if not user_id:
        return
    p = db.query(UserPresence).filter(UserPresence.user_id == user_id).first()
    if not p:
        return
    if task:
        p.current_task_id = task.id
        p.current_task_title = task.title
    else:
        p.current_task_id = ""
        p.current_task_title = ""


def _refresh_presence(db: Session, user_id: str):
    """v6.5: after a task stops, point presence at the user's most recently
    started task that is still running (or clear it if none)."""
    if not user_id:
        return
    db.flush()
    running = (
        db.query(Task)
        .filter(Task.assigned_to_id == user_id, Task.status == "In Progress")
        .all()
    )
    running = [t for t in running if t.status == "In Progress" and t.timer_started_at]
    running.sort(key=lambda t: t.timer_started_at or "", reverse=True)
    _set_presence_task(db, user_id, running[0] if running else None)


def _accrue_work(task: Task) -> float:
    elapsed = seconds_since(task.timer_started_at) if task.timer_started_at else 0
    return (task.actual_work_time or 0) + elapsed


def _accrue_pause(task: Task) -> float:
    elapsed = seconds_since(task.pause_started_at) if task.pause_started_at else 0
    return (task.pause_duration or 0) + elapsed


def _pause_running_others(db: Session, actor: Employee, task: Task, now: str):
    if not task.assigned_to_id:
        return
    running = db.query(Task).filter(Task.assigned_to_id == task.assigned_to_id, Task.status == "In Progress").all()
    at = utcnow()
    for other in running:
        if other.id == task.id:
            continue
        work_total = _accrue_work(other)
        time_ledger.close_open_for_task(db, other.id, ("work",), at=at)
        time_ledger.open_entry(db, task_id=other.id, employee_id=other.assigned_to_id, kind="pause", note="Other", at=at)
        other.status = "Paused"
        other.actual_work_time = work_total
        other.timer_started_at = ""
        other.pause_started_at = now
        other.pause_reasons = list(other.pause_reasons or []) + ["Other"]
        other.pause_count = (other.pause_count or 0) + 1
        other.status_history = _history(other, "Paused", actor.id)
        db.add(PauseLog(
            task_id=other.id, task_title=other.title, user_id=actor.id, user_name=actor.full_name,
            department=other.department or actor.department or "", reason="Other", started_at=now, duration=0,
        ))
        _log(db, other, actor, "task_paused", f"توقف خودکار به دلیل شروع «{task.title}»")


def handle_lifecycle(db: Session, body: dict, actor: Employee | None = None) -> dict:
    actor = actor or require_employee(db, body.get("employee_id"))
    task = db.get(Task, body.get("task_id"))
    if not task:
        raise FnError("وظیفه یافت نشد", 404)
    if not _can_act(db, actor, task):
        raise FnError("شما اجازه انجام این عملیات روی این وظیفه را ندارید", 403)

    action = body.get("action")
    now = now_iso()
    at = utcnow()

    reopened = False
    if task.status == "Done" and action in REOPEN_ACTIONS:
        _reopen_done(db, task, actor, action)
        reopened = True
        if action == "queue":
            task.status_history = _history(task, "To Do", actor.id)
            _refresh_presence(db, task.assigned_to_id)
            task.version = (task.version or 1) + 1
            db.flush()
            return {"status": "success", "task": to_dict(task)}

    if action in VALID_TRANSITIONS and task.status not in VALID_TRANSITIONS[action]:
        if action in {"start", "resume"} and task.status == "In Progress" and task.timer_started_at:
            return {"status": "success", "task": to_dict(task), "noop": True}
        if action == "finish" and task.status == "Done":
            return {"status": "success", "task": to_dict(task), "noop": True}
        if action == "pause" and task.status not in {"In Progress", "To Do"}:
            return {"status": "success", "task": to_dict(task), "noop": True}
        if action == "queue" and task.status == "To Do":
            return {"status": "success", "task": to_dict(task), "noop": True}
        raise FnError("گذار وضعیت نامعتبر است", 409)

    if action in {"start", "resume"}:
        if task.status == "Done":
            raise FnError("وظیفه تکمیل‌شده قابل شروع مجدد نیست", 400)
        if not task.assigned_to_id:
            task.assigned_to_id = actor.id
            task.assigned_to_name = actor.full_name
        # v6.5: concurrent work — other running tasks keep running
        # (previously _pause_running_others() auto-paused them).
        was_paused = task.status == "Paused"
        pause_total = _accrue_pause(task) if was_paused else (task.pause_duration or 0)
        time_ledger.close_open_for_task(db, task.id, ("pause", "block"), at=at)
        if task.assigned_to_id:
            time_ledger.open_entry(db, task_id=task.id, employee_id=task.assigned_to_id, kind="work", at=at)
        if was_paused:
            _close_pause(db, task.id)
        task.status = "In Progress"
        task.timer_started_at = now
        task.pause_started_at = ""
        task.started_at = task.started_at or now
        task.pause_duration = pause_total
        task.blocker_status = False
        task.status_history = _history(task, "In Progress", actor.id)
        _log(db, task, actor, "task_resumed" if was_paused else "task_started", "وظیفه از سر گرفته شد" if was_paused else "وظیفه شروع شد")
        _audit(db, task, actor, "task_resumed" if was_paused else "task_started")
        _set_presence_task(db, task.assigned_to_id, task)
        watchers = {task.creator_id, task.assigned_to_id} | _collaborator_ids(db, task.id)
        watchers.discard(actor.id)
        watchers.discard("")
        watchers.discard(None)
        if watchers:
            from ..engine import _ping_users
            _ping_users(watchers)

    elif action == "pause":
        reason = body.get("reason") or "Other"
        from_todo = task.status == "To Do"
        work_total = task.actual_work_time or 0
        if task.status == "Blocked":
            time_ledger.close_open_for_task(db, task.id, ("block",), at=at)
            task.blocker_status = False
        elif not from_todo:
            work_total = _accrue_work(task)
            time_ledger.close_open_for_task(db, task.id, ("work",), at=at)
            if task.assigned_to_id:
                time_ledger.open_entry(db, task_id=task.id, employee_id=task.assigned_to_id, kind="pause", note=reason, at=at)
        task.status = "Paused"
        task.actual_work_time = work_total
        task.timer_started_at = ""
        task.pause_started_at = now
        task.pause_reasons = list(task.pause_reasons or []) + [reason]
        task.pause_count = (task.pause_count or 0) + 1
        task.status_history = _history(task, "Paused", actor.id)
        db.add(PauseLog(
            task_id=task.id, task_title=task.title, user_id=actor.id, user_name=actor.full_name,
            department=task.department or actor.department or "", reason=reason, started_at=now, duration=0,
        ))
        _log(db, task, actor, "task_paused", f"توقف به دلیل: {reason}")
        _audit(db, task, actor, "task_paused", f"توقف به دلیل: {reason}")
        _refresh_presence(db, task.assigned_to_id)

    elif action == "queue":
        work_total = _accrue_work(task) if task.status == "In Progress" else (task.actual_work_time or 0)
        pause_total = _accrue_pause(task) if task.status == "Paused" else (task.pause_duration or 0)
        time_ledger.close_open_for_task(db, task.id, ("work", "pause", "block"), at=at)
        _close_pause(db, task.id)
        task.status = "To Do"
        task.actual_work_time = work_total
        task.pause_duration = pause_total
        task.timer_started_at = ""
        task.pause_started_at = ""
        task.blocker_status = False
        task.status_history = _history(task, "To Do", actor.id)
        _log(db, task, actor, "status_changed", "بازگشت به صف")
        _audit(db, task, actor, "task_queued", "بازگشت به صف")
        _refresh_presence(db, task.assigned_to_id)

    elif action == "finish":
        work_total = _accrue_work(task)
        pause_total = _accrue_pause(task)
        time_ledger.close_open_for_task(db, task.id, ("work", "pause", "block"), at=at)
        _close_pause(db, task.id)
        task.status = "Done"
        task.actual_work_time = work_total
        task.pause_duration = pause_total
        task.timer_started_at = ""
        task.pause_started_at = ""
        task.finished_at = now
        task.calendar_duration = seconds_since(task.started_at) if task.started_at else 0
        task.progress = 100
        task.status_history = _history(task, "Done", actor.id)
        _log(db, task, actor, "task_finished", "وظیفه تکمیل شد")
        _audit(db, task, actor, "task_finished", "تکمیل وظیفه")
        if task.creator_id and task.creator_id != actor.id:
            _notify(db, task.creator_id, "تکمیل وظیفه", f"{actor.full_name} وظیفه «{task.title}» را تکمیل کرد", "completion", task.id)
        _refresh_presence(db, task.assigned_to_id)

    elif action == "block":
        notes = body.get("notes") or ""
        work_total = _accrue_work(task)
        time_ledger.close_open_for_task(db, task.id, ("work", "pause"), at=at)
        if task.assigned_to_id:
            time_ledger.open_entry(db, task_id=task.id, employee_id=task.assigned_to_id, kind="block", note=notes, at=at)
        task.status = "Blocked"
        task.blocker_status = True
        task.blocker_notes = notes
        task.actual_work_time = work_total
        task.timer_started_at = ""
        task.status_history = _history(task, "Blocked", actor.id)
        _log(db, task, actor, "blocker_submitted", notes)
        _audit(db, task, actor, "task_blocked", notes, "warning")
        managers = db.query(Employee).filter(Employee.role.in_(["manager", "admin", "super_admin"]), Employee.is_active.is_(True)).all()
        for m in managers:
            if m.role == "manager" and task.department and m.department != task.department:
                continue
            _notify(db, m.id, "مسدودی جدید", f"{actor.full_name} یک مسدودی برای «{task.title}» ثبت کرد", "blocker", task.id, True)
        _refresh_presence(db, task.assigned_to_id)

    elif action == "unblock":
        time_ledger.close_open_for_task(db, task.id, ("block",), at=at)
        task.status = "To Do"
        task.blocker_status = False
        task.status_history = _history(task, "To Do", actor.id)
        _log(db, task, actor, "status_changed", "مسدودی برطرف شد")
        _audit(db, task, actor, "task_unblocked", "رفع مسدودی")

    elif action == "note":
        content = body.get("content")
        if not content:
            raise FnError("متن یادداشت خالی است", 400)
        comments = list(task.comments or [])
        comments.append({"user_id": actor.id, "user_name": actor.full_name, "content": content, "created_at": now})
        task.comments = comments
        db.add(TaskComment(task_id=task.id, author_id=actor.id, author_name=actor.full_name, content=content))
        from ..engine import _notify_discussion, _ping_users
        _ping_users(_notify_discussion(db, actor, task, [comments[-1]]))
        _log(db, task, actor, "note_added", content)
        _audit(db, task, actor, "note_added", "افزودن یادداشت")

    elif action == "priority":
        old = task.personal_priority or task.priority
        task.personal_priority = body.get("priority") or task.priority
        _log(db, task, actor, "priority_changed", f"اولویت تغییر به: {task.personal_priority}")
        _audit(db, task, actor, "task_priority_changed", f"تغییر اولویت از {old} به {task.personal_priority}", before={"priority": old}, after={"priority": task.personal_priority})

    elif action == "reassign":
        target_id = body.get("assigned_to_id")
        target = db.get(Employee, target_id) if target_id else None
        if not target:
            raise FnError("کاربر مقصد یافت نشد", 404)
        if actor.role not in MANAGERS and actor.id != task.creator_id:
            raise FnError("Forbidden", 403)
        work_total = _accrue_work(task)
        time_ledger.close_open_for_task(db, task.id, ("work", "pause"), at=at)
        if task.status == "In Progress":
            task.status = "To Do"
            task.timer_started_at = ""
            task.actual_work_time = work_total
        old_name = task.assigned_to_name
        task.assigned_to_id = target.id
        task.assigned_to_name = target.full_name
        _log(db, task, actor, "task_reassigned", f"از {old_name} به {target.full_name}")
        _audit(db, task, actor, "task_reassigned")
        _notify(db, target.id, "وظیفه جدید", f"وظیفه «{task.title}» به شما محول شد", "assignment", task.id)
        _refresh_presence(db, task.assigned_to_id)

    elif action == "quick_work":
        seconds = float(body.get("duration") or 0)
        if seconds <= 0:
            raise FnError("مدت کار کوتاه نامعتبر است", 400)
        started = at
        from datetime import timedelta
        ended = started
        started = ended - timedelta(seconds=seconds)
        time_ledger.add_closed_entry(
            db, task_id=task.id, employee_id=actor.id, kind="work", source="quick_work",
            note=body.get("title") or "کار کوتاه", started=started, ended=ended,
        )
        task.actual_work_time = (task.actual_work_time or 0) + seconds
        _log(db, task, actor, "quick_work", body.get("title") or "")

    else:
        raise FnError("عملیات نامعتبر است", 400)

    task.version = (task.version or 1) + 1
    db.flush()
    return {"status": "success", "task": to_dict(task)}
