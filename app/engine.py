from __future__ import annotations

from sqlalchemy import and_, asc, desc, inspect, or_
from sqlalchemy.orm import Query, Session

from .core.rbac import ADMINS, MANAGERS, has_permission
from .models import (
    ENTITY_MODELS,
    AuditLog,
    Conversation,
    DailyWorkReport,
    Employee,
    Folder,
    Message,
    Notification,
    Task,
    TaskCollaborator,
    TaskComment,
    TaskFile,
)
from .serialize import to_dict
from .services.auth import FnError
from .services.lifecycle import can_view_task
from .services.report_text import to_plain_report
from .timeutil import utcnow

READ_ONLY = {"AuditLog", "TimeEntry"}
SENSITIVE_WRITE_BLOCK = {"password", "reset_code", "reset_code_expires_at", "failed_login_count", "locked_until"}

WRITE_ALLOW = {
    "Task": {
        "title", "description", "assigned_to_id", "assigned_to_name", "department", "task_type",
        "priority", "personal_priority", "deadline", "estimated_time", "folder_id", "tags",
        "attachments", "voice_notes", "progress", "google_event_id", "seen_at", "seen_by_name",
        "creator_id", "creator_name", "comments",
    },
    "Folder": {"name", "color", "icon", "sort_order", "is_shared", "creator_id", "creator_name"},
    "Notification": {"read"},
    "TaskCollaborator": {"task_id", "task_title", "user_id", "user_name", "role", "note", "added_by", "added_by_name", "status"},
    "TaskStage": {"task_id", "title", "notes", "order_index", "status", "planned_date", "completed_at", "created_by_id", "created_by_name"},
    "TaskReadState": {"task_id", "user_id", "last_read_at"},
    "TaskFile": {"task_id", "task_title", "uploaded_by", "uploaded_by_name", "file_url", "filename", "mime_type", "file_size", "stored_name"},
    "TaskTemplate": {"title", "description", "task_type", "department", "priority", "estimated_time", "tags", "icon", "category"},
    "DailyWorkReport": {"work_report_text"},
    "QuickWork": {"task_id", "task_title", "title", "description", "work_type", "for_whom", "started_at", "ended_at", "duration", "user_id", "user_name", "department"},
    "UserPresence": {"status", "visibility", "last_heartbeat_at", "last_seen_at", "current_task_id", "current_task_title"},
    "TaskComment": {"task_id", "content"},
}


def _column(model, name: str):
    if name in ("created_date", "updated_date", "created_at", "updated_at"):
        return getattr(model, "created_date" if "created" in name else "updated_date", None)
    if name == "metadata":
        return getattr(model, "metadata_json", None)
    return getattr(model, name, None)


def apply_query(query, model, filters: dict | None):
    if not filters:
        return query
    clauses = []
    for key, value in filters.items():
        col = _column(model, key)
        if col is None:
            continue
        if isinstance(value, dict):
            if "$in" in value:
                clauses.append(col.in_(value["$in"]))
            elif "$ne" in value:
                clauses.append(col != value["$ne"])
            elif "$gt" in value:
                clauses.append(col > value["$gt"])
            elif "$gte" in value:
                clauses.append(col >= value["$gte"])
            elif "$lt" in value:
                clauses.append(col < value["$lt"])
            elif "$lte" in value:
                clauses.append(col <= value["$lte"])
            elif "$contains" in value:
                clauses.append(col.contains(value["$contains"]))
        elif value is None or value == "":
            clauses.append(or_(col.is_(None), col == "", col == None))  # noqa: E711
        else:
            clauses.append(col == value)
    if clauses:
        query = query.filter(and_(*clauses))
    return query


def apply_sort(query, model, sort: str | None):
    if not sort:
        sort = "-created_date"
    descending = sort.startswith("-")
    field = sort[1:] if descending else sort
    col = _column(model, field) or getattr(model, "created_date", None)
    if col is None:
        return query
    return query.order_by(desc(col) if descending else asc(col))


def scope_query(db: Session, actor: Employee, name: str, query: Query) -> Query:
    model = ENTITY_MODELS[name]
    if name == "Employee":
        if actor.role in {"super_admin", "admin", "viewer"} or has_permission(actor, "employee:view_all"):
            return query
        if actor.role == "manager":
            return query.filter(or_(model.manager_id == actor.id, model.id == actor.id, model.department == actor.department))
        return query.filter(model.id == actor.id)
    if name == "Task":
        if actor.role in {"admin", "super_admin", "viewer"} or has_permission(actor, "task:view_all"):
            return query
        collab_ids = [r.task_id for r in db.query(TaskCollaborator.task_id).filter(TaskCollaborator.user_id == actor.id, TaskCollaborator.status == "active")]
        if actor.role == "manager":
            return query.filter(or_(
                model.department == actor.department,
                model.assigned_to_id == actor.id,
                model.creator_id == actor.id,
                model.id.in_(collab_ids or [""]),
            ))
        return query.filter(or_(model.assigned_to_id == actor.id, model.creator_id == actor.id, model.id.in_(collab_ids or [""])))
    if name in {"Notification", "Conversation", "DailyWorkReport", "UserPresence", "ActivityInterval", "DailyActivitySummary"}:
        user_col = getattr(model, "user_id", None)
        if actor.role in ADMINS:
            return query
        if actor.role == "manager" and name in {"DailyWorkReport", "UserPresence"}:
            team_ids = [e.id for e in db.query(Employee).filter(or_(Employee.manager_id == actor.id, Employee.department == actor.department)).all()]
            team_ids.append(actor.id)
            return query.filter(user_col.in_(team_ids))
        return query.filter(user_col == actor.id)
    if name == "AuditLog":
        if actor.role not in ADMINS and not has_permission(actor, "audit:view"):
            raise FnError("Forbidden", 403)
        return query
    if name == "Message":
        conv_ids = [c.id for c in db.query(Conversation).filter(Conversation.user_id == actor.id).all()]
        return query.filter(model.conversation_id.in_(conv_ids or [""]))
    if name == "Folder":
        if actor.role in LEADERS_SAFE():
            return query
        return query.filter(or_(model.creator_id == actor.id, model.is_shared.is_(True)))
    if name in {"GeneratedReport"}:
        if actor.role in MANAGERS:
            return query
        return query.filter(model.creator_id == actor.id)
    if name == "TimeEntry":
        if actor.role in ADMINS:
            return query
        if actor.role == "manager":
            return query.filter(or_(model.employee_id == actor.id))
        return query.filter(model.employee_id == actor.id)
    return query


def LEADERS_SAFE():
    return {"manager", "admin", "super_admin", "viewer"}


def can_write(db: Session, actor: Employee, name: str, row=None) -> bool:
    if name in READ_ONLY:
        return False
    if actor.role == "viewer" and name not in {"TaskReadState"}:
        return False
    if name == "Employee":
        if row is None:
            return actor.role in MANAGERS
        return row.id == actor.id or actor.role in MANAGERS
    if name == "Task":
        if row is None:
            return True
        return can_view_task(db, actor, row) and actor.role != "viewer"
    if name == "Notification":
        return row is None or row.user_id == actor.id or actor.role in ADMINS
    if name in {"Conversation", "DailyWorkReport"}:
        return row is None or row.user_id == actor.id or actor.role in ADMINS
    if name == "AuditLog":
        return False
    return True


def _assign(row, data: dict, name: str):
    mapper = inspect(row).mapper
    cols = {c.key for c in mapper.column_attrs}
    allowed = WRITE_ALLOW.get(name)
    for key, value in data.items():
        attr = "metadata_json" if key == "metadata" else key
        if attr in SENSITIVE_WRITE_BLOCK:
            continue
        if allowed is not None and attr not in allowed and attr != "id":
            continue
        if attr in cols:
            if name == "DailyWorkReport" and attr == "work_report_text":
                value = to_plain_report(value)
            setattr(row, attr, value)
    if hasattr(row, "updated_date"):
        row.updated_date = utcnow()
    if hasattr(row, "version"):
        row.version = (row.version or 1) + 1


def entity_list(db: Session, name: str, actor: Employee, sort: str | None = None, limit: int | None = None, query: dict | None = None):
    model = ENTITY_MODELS[name]
    q = scope_query(db, actor, name, db.query(model))
    q = apply_query(q, model, query)
    q = apply_sort(q, model, sort)
    cap = min(int(limit or 500), 2000)
    rows = q.limit(cap).all()
    hide = name == "Employee"
    return [to_dict(r, hide_sensitive=hide) for r in rows]


def entity_get(db: Session, name: str, actor: Employee, ident: str):
    model = ENTITY_MODELS[name]
    row = db.get(model, ident)
    if not row:
        return None
    if name == "Task" and not can_view_task(db, actor, row):
        raise FnError("Forbidden", 403)
    if name == "Conversation" and row.user_id != actor.id and actor.role not in ADMINS:
        raise FnError("Forbidden", 403)
    if name == "Employee" and row.id != actor.id and actor.role not in {*MANAGERS, "viewer"}:
        raise FnError("Forbidden", 403)
    return to_dict(row, hide_sensitive=name == "Employee")


# v6.5: the task form sends null for an empty deadline (and some optional text
# fields); those columns are NOT NULL, so the save failed with a 500 — this is
# why tasks without a deadline (most in-progress / done ones) could not be edited.
_TASK_NOT_NULL_TEXT = ("deadline", "description", "task_type", "department", "assigned_to_name", "creator_name", "personal_priority")


def _normalize_task_nulls(payload: dict) -> None:
    for key in _TASK_NOT_NULL_TEXT:
        if key in payload and payload[key] is None:
            payload[key] = ""
    if "estimated_time" in payload and payload["estimated_time"] in (None, ""):
        payload["estimated_time"] = 0


def entity_create(db: Session, name: str, actor: Employee, data: dict):
    if not can_write(db, actor, name, None):
        raise FnError("Forbidden", 403)
    if name == "AuditLog":
        raise FnError("Forbidden", 403)
    model = ENTITY_MODELS[name]
    row = model()
    payload = dict(data or {})
    if name == "Task":
        _normalize_task_nulls(payload)
        payload.setdefault("creator_id", actor.id)
        payload.setdefault("creator_name", actor.full_name)
        assignee_id = payload.get("assigned_to_id") or actor.id
        assignee = db.get(Employee, assignee_id) if assignee_id else None
        if not assignee or not assignee.is_active or assignee.status != "active":
            assignee = actor
        payload["assigned_to_id"] = assignee.id
        payload["assigned_to_name"] = assignee.full_name
        if payload.get("status") not in {None, "", "To Do"}:
            payload["status"] = "To Do"
    if name == "Folder":
        payload.setdefault("creator_id", actor.id)
        payload.setdefault("creator_name", actor.full_name)
    if name == "Notification":
        payload["user_id"] = actor.id
    if name == "TaskComment":
        payload["author_id"] = actor.id
        payload["author_name"] = actor.full_name
    if name == "TaskCollaborator":
        payload.setdefault("added_by", actor.id)
        payload.setdefault("added_by_name", actor.full_name)
        payload.setdefault("status", "active")
    _assign(row, {k: v for k, v in payload.items() if k != "id"}, name)
    db.add(row)
    db.flush()
    if name == "Task" and row.assigned_to_id and row.assigned_to_id != actor.id:
        db.add(Notification(
            user_id=row.assigned_to_id,
            title="وظیفه جدید",
            message=f"{actor.full_name} وظیفه «{row.title}» را به شما محول کرد",
            type="assignment",
            is_urgent=row.priority in {"Urgent", "Critical"},
            task_id=row.id,
            link=f"/tasks/{row.id}",
        ))
    if name == "TaskCollaborator" and row.user_id and row.user_id != actor.id and (row.status or "active") == "active":
        title = row.task_title or ""
        if not title and row.task_id:
            task = db.get(Task, row.task_id)
            title = task.title if task else ""
        db.add(Notification(
            user_id=row.user_id,
            title="همکاری در وظیفه",
            message=f"{actor.full_name} شما را همکار وظیفه «{title}» کرد",
            type="assignment",
            task_id=row.task_id,
            link=f"/tasks/{row.task_id}",
        ))
        _ping_users({row.user_id})
    if name == "Task" and row.assigned_to_id == actor.id:
        from .services.jobs import remind_task_defined_today
        remind_task_defined_today(db, row)
    return to_dict(row, hide_sensitive=name == "Employee")


def _discussion_targets(db: Session, task, actor_id: str) -> set[str]:
    ids: set[str] = set()
    if task.assigned_to_id:
        ids.add(task.assigned_to_id)
    if task.creator_id:
        ids.add(task.creator_id)
    for row in db.query(TaskCollaborator).filter(
        TaskCollaborator.task_id == task.id, TaskCollaborator.status == "active"
    ).all():
        if row.user_id:
            ids.add(row.user_id)
    for item in task.comments or []:
        if isinstance(item, dict) and item.get("user_id"):
            ids.add(item["user_id"])
    ids.discard(actor_id)
    ids.discard("")
    ids.discard(None)
    return ids


def _comment_identity(item: dict) -> tuple:
    return (
        str(item.get("user_id") or ""),
        str(item.get("content") or ""),
        str(item.get("created_at") or ""),
        bool(item.get("is_reaction")),
        bool(item.get("is_quick_reply")),
        bool(item.get("is_question")),
    )


def _added_comments(old: list, new: list) -> list:
    pool = [_comment_identity(item) for item in old if isinstance(item, dict)]
    added = []
    for item in new:
        if not isinstance(item, dict):
            continue
        key = _comment_identity(item)
        if key in pool:
            pool.remove(key)
        else:
            added.append(item)
    return added


def _notify_discussion(db: Session, actor, task, added: list) -> set[str]:
    targets = _discussion_targets(db, task, actor.id)
    pinged: set[str] = set()
    for comment in added:
        if not isinstance(comment, dict):
            continue
        content = str(comment.get("content") or "")[:120]
        is_reaction = bool(comment.get("is_reaction"))
        is_quick = bool(comment.get("is_quick_reply"))
        is_question = bool(comment.get("is_question"))
        if is_reaction:
            title = "واکنش جدید روی وظیفه"
            message = f"{actor.full_name} روی وظیفه «{task.title}» واکنش {content} گذاشت"
            link = f"/tasks/{task.id}"
            urgent = False
        elif is_quick:
            title = "پاسخ کوتاه در وظیفه"
            message = f"{actor.full_name} در وظیفه «{task.title}» نوشت: {content}"
            link = f"/tasks/{task.id}"
            urgent = False
        else:
            title = "سؤال جدید درباره وظیفه" if is_question else "پیام جدید در گفت‌وگوی وظیفه"
            message = f"{actor.full_name} در وظیفه «{task.title}» نوشت: {content}"
            link = f"/tasks/{task.id}/discussion"
            urgent = is_question
        for uid in targets:
            db.add(Notification(
                user_id=uid,
                title=title,
                message=message,
                type="mention",
                is_urgent=urgent,
                task_id=task.id,
                link=link,
            ))
            pinged.add(uid)
    return pinged


def _ping_users(user_ids: set[str]) -> None:
    if not user_ids:
        return
    try:
        from .main import _schedule_coro
        from .realtime import hub
        for uid in user_ids:
            _schedule_coro(hub.send_user(uid, {"type": "notif.created"}))
    except Exception:
        pass


def entity_update(db: Session, name: str, actor: Employee, ident: str, data: dict):
    model = ENTITY_MODELS[name]
    row = db.get(model, ident)
    if not row:
        return None
    if not can_write(db, actor, name, row):
        raise FnError("Forbidden", 403)
    payload = dict(data or {})
    payload.pop("id", None)
    if name == "Task":
        for locked in ("status", "actual_work_time", "timer_started_at", "pause_started_at", "pause_duration"):
            payload.pop(locked, None)
        _normalize_task_nulls(payload)
        if actor.role == "user":
            payload.pop("assigned_to_id", None)
            payload.pop("assigned_to_name", None)
    if name == "Employee":
        raise FnError("از API کارکنان استفاده کنید", 400)
    old_comments = list(row.comments or []) if name == "Task" else []
    task_before = {k: getattr(row, k, None) for k in TASK_EDIT_FIELDS} if name == "Task" else None
    _assign(row, payload, name)
    db.flush()
    if name == "Task":
        _after_task_edit(db, actor, row, task_before)
    if name == "Task" and "comments" in payload:
        new_comments = list(row.comments or [])
        added = _added_comments(old_comments, new_comments)
        if added:
            _ping_users(_notify_discussion(db, actor, row, added))
    return to_dict(row, hide_sensitive=name == "Employee")


# v6.5: fields shown in the task edit form. Editing them never touches
# status, timers, completion data or time entries (see the locked list above).
TASK_EDIT_FIELDS = (
    "title", "description", "assigned_to_id", "assigned_to_name", "department", "task_type",
    "priority", "deadline", "estimated_time", "folder_id",
)


def _jsonable(value):
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _same_value(key: str, a, b) -> bool:
    if a in (None, "") and b in (None, ""):
        return True
    if key == "deadline":
        from .timeutil import parse_dt
        try:
            return parse_dt(a) == parse_dt(b)
        except Exception:
            return a == b
    if key == "estimated_time":
        try:
            return abs(float(a or 0) - float(b or 0)) < 1e-6
        except (TypeError, ValueError):
            return a == b
    return a == b


def _after_task_edit(db: Session, actor: Employee, task: Task, before: dict) -> None:
    """Keep the time ledger and audit trail consistent after a task edit.

    - If the assignee of a running/paused/blocked task changes, the open time
      entry is handed over (closed for the old person, reopened for the new one)
      so time keeps counting for whoever now owns it; status is unchanged.
    - The edit is written to the audit log with before/after values."""
    changed = [k for k in TASK_EDIT_FIELDS if k != "assigned_to_name" and not _same_value(k, before.get(k), getattr(task, k, None))]
    if not changed:
        return
    old_assignee = before.get("assigned_to_id")
    if "assigned_to_id" in changed and task.assigned_to_id and task.status in {"In Progress", "Paused", "Blocked"}:
        from .domains import time_ledger
        from .models import TimeEntry
        from .services.lifecycle import _refresh_presence
        at = utcnow()
        open_rows = (
            db.query(TimeEntry)
            .filter(TimeEntry.task_id == task.id, TimeEntry.ended_at.is_(None))
            .all()
        )
        for entry in open_rows:
            if entry.employee_id == task.assigned_to_id:
                continue
            kind, note = entry.kind, entry.note
            time_ledger.close_entry(db, entry, at=at)
            time_ledger.open_entry(db, task_id=task.id, employee_id=task.assigned_to_id, kind=kind, note=note or "", at=at)
        _refresh_presence(db, old_assignee)
        _refresh_presence(db, task.assigned_to_id)
    status_fa = {"To Do": "در انتظار", "In Progress": "در حال انجام", "Paused": "متوقف", "Blocked": "مسدود", "Done": "تکمیل‌شده"}.get(task.status, task.status)
    keys = changed + (["assigned_to_name"] if "assigned_to_id" in changed else [])
    db.add(AuditLog(
        actor_id=actor.id, actor_name=actor.full_name, actor_role=actor.role,
        action="task_updated", entity_type="Task", entity_id=task.id, entity_name=task.title,
        details=f"ویرایش وظیفه ({status_fa}) — {', '.join(changed)}", severity="info",
        before_state={k: _jsonable(before.get(k)) for k in keys},
        after_state={k: _jsonable(getattr(task, k, None)) for k in keys},
    ))
    db.flush()


def entity_delete(db: Session, name: str, actor: Employee, ident: str) -> bool:
    if name in READ_ONLY or name == "AuditLog":
        raise FnError("حذف این موجودیت مجاز نیست", 403)
    model = ENTITY_MODELS[name]
    row = db.get(model, ident)
    if not row:
        return False
    if not can_write(db, actor, name, row):
        raise FnError("Forbidden", 403)
    if name == "Task" and actor.role not in ADMINS and row.creator_id != actor.id:
        raise FnError("Forbidden", 403)
    if name == "TaskFile":
        from .services.files import delete_stored
        delete_stored(getattr(row, "stored_name", "") or "")
    db.delete(row)
    db.flush()
    return True


def entity_update_many(db: Session, name: str, actor: Employee, query: dict, update: dict) -> int:
    if name in READ_ONLY:
        raise FnError("Forbidden", 403)
    model = ENTITY_MODELS[name]
    q = apply_query(scope_query(db, actor, name, db.query(model)), model, query)
    count = 0
    for row in q.limit(500).all():
        if can_write(db, actor, name, row):
            _assign(row, update or {}, name)
            count += 1
    db.flush()
    return count


def entity_delete_many(db: Session, name: str, actor: Employee, query: dict) -> int:
    if name in READ_ONLY or name in {"AuditLog", "Employee"}:
        raise FnError("Forbidden", 403)
    model = ENTITY_MODELS[name]
    q = apply_query(scope_query(db, actor, name, db.query(model)), model, query)
    rows = q.limit(500).all()
    for row in rows:
        if can_write(db, actor, name, row):
            db.delete(row)
    db.flush()
    return len(rows)
