from __future__ import annotations

import re
from datetime import timedelta

from sqlalchemy.orm import Session

from ..core.rbac import ADMINS, MANAGERS, has_permission
from ..models import Employee, FollowUp, Task, UserPresence
from ..timeutil import TEHRAN, fa_num, is_tehran_today, parse_dt, tehran_now, utcnow
from .presence import compute_real_status

OPEN_STATUSES = {"To Do", "In Progress", "Paused", "Blocked"}
STATUS_FA = {
    "To Do": "برای انجام",
    "In Progress": "در حال انجام",
    "Paused": "متوقف",
    "Blocked": "مسدود",
    "Done": "انجام‌شده",
}
PRESENCE_FA = {
    "active": "آنلاین",
    "idle": "غیرفعال",
    "hidden": "در پس‌زمینه",
    "offline": "آفلاین",
}

READ_INTENTS = {
    "team_summary",
    "list_followups",
    "list_delayed",
    "list_tasks",
    "summarize_day",
    "howto_clinic",
    "howto_order",
}


def extract_user_utterance(prompt: str) -> str:
    text = prompt or ""
    marked = re.search(r"<<<USER_MESSAGE>>>\s*(.*?)\s*<<<END_USER_MESSAGE>>>", text, re.S)
    if marked:
        return marked.group(1).strip()
    marked = re.search(r'پیام کاربر:\s*"(.*)"\s*$', text.strip(), re.S)
    if marked:
        return marked.group(1).strip()
    marked = re.search(r'پیام کاربر:\s*"(.*)"', text, re.S)
    if marked:
        return marked.group(1).strip()
    return text.strip()


def _quoted_span(text: str) -> str | None:
    match = re.search(r'(?:با عنوان|عنوان(?:ش)?)\s*[:：«»"“”\'\']+\s*([^»"“”\']+)', text)
    if match:
        return match.group(1).strip()
    match = re.search(r'[«"“]([^»"”]{2,})[»"”]', text)
    if match:
        return match.group(1).strip()
    return None


def parse_named_task(text: str) -> str:
    quoted = _quoted_span(text)
    if quoted:
        return quoted[:200]
    match = re.search(
        r"(?:وظیفه|تسک)\s+(.+?)\s+را\s+(?:شروع|استارت|توقف|ادامه|تکمیل|تمام|مسدود|آنبلاک|اولویت)",
        text,
    )
    if match:
        return match.group(1).strip(" :،.«»\"'")[:200]
    match = re.search(
        r"(?:شروع|استارت|توقف|ادامه بده|از سر بگیر|تکمیل|تمام کن|مسدود کن|رفع مسدودی)\s+(?:کن\s+)?(?:وظیفه|تسک)\s+(.+)$",
        text,
    )
    if match:
        return match.group(1).strip(" :،.«»\"'")[:200]
    return ""


def parse_create_params(text: str, people: list[dict] | None = None) -> dict:
    params: dict = {"priority": "Medium", "task_type": "Unplanned Work"}
    title = _quoted_span(text)
    if not title:
        labeled = re.search(r"(?:با عنوان|عنوان(?:ش)?)\s+(.+)$", text)
        if labeled:
            title = re.sub(r"(?:را\s+)?(?:ایجاد کن|بساز|ثبت کن|درست کن).*$", "", labeled.group(1)).strip()
    if not title:
        cleaned = text
        cleaned = re.sub(r"^(لطفاً|لطفا|یک|یه)\s+", "", cleaned)
        cleaned = re.sub(r"(?:را\s+)?(?:ایجاد کن|بساز|ثبت کن|درست کن).*$", "", cleaned)
        cleaned = re.sub(r"با عنوان\s*", "", cleaned)
        title = cleaned.strip(" :،.-«»\"'")
    params["title"] = (title or "وظیفه جدید")[:200]

    desc = re.search(r'(?:توضیح|توضیحات)\s*[:：«»"“”\'\']+\s*([^»"“”\']+)', text)
    if desc:
        params["description"] = desc.group(1).strip()[:2000]

    if re.search(r"بحرانی", text):
        params["priority"] = "Critical"
    elif re.search(r"فوری|اورژانس", text):
        params["priority"] = "Urgent"
    elif re.search(r"اولویت\s*بالا|خیلی مهم", text):
        params["priority"] = "High"

    minutes = re.search(r"(\d+)\s*دقیقه", text)
    if minutes:
        params["estimated_time"] = minutes.group(1)

    haystack = text
    if title:
        haystack = text.replace(title, " ")
    for person in people or []:
        name = person.get("name") or person.get("full_name") or ""
        if not name:
            continue
        first = name.split()[0]
        if re.search(re.escape(name), haystack):
            params["assigned_to_id"] = person.get("id") or ""
            params["assigned_to_name"] = name
            break
        if first and len(first) >= 2 and re.search(rf"(?:برای|به|محول به)\s+{re.escape(first)}", haystack):
            params["assigned_to_id"] = person.get("id") or ""
            params["assigned_to_name"] = name
            break
    return params


def classify_intent(text: str) -> str:
    t = (text or "").strip()
    if re.search(r"چطور.*گزارش.*(کلینیک|پزشک|پرونده)", t) or re.search(r"گزارش یک کلینیک", t):
        return "howto_clinic"
    if re.search(r"چطور.*(سفارش|دمو)", t):
        return "howto_order"
    if re.search(r"بساز|ایجاد کن|تسک جدید|وظیفه جدید|وظیفه فوری", t):
        return "create_task"
    if re.search(r"تأخیر|دیرکرد|delayed", t, re.I):
        return "list_delayed"
    if re.search(r"پیگیری", t) and not re.search(r"ایجاد کن|بساز|ثبت کن", t):
        return "list_followups"
    if re.search(r"وضعیت تیم|خلاصه(?:ی|ٔ)?\s*تیم|خلاصه وضعیت تیم|کارهای باز", t):
        return "team_summary"
    if re.search(r"خلاصه روز", t):
        return "summarize_day"
    if re.search(r"وظایف امروز|فهرست وظایف|لیست وظایف|وظایف.*نشان|کارهایی که به تیم محول", t):
        return "list_tasks"
    if re.search(r"ادامه بده|از سر بگیر|resume", t, re.I):
        return "resume_task"
    if re.search(r"رفع مسدودی|آنبلاک|unblock", t, re.I):
        return "unblock_task"
    if re.search(r"شروع|استارت", t) and re.search(r"وظیفه|تسک", t):
        return "start_task"
    if re.search(r"توقف|pause", t, re.I) and not re.search(r"ایجاد|بساز", t):
        return "pause_task"
    if re.search(r"تمام کن|تکمیل کن|finish", t, re.I):
        return "finish_task"
    if re.search(r"مسدود|blocker", t, re.I):
        return "report_blocker"
    if re.search(r"اولویت", t) and re.search(r"کن|بگذار|عوض", t):
        return "change_priority"
    if re.search(r"یادداشت", t) and re.search(r"اضافه|ثبت|بنویس", t):
        return "add_note"
    if re.search(r"محول|واگذار", t) and not re.search(r"ایجاد|بساز|ثبت کن", t):
        return "reassign_task"
    if re.search(r"به صف|بگذار تو صف|\bqueue\b", t, re.I):
        return "queue_task"
    return "chat"


def _tehran_day_bounds():
    start = tehran_now().replace(hour=0, minute=0, second=0, microsecond=0)
    return start, start + timedelta(days=1)


def _task_scope(db: Session, actor: Employee):
    q = db.query(Task)
    if actor.role in ADMINS or actor.role == "viewer" or has_permission(actor, "task:view_all"):
        return q
    if actor.role == "manager":
        return q.filter(
            (Task.department == actor.department)
            | (Task.assigned_to_id == actor.id)
            | (Task.creator_id == actor.id)
        )
    return q.filter((Task.assigned_to_id == actor.id) | (Task.creator_id == actor.id))


def _team(db: Session, actor: Employee) -> list[Employee]:
    q = db.query(Employee).filter(Employee.is_active.is_(True), Employee.status == "active")
    if actor.role in ADMINS or actor.role == "viewer":
        return q.order_by(Employee.full_name.asc()).all()
    if actor.role == "manager":
        return q.filter(
            (Employee.department == actor.department)
            | (Employee.manager_id == actor.id)
            | (Employee.id == actor.id)
        ).order_by(Employee.full_name.asc()).all()
    return [actor]


def _line_task(task: Task) -> dict:
    return {
        "title": task.title,
        "status": task.status,
        "status_fa": STATUS_FA.get(task.status, task.status),
        "priority": task.personal_priority or task.priority,
        "assignee": task.assigned_to_name or "",
        "delayed": bool(task.is_delayed),
        "blocked": bool(task.blocker_status),
    }


def build_work_context(db: Session, actor: Employee) -> dict:
    team = _team(db, actor)
    team_ids = [e.id for e in team]
    presence_rows = db.query(UserPresence).filter(UserPresence.user_id.in_(team_ids or [""])).all()
    presence_map = {p.user_id: p for p in presence_rows}
    people = []
    for emp in team:
        row = presence_map.get(emp.id)
        status = compute_real_status(row.last_heartbeat_at if row else None, row.status if row else None)
        people.append({
            "id": emp.id,
            "name": emp.full_name,
            "department": emp.department or "",
            "status": status,
            "status_fa": PRESENCE_FA.get(status, status),
        })

    tasks_q = _task_scope(db, actor)
    open_tasks = (
        tasks_q.filter(Task.status.in_(OPEN_STATUSES))
        .order_by(Task.updated_date.desc())
        .limit(40)
        .all()
    )
    delayed_rows = []
    seen = set()
    now = utcnow()
    for task in _task_scope(db, actor).filter(Task.status != "Done").order_by(Task.updated_date.desc()).limit(120).all():
        past_deadline = False
        deadline = parse_dt(task.deadline)
        if deadline and deadline < now:
            past_deadline = True
        if task.is_delayed or past_deadline:
            if task.id not in seen:
                seen.add(task.id)
                delayed_rows.append(task)
    delayed = delayed_rows[:30]
    mine_open = [t for t in open_tasks if t.assigned_to_id == actor.id]
    done_today = [
        t for t in _task_scope(db, actor).filter(Task.status == "Done").limit(80).all()
        if is_tehran_today(t.finished_at)
    ]

    followups: list[dict] = []
    if has_permission(actor, "crm:view"):
        start, end = _tehran_day_bounds()
        fq = db.query(FollowUp).filter(FollowUp.status.in_(["scheduled", "overdue"]))
        if actor.role == "user":
            fq = fq.filter(FollowUp.assigned_to_id == actor.id)
        elif actor.role == "manager":
            fq = fq.filter((FollowUp.assigned_to_id == actor.id) | (FollowUp.created_by_id == actor.id))
        rows = fq.order_by(FollowUp.due_at.asc()).limit(80).all()
        for row in rows:
            due = parse_dt(row.due_at)
            due_local = due.astimezone(TEHRAN) if due else None
            in_today = bool(due_local and start <= due_local < end)
            overdue = bool(due and due < utcnow() and row.status != "done")
            if not in_today and not overdue:
                continue
            cust = ""
            if row.customer_id:
                from ..models import Customer
                c = db.get(Customer, row.customer_id)
                cust = c.name if c else ""
            followups.append({
                "title": row.title,
                "customer": cust,
                "assignee": "",
                "status": "overdue" if overdue else row.status,
                "remaining": (row.remaining or "")[:180],
                "today": in_today,
                "overdue": overdue,
            })
            if row.assigned_to_id:
                emp = db.get(Employee, row.assigned_to_id)
                if emp:
                    followups[-1]["assignee"] = emp.full_name

    return {
        "viewer": actor.full_name,
        "role": actor.role,
        "department": actor.department or "",
        "is_manager": actor.role in MANAGERS or actor.role == "viewer",
        "people": people,
        "open_tasks": [_line_task(t) for t in open_tasks],
        "my_open_tasks": [_line_task(t) for t in mine_open],
        "delayed": [_line_task(t) for t in delayed],
        "done_today": [_line_task(t) for t in done_today[:20]],
        "followups": followups,
    }


def format_work_block(work: dict) -> str:
    people = work.get("people") or []
    live = [p for p in people if p.get("status") == "active"]
    lines = [
        "وضعیت زنده سامانه (منبع حقیقت؛ چیزی خارج از این داده اختراع نکن):",
        f"- بیننده: {work.get('viewer')} | نقش: {work.get('role')} | واحد: {work.get('department') or '—'}",
        f"- اعضای تیم: {fa_num(len(people))} نفر | آنلاین الان: {fa_num(len(live))}",
    ]
    if people:
        lines.append("- افراد: " + "؛ ".join(f"{p['name']} ({p['status_fa']})" for p in people[:12]))
    open_tasks = work.get("open_tasks") or []
    lines.append(f"- کارهای باز: {fa_num(len(open_tasks))}")
    for t in open_tasks[:12]:
        extra = " | تأخیر" if t.get("delayed") else ""
        who = f" | {t['assignee']}" if t.get("assignee") else ""
        lines.append(f"  • {t['title']} [{t['status_fa']}{who}{extra}]")
    delayed = work.get("delayed") or []
    lines.append(f"- وظایف با تأخیر: {fa_num(len(delayed))}")
    for t in delayed[:10]:
        lines.append(f"  • {t['title']} ({t.get('assignee') or 'بدون مسئول'})")
    follows = work.get("followups") or []
    today_f = [f for f in follows if f.get("today")]
    overdue_f = [f for f in follows if f.get("overdue")]
    lines.append(f"- پیگیری فروش/کلینیک امروز: {fa_num(len(today_f))} | معوق: {fa_num(len(overdue_f))}")
    for f in (today_f + overdue_f)[:12]:
        label = f.get("customer") or f.get("title")
        rest = f.get("remaining") or f.get("title")
        flag = "معوق" if f.get("overdue") else "امروز"
        lines.append(f"  • [{flag}] {label} — {rest}")
    lines.append(f"- تکمیل‌شده امروز: {fa_num(len(work.get('done_today') or []))}")
    return "\n".join(lines)


def _bullets(items: list[str], empty: str) -> str:
    if not items:
        return empty
    return "\n".join(f"• {item}" for item in items)


def answer_from_context(intent: str, work: dict) -> dict | None:
    if intent not in READ_INTENTS:
        return None
    people = work.get("people") or []
    open_tasks = work.get("open_tasks") or []
    my_open = work.get("my_open_tasks") or []
    delayed = work.get("delayed") or []
    follows = work.get("followups") or []
    today_f = [f for f in follows if f.get("today")]
    overdue_f = [f for f in follows if f.get("overdue")]
    live = [p for p in people if p.get("status") == "active"]
    manager = work.get("is_manager")

    if intent == "howto_clinic":
        return {
            "response": (
                "برای گزارش یک کلینیک یا پزشک، از منوی «پزشکان و کلینیک‌ها» پرونده را باز کنید "
                "یا در دستیار گزارش‌گیر بنویسید: گزارش کلینیک + نام دقیق. "
                "گزارش HTML همان‌جا آماده دانلود می‌شود."
            ),
            "action": "none",
            "action_params": {},
        }
    if intent == "howto_order":
        return {
            "response": (
                "سفارش دقیق را از صفحه «درخواست‌ها و سفارش‌ها» ثبت کنید: پرونده مشتری، برند و محصول کاتالوگ، "
                "تعداد و قیمت. لازم نیست آن را به‌صورت وظیفه جدا بسازید مگر بخواهید پیگیری اجرایی برای تیم بگذارید."
            ),
            "action": "none",
            "action_params": {},
        }
    if intent == "list_followups":
        if not today_f and not overdue_f:
            return {
                "response": (
                    "پیگیری زمان‌بندی‌شده‌ای برای فروش یا کلینیک امروز ثبت نشده است. "
                    "اگر می‌خواهید پیگیری جدید بگذارید، از بخش پزشکان و کلینیک‌ها اقدام کنید؛ "
                    "این مورد را به‌عنوان وظیفه کاری ثبت نمی‌کنم."
                ),
                "action": "none",
                "action_params": {},
            }
        parts = []
        if today_f:
            parts.append("پیگیری‌های امروز:\n" + _bullets(
                [f"{f.get('customer') or f['title']} — {f.get('remaining') or f['title']}" for f in today_f],
                "",
            ))
        if overdue_f:
            parts.append("پیگیری‌های معوق:\n" + _bullets(
                [f"{f.get('customer') or f['title']} — {f.get('remaining') or f['title']}" for f in overdue_f],
                "",
            ))
        return {"response": "\n\n".join(parts), "action": "none", "action_params": {}}
    if intent == "list_delayed":
        source = delayed
        if not source:
            return {
                "response": "وظیفهٔ با تأخیری در محدوده دید شما نیست.",
                "action": "none",
                "action_params": {},
            }
        return {
            "response": "وظایف با تأخیر:\n" + _bullets(
                [f"{t['title']} — {t.get('assignee') or 'بدون مسئول'} ({t['status_fa']})" for t in source],
                "",
            ),
            "action": "none",
            "action_params": {},
        }
    if intent == "list_tasks":
        rows = open_tasks if manager else my_open
        if not rows:
            return {
                "response": "وظیفهٔ بازی برای نمایش وجود ندارد.",
                "action": "none",
                "action_params": {},
            }
        return {
            "response": "کارهای باز:\n" + _bullets(
                [f"{t['title']} — {t['status_fa']}" + (f" ({t['assignee']})" if t.get("assignee") else "") for t in rows],
                "",
            ),
            "action": "none",
            "action_params": {},
        }
    if intent == "summarize_day":
        return {
            "response": (
                f"خلاصه امروز برای {work.get('viewer')}: "
                f"{fa_num(len(my_open))} کار باز شخصی، "
                f"{fa_num(len(work.get('done_today') or []))} تکمیل‌شده، "
                f"{fa_num(len(today_f))} پیگیری امروز"
                + (f"، {fa_num(len(delayed))} با تأخیر." if delayed else ".")
            ),
            "action": "none",
            "action_params": {},
        }
    if intent == "team_summary":
        people_line = "، ".join(f"{p['name']} ({p['status_fa']})" for p in people[:15]) or "عضوی ثبت نشده"
        task_block = _bullets(
            [f"{t['title']} — {t['status_fa']}" + (f" / {t['assignee']}" if t.get("assignee") else "") for t in open_tasks[:15]],
            "کار باز ثبت‌شده‌ای نیست.",
        )
        follow_block = _bullets(
            [f"{f.get('customer') or f['title']}" for f in today_f[:10]],
            "پیگیری فروش/کلینیک برای امروز ثبت نشده است.",
        )
        return {
            "response": (
                f"وضعیت تیم امروز:\n"
                f"• نفرات: {fa_num(len(people))} | آنلاین: {fa_num(len(live))}\n"
                f"• افراد: {people_line}\n\n"
                f"کارهای باز:\n{task_block}\n\n"
                f"پیگیری فروش و کلینیک امروز:\n{follow_block}"
            ),
            "action": "none",
            "action_params": {},
        }
    return None
