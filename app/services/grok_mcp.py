from __future__ import annotations

import json
import secrets
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from ..config import settings
from ..engine import entity_create
from ..models import Employee, Task
from ..security import normalize_email
from .assistant_context import STATUS_FA, _task_scope, _team, build_work_context
from .auth import FnError, _list_team_reports
from .lifecycle import handle_lifecycle
from .presence import handle_presence

PROTOCOL = "2025-03-26"
SERVER_NAME = "shatouflow"
SERVER_INSTRUCTIONS = (
    "تو مدیر پروژه شاتوفلو هستی. فقط با ابزارهای همین سرور کار کن. "
    "وضعیت تیم، وظایف، پیگیری فروش و گزارش روزانه را از ابزارها بخوان. "
    "وظیفه را با create_task بساز و با task_action شروع، توقف، ادامه، تکمیل، مسدود یا محول کن. "
    "نام افراد را از list_people بگیر. چیزی که در داده نیست اختراع نکن. "
    "جواب را کوتاه و فارسی بده."
)


def _notify_task(op: str, data=None) -> None:
    try:
        from ..main import _schedule_task_changed
        _schedule_task_changed(op, data if isinstance(data, dict) else None)
    except Exception:
        pass


PRIORITY_MAP = {
    "low": "Low",
    "کم": "Low",
    "medium": "Medium",
    "متوسط": "Medium",
    "high": "High",
    "زیاد": "High",
    "بالا": "High",
    "urgent": "Urgent",
    "فوری": "Urgent",
    "critical": "Critical",
    "بحرانی": "Critical",
}
STATUS_FILTER = {
    "todo": "To Do",
    "to do": "To Do",
    "برای انجام": "To Do",
    "in progress": "In Progress",
    "در حال انجام": "In Progress",
    "paused": "Paused",
    "متوقف": "Paused",
    "blocked": "Blocked",
    "مسدود": "Blocked",
    "done": "Done",
    "انجام شده": "Done",
    "انجام‌شده": "Done",
}
ACTION_MAP = {
    "start": "start",
    "شروع": "start",
    "resume": "resume",
    "ادامه": "resume",
    "pause": "pause",
    "توقف": "pause",
    "finish": "finish",
    "تکمیل": "finish",
    "تمام": "finish",
    "block": "block",
    "مسدود": "block",
    "unblock": "unblock",
    "رفع مسدودی": "unblock",
    "queue": "queue",
    "صف": "queue",
    "note": "note",
    "یادداشت": "note",
    "priority": "priority",
    "اولویت": "priority",
    "reassign": "reassign",
    "محول": "reassign",
}


def _json_rpc(req_id: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _json_rpc_error(req_id: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _tool_text(data: Any, is_error: bool = False) -> dict:
    text = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _task_card(task: Task) -> dict:
    return {
        "id": task.id,
        "title": task.title,
        "status": STATUS_FA.get(task.status, task.status),
        "status_en": task.status,
        "priority": task.personal_priority or task.priority,
        "assignee": task.assigned_to_name or "",
        "department": task.department or "",
        "deadline": task.deadline or "",
        "delayed": bool(task.is_delayed),
        "blocked": bool(task.blocker_status),
        "blocker": (task.blocker_notes or "")[:240],
        "description": (task.description or "")[:400],
    }


def _priority(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return "Medium"
    mapped = PRIORITY_MAP.get(raw.lower()) or PRIORITY_MAP.get(raw)
    if mapped:
        return mapped
    if raw in {"Low", "Medium", "High", "Urgent", "Critical"}:
        return raw
    return "Medium"


def _status_filter(value: str | None) -> str | None:
    raw = (value or "").strip()
    if not raw:
        return None
    return STATUS_FILTER.get(raw.lower()) or STATUS_FILTER.get(raw) or (
        raw if raw in {"To Do", "In Progress", "Paused", "Blocked", "Done"} else None
    )


def _action(value: str | None) -> str:
    raw = (value or "").strip()
    mapped = ACTION_MAP.get(raw.lower()) or ACTION_MAP.get(raw)
    if mapped:
        return mapped
    raise FnError("عملیات نامعتبر است", 400)


def actor_from_request(request: Request, db: Session) -> Employee:
    expected = (settings.grok_bot_token or "").strip()
    header = request.headers.get("authorization") or ""
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if not expected:
        raise FnError("بات گراک پیکربندی نشده است", 503)
    if not token or not secrets.compare_digest(token, expected):
        raise FnError("Unauthorized", 401)
    email = normalize_email(settings.grok_bot_email or "")
    emp = None
    if email:
        emp = db.query(Employee).filter(Employee.email == email, Employee.is_active.is_(True)).first()
    if not emp:
        emp = (
            db.query(Employee)
            .filter(Employee.role == "super_admin", Employee.is_active.is_(True), Employee.status == "active")
            .order_by(Employee.created_date.asc())
            .first()
        )
    if not emp:
        emp = (
            db.query(Employee)
            .filter(Employee.role.in_(["super_admin", "admin"]), Employee.is_active.is_(True))
            .order_by(Employee.created_date.asc())
            .first()
        )
    if not emp:
        raise FnError("حساب مدیر برای بات گراک پیدا نشد", 503)
    return emp


def _find_person(db: Session, actor: Employee, name: str | None) -> Employee | None:
    raw = (name or "").strip()
    if not raw:
        return None
    team = _team(db, actor)
    lowered = raw.lower()
    exact = [e for e in team if e.full_name == raw or (e.email or "").lower() == lowered]
    if len(exact) == 1:
        return exact[0]
    first = [e for e in team if e.full_name.split()[0] == raw]
    if len(first) == 1:
        return first[0]
    contains = [e for e in team if raw in e.full_name]
    if len(contains) == 1:
        return contains[0]
    if len(contains) > 1 or len(first) > 1 or len(exact) > 1:
        names = [e.full_name for e in (contains or first or exact)[:8]]
        raise FnError("چند نفر با این نام پیدا شد: " + "، ".join(names), 400)
    raise FnError(f"کاربر «{raw}» پیدا نشد", 404)


def _find_task(db: Session, actor: Employee, task_id: str | None, title: str | None) -> Task:
    if task_id:
        task = db.get(Task, task_id)
        if not task:
            raise FnError("وظیفه یافت نشد", 404)
        return task
    raw = (title or "").strip()
    if not raw:
        raise FnError("شناسه یا عنوان وظیفه لازم است", 400)
    rows = (
        _task_scope(db, actor)
        .filter(Task.title.contains(raw))
        .order_by(Task.updated_date.desc())
        .limit(8)
        .all()
    )
    exact = [t for t in rows if t.title == raw]
    if exact:
        open_exact = [t for t in exact if t.status != "Done"]
        return (open_exact or exact)[0]
    if len(rows) == 1:
        return rows[0]
    if not rows:
        raise FnError(f"وظیفه «{raw}» پیدا نشد", 404)
    titles = "؛ ".join(t.title for t in rows[:5])
    raise FnError("چند وظیفه مشابه پیدا شد. عنوان دقیق‌تر بده: " + titles, 400)


def _tool_defs() -> list[dict]:
    return [
        {
            "name": "team_overview",
            "description": "خلاصه زنده تیم شاتوفلو: افراد آنلاین، کارهای باز، تأخیرها و پیگیری امروز.",
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "list_people",
            "description": "فهرست کارکنان فعال برای پیدا کردن نام مسئول وظیفه.",
            "inputSchema": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "بخشی از نام"}},
                "additionalProperties": False,
            },
        },
        {
            "name": "list_tasks",
            "description": "فهرست وظایف. فیلتر وضعیت، تأخیر، مسئول یا جستجوی عنوان.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "status": {"type": "string"},
                    "assignee": {"type": "string"},
                    "query": {"type": "string"},
                    "delayed_only": {"type": "boolean"},
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "create_task",
            "description": "ساخت وظیفه جدید در شاتوفلو.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "assignee": {"type": "string", "description": "نام مسئول"},
                    "priority": {"type": "string"},
                    "deadline": {"type": "string", "description": "ISO یا تاریخ"},
                },
                "required": ["title"],
                "additionalProperties": False,
            },
        },
        {
            "name": "task_action",
            "description": (
                "عملیات روی وظیفه موجود: start, pause, resume, finish, block, unblock, "
                "queue, note, priority, reassign."
            ),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {"type": "string"},
                    "task_id": {"type": "string"},
                    "title": {"type": "string"},
                    "note": {"type": "string"},
                    "reason": {"type": "string"},
                    "priority": {"type": "string"},
                    "assignee": {"type": "string"},
                },
                "required": ["action"],
                "additionalProperties": False,
            },
        },
        {
            "name": "list_followups",
            "description": "پیگیری‌های فروش و کلینیک.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "description": "today | overdue | upcoming | all",
                    }
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "list_daily_reports",
            "description": "گزارش کار روزانه تیم برای یک تاریخ (پیش‌فرض امروز تهران).",
            "inputSchema": {
                "type": "object",
                "properties": {"report_date": {"type": "string", "description": "YYYY-MM-DD"}},
                "additionalProperties": False,
            },
        },
    ]


def _run_tool(db: Session, actor: Employee, name: str, args: dict) -> Any:
    args = args or {}
    if name == "team_overview":
        work = build_work_context(db, actor)
        live = []
        try:
            presence = handle_presence(db, {"action": "getTeamPresence"}, actor=actor)
            live = presence.get("live") or []
        except FnError:
            live = [p for p in work.get("people") or [] if p.get("status") == "active"]
        return {
            "viewer": work.get("viewer"),
            "online": live[:20],
            "people": work.get("people") or [],
            "open_tasks": work.get("open_tasks") or [],
            "delayed": work.get("delayed") or [],
            "done_today": work.get("done_today") or [],
            "followups": work.get("followups") or [],
        }
    if name == "list_people":
        query = (args.get("query") or "").strip()
        people = []
        for emp in _team(db, actor):
            if query and query not in emp.full_name and query.lower() not in (emp.email or "").lower():
                continue
            people.append({
                "id": emp.id,
                "name": emp.full_name,
                "email": emp.email,
                "role": emp.role,
                "department": emp.department or "",
            })
        return {"people": people[:40]}
    if name == "list_tasks":
        q = _task_scope(db, actor)
        status = _status_filter(args.get("status"))
        if status:
            q = q.filter(Task.status == status)
        if args.get("delayed_only"):
            q = q.filter(Task.is_delayed.is_(True))
        assignee = (args.get("assignee") or "").strip()
        if assignee:
            person = _find_person(db, actor, assignee)
            q = q.filter(Task.assigned_to_id == person.id)
        query = (args.get("query") or "").strip()
        if query:
            q = q.filter(Task.title.contains(query))
        rows = q.order_by(Task.updated_date.desc()).limit(40).all()
        return {"tasks": [_task_card(t) for t in rows], "count": len(rows)}
    if name == "create_task":
        title = (args.get("title") or "").strip()
        if len(title) < 2:
            raise FnError("عنوان وظیفه لازم است", 400)
        data = {
            "title": title[:400],
            "description": (args.get("description") or "").strip()[:4000],
            "priority": _priority(args.get("priority")),
            "deadline": (args.get("deadline") or "").strip(),
        }
        assignee = (args.get("assignee") or "").strip()
        if assignee:
            person = _find_person(db, actor, assignee)
            data["assigned_to_id"] = person.id
            data["assigned_to_name"] = person.full_name
            data["department"] = person.department or actor.department or ""
        created = entity_create(db, "Task", actor, data)
        db.flush()
        _notify_task("create", created)
        return {"ok": True, "task": created}
    if name == "task_action":
        action = _action(args.get("action"))
        task = _find_task(db, actor, args.get("task_id"), args.get("title"))
        body = {"task_id": task.id, "action": action}
        if action == "note":
            body["content"] = (args.get("note") or "").strip()
        elif action == "pause":
            body["reason"] = args.get("reason") or "Other"
        elif action == "block":
            body["notes"] = (args.get("note") or args.get("reason") or "").strip()
        elif action == "priority":
            body["priority"] = _priority(args.get("priority"))
        elif action == "reassign":
            person = _find_person(db, actor, args.get("assignee"))
            if not person:
                raise FnError("نام مسئول جدید لازم است", 400)
            body["assigned_to_id"] = person.id
        result = handle_lifecycle(db, body, actor=actor)
        db.flush()
        task_out = result.get("task") if isinstance(result, dict) else None
        _notify_task("lifecycle", task_out)
        return {"ok": True, "action": action, "task": task_out or _task_card(task)}
    if name == "list_followups":
        from ..domains import crm
        scope = (args.get("scope") or "today").strip() or "today"
        return {"followups": crm.list_follow_ups(db, actor, scope)}
    if name == "list_daily_reports":
        payload = {"employee_id": actor.id}
        if args.get("report_date"):
            payload["report_date"] = str(args.get("report_date")).strip()
        result = _list_team_reports(db, payload)
        reports = []
        for row in result.get("reports") or []:
            reports.append({
                "user": row.get("user_name"),
                "department": row.get("department"),
                "date": row.get("report_date"),
                "text": (row.get("work_report_text") or "")[:800],
            })
        return {"reports": reports, "stats": result.get("stats") or {}}
    raise FnError(f"ابزار ناشناخته: {name}", 404)


def _dispatch(db: Session, actor: Employee, message: dict) -> dict | None:
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _json_rpc_error(message.get("id") if isinstance(message, dict) else None, -32600, "Invalid Request")
    method = message.get("method") or ""
    req_id = message.get("id")
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        return _json_rpc(req_id, {
            "protocolVersion": PROTOCOL,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "title": "مدیر پروژه شاتوفلو", "version": "1.0.0"},
            "instructions": SERVER_INSTRUCTIONS,
        })
    if method in {"ping", "notifications/ping"}:
        return _json_rpc(req_id, {})
    if method == "tools/list":
        return _json_rpc(req_id, {"tools": _tool_defs()})
    if method == "tools/call":
        tool_name = params.get("name") or ""
        arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            result = _run_tool(db, actor, tool_name, arguments)
            return _json_rpc(req_id, _tool_text(result))
        except FnError as exc:
            return _json_rpc(req_id, _tool_text({"error": exc.message}, is_error=True))
        except Exception:
            return _json_rpc(req_id, _tool_text({"error": "خطای داخلی بات"}, is_error=True))
    return _json_rpc_error(req_id, -32601, f"Method not found: {method}")


def oauth_protected_resource() -> dict:
    return {
        "resource": "shatouflow",
        "bearer_methods_supported": ["header"],
        "resource_name": "مدیر پروژه شاتوفلو",
    }


async def handle_mcp(request: Request, db: Session):
    try:
        actor = actor_from_request(request, db)
    except FnError as exc:
        headers = {"WWW-Authenticate": 'Bearer realm="shatouflow"'}
        return JSONResponse({"error": exc.message}, status_code=exc.status, headers=headers)

    if request.method == "GET":
        return JSONResponse({
            "ok": True,
            "name": SERVER_NAME,
            "title": "مدیر پروژه شاتوفلو",
            "transport": "streamable-http",
            "protocolVersion": PROTOCOL,
        })

    try:
        payload = await request.json()
    except Exception:
        return JSONResponse(_json_rpc_error(None, -32700, "Parse error"), status_code=400)

    if isinstance(payload, list):
        out = []
        for item in payload:
            replied = _dispatch(db, actor, item)
            if replied is not None:
                out.append(replied)
        if not out:
            return Response(status_code=202)
        return JSONResponse(out)

    replied = _dispatch(db, actor, payload if isinstance(payload, dict) else {})
    if replied is None:
        return Response(status_code=202)
    return JSONResponse(replied)
