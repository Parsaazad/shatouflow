from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..config import settings
from ..domains.time_ledger import work_seconds_by_task, work_seconds_for
from ..models import ActivityLog, Customer, DailyWorkReport, Employee, FollowUp, GeneratedReport, PauseLog, QuickWork, Task, TimeEntry, UserPresence
from ..timeutil import TEHRAN, fa_duration, fa_jalali_date, fa_jalali_datetime, fa_num, tehran_date_offset, tehran_now, tehran_today
from .auth import FnError, require_employee
from .report_text import to_plain_report

STATUS_FA = {
    "To Do": "در انتظار", "In Progress": "در حال انجام", "Paused": "متوقف",
    "Blocked": "مسدود", "Done": "تکمیل‌شده", "Delayed": "با تأخیر",
}
PRIORITY_FA = {"Low": "کم", "Medium": "متوسط", "High": "زیاد", "Urgent": "فوری", "Critical": "بحرانی"}
ACTION_FA = {
    "task_created": "ایجاد وظیفه", "task_started": "شروع وظیفه", "task_paused": "توقف وظیفه",
    "task_resumed": "ادامه وظیفه", "task_finished": "تکمیل وظیفه", "task_blocked": "مسدود شدن",
    "blocker_submitted": "ثبت مسدودی", "deadline_changed": "تغییر ددلاین", "task_reassigned": "واگذاری مجدد",
    "priority_changed": "تغییر اولویت", "note_added": "ثبت یادداشت", "voice_note_added": "یادداشت صوتی",
    "status_changed": "تغییر وضعیت", "task_updated": "ویرایش وظیفه", "task_deleted": "حذف وظیفه",
    "collaborator_added": "افزودن همکار", "collaborator_removed": "حذف همکار", "file_uploaded": "ارسال فایل",
}


def parse_maybe(value):
    if not value:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _in_range(value, start: datetime, end: datetime) -> bool:
    dt = parse_maybe(value)
    if not dt:
        return False
    return start <= dt <= end


def _aware(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def _daily_date_window(start: datetime, end: datetime, date_str: str | None) -> tuple[str, str]:
    if date_str:
        return date_str, date_str
    start_d = _aware(start).astimezone(TEHRAN).date()
    end_local = _aware(end).astimezone(TEHRAN)
    end_d = end_local.date()
    if (
        end_local.hour == 0
        and end_local.minute == 0
        and end_local.second == 0
        and end_local.microsecond == 0
        and end_d > start_d
    ):
        end_d = end_d - timedelta(days=1)
    return start_d.isoformat(), end_d.isoformat()


WEEKDAYS_FA = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنج‌شنبه", "جمعه", "شنبه", "یکشنبه"]
def _report_plain(text: str) -> str:
    return re.sub(r"\s+", " ", to_plain_report(text)).strip()


def _report_day(row: DailyWorkReport) -> str:
    raw = str(row.report_date or "")[:10]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return raw
    created = parse_maybe(row.created_date)
    return created.astimezone(TEHRAN).date().isoformat() if created else raw


def _daily_day_label(day: str) -> str:
    try:
        weekday = WEEKDAYS_FA[datetime.fromisoformat(day).weekday()]
    except ValueError:
        return fa_jalali_date(day)
    return f"{weekday} {fa_jalali_date(day)}"


def _serialize_daily(row: DailyWorkReport) -> dict:
    created = row.created_date
    day = _report_day(row)
    text = to_plain_report(row.work_report_text)
    return {
        "id": row.id,
        "report_date": day,
        "report_date_fa": fa_jalali_date(day),
        "report_day_label": _daily_day_label(day),
        "created_at": created.isoformat() if created else "",
        "created_at_fa": fa_jalali_datetime(created) if created else "—",
        "updated_at": row.updated_date.isoformat() if row.updated_date else "",
        "status": row.status,
        "work_report_text": text,
        "summary": _report_plain(text),
    }


def _row_stamp(row: DailyWorkReport) -> datetime:
    dt = parse_maybe(row.updated_date) or parse_maybe(row.created_date)
    if not dt:
        return datetime.min.replace(tzinfo=timezone.utc)
    return _aware(dt)


def _created_day(row: DailyWorkReport) -> str:
    created = parse_maybe(row.created_date)
    return created.astimezone(TEHRAN).date().isoformat() if created else ""


def _keep_latest(bucket: dict, key: tuple, row: DailyWorkReport) -> None:
    prev = bucket.get(key)
    if prev is None or _row_stamp(row) >= _row_stamp(prev):
        bucket[key] = row


def _daily_rows_in_window(db: Session, user_ids, from_d: str, to_d: str) -> dict[str, list[DailyWorkReport]]:
    rows = (
        db.query(DailyWorkReport)
        .filter(DailyWorkReport.user_id.in_(list(user_ids)), DailyWorkReport.status != "archived")
        .all()
    )
    chosen: dict[tuple[str, str], DailyWorkReport] = {}
    leftovers: list[DailyWorkReport] = []
    for row in rows:
        day = _report_day(row)
        if day and from_d <= day <= to_d:
            _keep_latest(chosen, (row.user_id, day), row)
        else:
            leftovers.append(row)
    occupied = set(chosen)
    for row in leftovers:
        created_day = _created_day(row)
        if not created_day or not (from_d <= created_day <= to_d):
            continue
        key = (row.user_id, created_day)
        if key in occupied:
            continue
        _keep_latest(chosen, key, row)
        occupied.add(key)
    by_user: dict[str, list[DailyWorkReport]] = {}
    for (_uid, _day), row in chosen.items():
        by_user.setdefault(row.user_id, []).append(row)
    for items in by_user.values():
        items.sort(key=lambda r: (_report_day(r), parse_maybe(r.created_date) or datetime.min.replace(tzinfo=timezone.utc)), reverse=True)
    return by_user


def _daily_block(row: dict) -> str:
    day_label = escape(row.get("report_day_label") or row.get("report_date_fa") or fa_jalali_date(row.get("report_date")))
    created_fa = escape(row.get("created_at_fa") or "—")
    text = to_plain_report(row.get("work_report_text"))
    summary = row.get("summary") or _report_plain(text)
    short = summary if len(summary) <= 180 else summary[:180].rstrip() + "…"
    body = f'<div class="report-text" dir="rtl">{escape(text) or "—"}</div>'
    return f"""<details class="day">
            <summary>
              <span class="day-head"><b>{day_label}</b><span class="muted">ثبت {created_fa}</span></span>
              <span class="day-summary">{escape(short) or "—"}</span>
              <span class="day-toggle" aria-hidden="true"><span class="open-label">مشاهده کامل</span><span class="close-label">بستن</span></span>
            </summary>
            {body}
          </details>"""


def _serialize_task(task: Task, task_work: dict, relation: str) -> dict:
    work = task_work.get(task.id, task.actual_work_time or 0)
    return {
        "title": task.title,
        "status": task.status,
        "status_fa": STATUS_FA.get(task.status, task.status),
        "priority": task.priority or "",
        "priority_fa": PRIORITY_FA.get(task.priority, ""),
        "creator_name": task.creator_name or "",
        "assigned_to_name": task.assigned_to_name or "",
        "relation": relation,
        "created_at": task.created_date.isoformat() if task.created_date else "",
        "created_at_fa": fa_jalali_datetime(task.created_date) if task.created_date else "—",
        "started_at": task.started_at or "",
        "finished_at": task.finished_at or "",
        "actual_work_time": work,
        "actual_work_time_fa": fa_duration(work),
        "estimated_time": task.estimated_time or 0,
        "deadline": task.deadline or "",
        "blocker_notes": task.blocker_notes or "",
        "is_delayed": bool(task.is_delayed),
    }


def build_team_activity(db: Session, body: dict, actor: Employee | None = None) -> dict:
    requester = actor
    if requester is None and body.get("employee_id"):
        requester = db.get(Employee, body["employee_id"])
    elif requester is None and body.get("employee_email"):
        requester = db.query(Employee).filter(Employee.email == str(body["employee_email"]).lower().strip()).first()
    if not requester or not requester.is_active:
        raise FnError("جلسه معتبر نیست", 401)
    sup_ids: set = set()
    team_fixed = None
    if requester.role == "user":
        from .calendar_team import TEAM_SUBJECT, supervised_employees  # v6.8 section head
        sup_team = supervised_employees(db, requester)
        sup_ids = {e.id for e in sup_team}
        subject_id = body.get("subject_id") or requester.id
        if subject_id == TEAM_SUBJECT and sup_team:
            team_fixed = [requester] + sup_team
            subject_id = None
        elif subject_id != requester.id and subject_id not in sup_ids:
            raise FnError("شما اجازه مشاهده گزارش این شخص را ندارید", 403)
        team = [requester]
    elif requester.role not in {"manager", "admin", "super_admin", "viewer"}:
        raise FnError("دسترسی غیرمجاز — فقط مدیران می‌توانند گزارش تیم بگیرند", 403)
    else:
        subject_id = body.get("subject_id")
    if subject_id:
        subj = db.get(Employee, subject_id)
        if not subj:
            raise FnError("کاربر موردنظر یافت نشد", 404)
        if subject_id != requester.id:
            is_admin = requester.role in {"admin", "super_admin"}
            is_mgr = requester.role == "manager" and subj.department and subj.department == requester.department
            if not is_admin and not is_mgr and subject_id not in sup_ids:
                raise FnError("شما اجازه مشاهده گزارش این شخص را ندارید", 403)
        if not (subj.is_active and subj.status == "active") and subject_id != requester.id:
            raise FnError("کاربر موردنظر یافت نشد", 404)
        team = [subj]
    elif team_fixed:
        team = team_fixed
    elif requester.role == "manager":
        team = db.query(Employee).filter(
            Employee.manager_id == requester.id,
            Employee.is_active.is_(True),
            Employee.status == "active",
        ).all()
        if not any(e.id == requester.id for e in team):
            team = [requester] + team
    else:
        team = db.query(Employee).filter(Employee.is_active.is_(True), Employee.status == "active").all()

    team_ids = {e.id for e in team}
    mode = body.get("mode") or "yesterday"
    now = datetime.now(timezone.utc)
    date_str = None
    if body.get("range_start") and body.get("range_end"):
        start = parse_maybe(body["range_start"]) or datetime.fromisoformat(str(body["range_start"]).replace("Z", "+00:00"))
        end = parse_maybe(body["range_end"]) or datetime.fromisoformat(str(body["range_end"]).replace("Z", "+00:00"))
        start = _aware(start)
        end = _aware(end)
        date_label = f"{fa_jalali_date(start)} تا {fa_jalali_date(end)}"
    elif mode == "current":
        start = now - timedelta(hours=24)
        end = now
        date_label = "وضعیت فعلی (اکنون)"
    else:
        offset = 0 if mode == "today" else 1
        date_str = tehran_date_offset(offset)
        start = datetime.fromisoformat(f"{date_str}T00:00:00+03:30")
        end = datetime.fromisoformat(f"{date_str}T23:59:59+03:30")
        date_label = ("امروز" if offset == 0 else "دیروز") + f" — {fa_jalali_date(start)}"

    is_current = mode == "current" and not body.get("range_start")
    task_q = db.query(Task).filter(or_(Task.assigned_to_id.in_(team_ids), Task.creator_id.in_(team_ids)))
    tasks = task_q.all()
    tasks_for_team = []
    for t in tasks:
        if is_current:
            if t.status == "In Progress":
                tasks_for_team.append(t)
        else:
            created = parse_maybe(t.created_date)
            started = parse_maybe(t.started_at)
            finished = parse_maybe(t.finished_at)
            if (
                (created and start <= created <= end)
                or (started and start <= started <= end)
                or (finished and start <= finished <= end)
                or (t.status == "In Progress" and created and created <= end)
            ):
                tasks_for_team.append(t)

    tasks_by_user: dict[str, list[Task]] = {}
    task_relation: dict[tuple[str, str], str] = {}

    def _remember_task(user_id: str | None, task: Task, relation: str) -> None:
        if not user_id or user_id not in team_ids:
            return
        bucket = tasks_by_user.setdefault(user_id, [])
        if any(existing.id == task.id for existing in bucket):
            return
        bucket.append(task)
        task_relation[(user_id, task.id)] = relation

    for t in tasks_for_team:
        if t.assigned_to_id in team_ids:
            _remember_task(t.assigned_to_id, t, "assigned")
        if t.creator_id in team_ids and t.creator_id != t.assigned_to_id:
            _remember_task(t.creator_id, t, "referred")

    daily_by_user: dict[str, list[DailyWorkReport]] = {}
    if not is_current and team_ids:
        from_d, to_d = _daily_date_window(start, end, date_str)
        daily_by_user = _daily_rows_in_window(db, team_ids, from_d, to_d)

    activities_by_user = {}
    if not is_current:
        for a in db.query(ActivityLog).order_by(ActivityLog.created_date.desc()).limit(800).all():
            created = a.created_date.isoformat() if a.created_date else ""
            if a.user_id in team_ids and _in_range(created, start, end):
                activities_by_user.setdefault(a.user_id, []).append(a)

    quick_by_user = {}
    if not is_current:
        for qw in db.query(QuickWork).all():
            if qw.user_id in team_ids and (_in_range(qw.started_at, start, end) or _in_range(qw.ended_at, start, end)):
                quick_by_user.setdefault(qw.user_id, []).append(qw)

    pauses_by_user = {}
    if not is_current:
        for p in db.query(PauseLog).all():
            created = p.created_date.isoformat() if p.created_date else ""
            if p.user_id in team_ids and _in_range(created, start, end):
                pauses_by_user.setdefault(p.user_id, []).append(p)

    presence_by_user = {p.user_id: p for p in db.query(UserPresence).all() if p.user_id in team_ids}

    members = []
    work_map = work_seconds_for(db, list(team_ids), start, end) if not is_current else {}
    task_ids = [t.id for t in tasks_for_team]
    task_work = work_seconds_by_task(db, task_ids, start if not is_current else None, end if not is_current else None)
    # v6.5: in "current" mode a person's time is the wall-clock union of the work
    # entries on their tasks, so concurrently running tasks are not double-counted.
    union_by_task_owner: dict[str, float] = {}
    if is_current and task_ids:
        from ..domains.time_ledger import entry_span, union_seconds
        spans_by_task: dict[str, list] = {}
        for r in (
            db.query(TimeEntry)
            .filter(TimeEntry.task_id.in_(task_ids), TimeEntry.kind == "work", TimeEntry.ended_at.is_not(None))
            .all()
        ):
            spans_by_task.setdefault(r.task_id, []).append(entry_span(r))
        for uid, ts in tasks_by_user.items():
            spans = [sp for t in ts for sp in spans_by_task.get(t.id, [])]
            if spans:
                union_by_task_owner[uid] = union_seconds(spans)
    for emp in team:
        tlist = tasks_by_user.get(emp.id) or []
        presence = presence_by_user.get(emp.id)
        dailies = daily_by_user.get(emp.id) or []
        daily_payload = [_serialize_daily(r) for r in dailies]
        activities = (activities_by_user.get(emp.id) or [])[:20]
        quick_works = (quick_by_user.get(emp.id) or [])[:10]
        pauses = (pauses_by_user.get(emp.id) or [])[:10]
        if emp.id in union_by_task_owner:
            work_seconds = union_by_task_owner[emp.id] + sum(t.actual_work_time or 0 for t in tlist if t.id not in task_work)
        else:
            work_seconds = work_map.get(emp.id, 0) or sum(task_work.get(t.id, t.actual_work_time or 0) for t in tlist)
        stats = {
            "total_tasks": len(tlist),
            "completed_tasks": sum(1 for t in tlist if t.status == "Done"),
            "in_progress_tasks": sum(1 for t in tlist if t.status == "In Progress"),
            "paused_tasks": sum(1 for t in tlist if t.status == "Paused"),
            "blocked_tasks": sum(1 for t in tlist if t.status == "Blocked"),
            "delayed_tasks": sum(1 for t in tlist if t.is_delayed),
            "active_time_seconds": work_seconds,
            "pause_time_seconds": sum(t.pause_duration or 0 for t in tlist),
        }
        members.append({
            "id": emp.id,
            "full_name": emp.full_name,
            "department": emp.department or "",
            "role": emp.role,
            "job_title": emp.job_title or "",
            "presence": {
                "status": presence.status if presence else "offline",
                "current_task_title": (presence.current_task_title if presence else "") or "",
                "last_seen_at": (presence.last_seen_at if presence else "") or "",
                "last_heartbeat_at": (presence.last_heartbeat_at if presence else "") or "",
            },
            "stats": stats,
            "tasks": [
                _serialize_task(t, task_work, task_relation.get((emp.id, t.id), "assigned"))
                for t in tlist
            ],
            "daily_reports": daily_payload,
            "daily_report": daily_payload[0] if daily_payload else None,
            "activities": [{
                "action": a.action, "action_fa": ACTION_FA.get(a.action, a.action),
                "task_title": a.task_title or "", "created_at": a.created_date.isoformat() if a.created_date else "",
                "details": a.details or "",
            } for a in activities],
            "quick_works": [{
                "title": qw.title, "work_type": qw.work_type or "", "started_at": qw.started_at or "",
                "ended_at": qw.ended_at or "", "duration": qw.duration or 0, "duration_fa": fa_duration(qw.duration),
                "for_whom": qw.for_whom or "",
            } for qw in quick_works],
            "pauses": [{
                "task_title": p.task_title or "", "reason": p.reason or "",
                "started_at": p.started_at or (p.created_date.isoformat() if p.created_date else ""),
                "ended_at": p.ended_at or "", "duration": p.duration or 0, "duration_fa": fa_duration(p.duration),
            } for p in pauses],
        })

    rank = {"active": 3, "idle": 2, "offline": 1}
    members.sort(key=lambda m: (
        -rank.get(m["presence"]["status"], 0),
        -(m["stats"]["active_time_seconds"] or 0),
        -(m["stats"]["total_tasks"] or 0),
    ))
    team_stats = {
        "total_members": len(members),
        "active_now": sum(1 for m in members if m["presence"]["status"] == "active"),
        "idle_now": sum(1 for m in members if m["presence"]["status"] == "idle"),
        "offline": sum(1 for m in members if m["presence"]["status"] == "offline"),
        "total_tasks": sum(m["stats"]["total_tasks"] for m in members),
        "total_completed": sum(m["stats"]["completed_tasks"] for m in members),
        "total_in_progress": sum(m["stats"]["in_progress_tasks"] for m in members),
        "total_active_time": sum(m["stats"]["active_time_seconds"] for m in members),
        "total_active_time_fa": fa_duration(sum(m["stats"]["active_time_seconds"] for m in members)),
        "members_with_daily_report": sum(1 for m in members if m["daily_report"]),
        "members_without_daily_report": sum(1 for m in members if not m["daily_report"]),
    }
    return {
        "status": "success",
        "mode": mode,
        "date_label": date_label,
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
        "team_stats": team_stats,
        "members": members,
    }


def generate_html_report(db: Session, body: dict, actor: Employee | None = None) -> dict:
    requester = actor or require_employee(db, body.get("employee_id"))
    if requester.role == "user":
        target = body.get("subject_id") or requester.id
        from .calendar_team import TEAM_SUBJECT, supervised_ids  # v6.8 section head
        sup_ids = supervised_ids(db, requester)
        if target != requester.id and target not in sup_ids and not (target == TEAM_SUBJECT and sup_ids):
            raise FnError("شما فقط می‌توانید از کارهای خودتان گزارش بگیرید", 403)
        body = {**body, "subject_id": target}
    elif requester.role not in {"manager", "admin", "super_admin", "viewer"}:
        raise FnError("Forbidden", 403)
    kind = body.get("kind") or "provider"
    data = build_team_activity(db, body, actor=requester)
    provider = build_provider_payload(db, requester, data)
    subject_id = body.get("subject_id") or requester.id
    subject = db.get(Employee, subject_id) or requester
    title = data["date_label"]
    if body.get("range_label") and not body.get("range_start"):
        title = body["range_label"]
    html = _render_html(data, provider, requester, subject, title, kind=kind)
    filename = f"report-{kind}-{subject.id[:8]}-{tehran_today()}.html"
    path = settings.reports_dir / filename
    path.write_text(html, encoding="utf-8")
    file_url = f"/api/v1/reports/download/{filename}"
    rec = GeneratedReport(
        creator_id=requester.id,
        creator_name=requester.full_name,
        subject_id=subject.id,
        subject_name=(f"تیم {requester.full_name}" if subject_id == "__team__" else subject.full_name),
        title=f"گزارش پرووایدر — {title}",
        range_label=title,
        range_start=data["range_start"],
        range_end=data["range_end"],
        file_url=file_url,
        total_tasks=data["team_stats"]["total_tasks"],
        completed_tasks=len(provider["completed_tasks"]),
    )
    db.add(rec)
    db.flush()
    return {
        "status": "success",
        "file_url": file_url,
        "download_url": file_url,
        "html": html,
        "provider": provider,
        "report": {
            "id": rec.id,
            "title": rec.title,
            "file_url": file_url,
            "range_label": rec.range_label,
            "total_tasks": rec.total_tasks,
            "completed_tasks": rec.completed_tasks,
        },
    }


FOLLOW_STATUS_FA = {
    "scheduled": "زمان‌بندی‌شده",
    "done": "انجام‌شده",
    "skipped": "رد شده",
    "overdue": "عقب‌افتاده",
}
CHANNEL_FA = {
    "call": "تماس",
    "visit": "بازدید",
    "whatsapp": "واتساپ",
    "sms": "پیامک",
    "email": "ایمیل",
    "meeting": "جلسه",
    "other": "سایر",
}


def _owner_ids(team_data: dict, actor: Employee) -> set[str]:
    ids = {m.get("id") for m in (team_data.get("members") or []) if m.get("id")}
    return ids or {actor.id}


def build_provider_payload(db: Session, actor: Employee, team_data: dict) -> dict:
    start = parse_maybe(team_data.get("range_start"))
    end = parse_maybe(team_data.get("range_end"))
    allowed_ids = _owner_ids(team_data, actor)
    completed = []
    for member in team_data.get("members") or []:
        if member.get("id") not in allowed_ids:
            continue
        for task in member.get("tasks") or []:
            if task.get("status") != "Done":
                continue
            completed.append({
                **task,
                "assignee": task.get("assigned_to_name") or member.get("full_name") or "",
                "department": member.get("department") or "",
            })
    if not completed:
        q = (
            db.query(Task)
            .filter(Task.status == "Done", Task.assigned_to_id.in_(allowed_ids))
            .order_by(Task.finished_at.desc())
            .limit(200)
        )
        for t in q.all():
            finished = parse_maybe(t.finished_at) or t.updated_date
            if start and end and finished:
                try:
                    if not (start <= finished <= end):
                        continue
                except Exception:
                    pass
            completed.append({
                "title": t.title,
                "status": t.status,
                "status_fa": STATUS_FA.get(t.status, t.status),
                "priority": t.priority or "",
                "priority_fa": PRIORITY_FA.get(t.priority or "", t.priority or ""),
                "creator_name": t.creator_name or "",
                "finished_at": t.finished_at or "",
                "actual_work_time_fa": fa_duration(t.actual_work_time or 0),
                "assignee": t.assigned_to_name or "",
                "department": t.department or "",
            })

    follows = (
        db.query(FollowUp)
        .filter(or_(FollowUp.assigned_to_id.in_(allowed_ids), FollowUp.created_by_id.in_(allowed_ids)))
        .order_by(FollowUp.updated_date.desc())
        .limit(400)
        .all()
    )
    follow_rows = []
    customers_hit: dict[str, dict] = {}
    for f in follows:
        when = f.completed_at or f.due_at or f.updated_date
        if start and end and when:
            try:
                if not (start <= when <= end) and f.status not in {"scheduled", "overdue"}:
                    continue
            except Exception:
                pass
        cust = db.get(Customer, f.customer_id) if f.customer_id else None
        row = {
            "title": f.title or "",
            "status": f.status,
            "status_fa": FOLLOW_STATUS_FA.get(f.status, f.status),
            "channel_fa": CHANNEL_FA.get(f.channel or "", f.channel or ""),
            "happened": (f.happened or f.notes or "").strip(),
            "remaining": (f.remaining or "").strip(),
            "result": (f.result or "").strip(),
            "due_at": f.due_at.isoformat() if f.due_at else "",
            "completed_at": f.completed_at.isoformat() if f.completed_at else "",
            "customer_name": cust.name if cust else "—",
            "customer_kind": "پزشک" if cust and cust.kind == "doctor" else "کلینیک",
            "customer_phone": (cust.phone if cust else "") or "—",
            "customer_city": "، ".join([x for x in [(cust.city if cust else ""), (cust.neighborhood if cust else "")] if x]) or "—",
            "assignee": "",
        }
        if f.assigned_to_id:
            emp = db.get(Employee, f.assigned_to_id)
            row["assignee"] = emp.full_name if emp else ""
        follow_rows.append(row)
        if cust and cust.id not in customers_hit:
            customers_hit[cust.id] = {
                "name": cust.name,
                "kind": "پزشک" if cust.kind == "doctor" else "کلینیک",
                "phone": cust.phone or "—",
                "city": cust.city or "—",
                "status": cust.status,
            }
    return {
        "completed_tasks": completed[:200],
        "follow_ups": follow_rows[:200],
        "customers": list(customers_hit.values())[:120],
        "completed_count": len(completed),
        "follow_count": len(follow_rows),
        "customer_count": len(customers_hit),
        "open_follows": sum(1 for r in follow_rows if r["status"] in {"scheduled", "overdue"}),
    }


def _fa_when(value: str) -> str:
    return fa_jalali_datetime(value)


def generate_customer_html_report(db: Session, actor: Employee, report: dict) -> dict:
    html = _render_customer_html(report, actor)
    slug = re_slug(report.get("customer", {}).get("name") or "customer")
    filename = f"customer-{slug}-{tehran_today()}.html"
    path = settings.reports_dir / filename
    path.write_text(html, encoding="utf-8")
    file_url = f"/api/v1/reports/download/{filename}"
    rec = GeneratedReport(
        creator_id=actor.id,
        creator_name=actor.full_name,
        subject_id=actor.id,
        subject_name=report.get("customer", {}).get("name") or "",
        title=f"گزارش پرونده — {report.get('customer', {}).get('name') or ''}",
        range_label=fa_jalali_date(tehran_now()),
        range_start="",
        range_end="",
        file_url=file_url,
        total_tasks=len(report.get("customer", {}).get("works") or []),
        completed_tasks=0,
    )
    db.add(rec)
    db.flush()
    return {"file_url": file_url, "html": html, "report_id": rec.id}


def re_slug(name: str) -> str:
    import re
    s = re.sub(r"\s+", "-", (name or "").strip())
    s = re.sub(r"[^\u0600-\u06FFa-zA-Z0-9-]", "", s)
    return (s or "report")[:40]


def _render_html(data: dict, provider: dict, requester: Employee, subject: Employee, title: str, kind: str = "provider") -> str:
    ts = data["team_stats"]
    members = data.get("members") or []
    solo = len(members) == 1
    subject_name = subject.full_name if subject else requester.full_name
    heading = f"گزارش کار {subject_name}" if solo else "گزارش کار شاتوفلو"
    work_label = "زمان کار" if solo else "زمان کار تیم"
    work_section = "کارهای این بازه" if solo else "عملکرد افراد"
    done_cards = "".join(
        f"""<article class="item">
          <h3>{escape(t.get('title') or '')}</h3>
          <p class="meta">{escape(t.get('priority_fa') or t.get('priority') or '—')} · {escape(t.get('actual_work_time_fa') or '—')} · {escape(t.get('assignee') or '')} · {escape(_fa_when(t.get('finished_at') or ''))}</p>
        </article>"""
        for t in provider.get("completed_tasks") or []
    ) or "<p class='empty'>در این بازه وظیفه تکمیل‌شده‌ای برای این فرد نیست.</p>"
    done_rows = "".join(
        f"""<tr>
          <td>{escape(t.get('title') or '')}</td>
          <td>{escape(t.get('priority_fa') or t.get('priority') or '')}</td>
          <td>{escape(t.get('actual_work_time_fa') or '—')}</td>
          <td class="muted">{escape(_fa_when(t.get('finished_at') or ''))}</td>
        </tr>"""
        for t in provider.get("completed_tasks") or []
    ) or "<tr><td colspan='4' class='muted'>در این بازه وظیفه تکمیل‌شده‌ای برای این فرد نیست</td></tr>"
    follow_cards = "".join(
        f"""<article class="item">
          <header>
            <strong>{escape(f.get('customer_name') or '')}</strong>
            <span class="pill">{escape(f.get('customer_kind') or '')}</span>
            <span class="pill {escape(f.get('status') or '')}">{escape(f.get('status_fa') or '')}</span>
          </header>
          <p class="meta">{escape(f.get('channel_fa') or '')} · {escape(f.get('customer_city') or '')}</p>
          <h3>{escape(f.get('title') or '')}</h3>
          {f"<p>{escape(f.get('happened'))}</p>" if f.get("happened") else ""}
          {f"<p class='remain'>باقی‌مانده: {escape(f.get('remaining'))}</p>" if f.get("remaining") else ""}
        </article>"""
        for f in provider.get("follow_ups") or []
    ) or "<p class='empty'>پیگیری خود این فرد در این بازه ثبت نشده است.</p>"
    member_cards = []
    for m in members:
        dailies = m.get("daily_reports") or ([m["daily_report"]] if m.get("daily_report") else [])
        if dailies:
            report = (
                f"<div class='daily-bar'><span class='muted'>{fa_num(len(dailies))} روز گزارش در این بازه</span>"
                "<button type='button' class='link no-print' data-toggle-days>باز کردن همه</button></div>"
                f"<div class='days'>{''.join(_daily_block(r) for r in dailies)}</div>"
            )
        else:
            report = "<p class='empty'>در این بازه گزارش روزانه‌ای ثبت نشده است.</p>"

        def _task_item(t: dict) -> str:
            who = ""
            if t.get("relation") == "referred" and t.get("assigned_to_name"):
                who = f" · ارجاع به {escape(t.get('assigned_to_name') or '')}"
            return (
                f"<li>{escape(t.get('title') or '')} "
                f"<span class='muted'>({escape(t.get('status_fa') or '')} · {escape(t.get('actual_work_time_fa') or '—')}{who})</span></li>"
            )

        assigned_tasks = [t for t in (m.get("tasks") or []) if t.get("relation") != "referred"]
        referred_tasks = [t for t in (m.get("tasks") or []) if t.get("relation") == "referred"]
        tasks = "".join(_task_item(t) for t in assigned_tasks) or "<li class='muted'>وظیفه‌ای در این بازه نیست</li>"
        referred = "".join(_task_item(t) for t in referred_tasks) or "<li class='muted'>ارجاعی در این بازه نیست</li>"
        member_cards.append(f"""
        <article class="item">
          <header>
            <h2>{escape(m['full_name'])}</h2>
            <p class="meta">{escape(m.get('job_title') or '')} · {escape(m.get('department') or '')}</p>
          </header>
          <div class="kpis">
            <span>وظایف: {fa_num(m['stats']['total_tasks'])}</span>
            <span>تکمیل: {fa_num(m['stats']['completed_tasks'])}</span>
            <span>زمان کار: {escape(fa_duration(m['stats']['active_time_seconds']))}</span>
          </div>
          <h3>گزارش کار روزانه</h3>
          {report}
          <h3>وظایف این فرد</h3>
          <ul>{tasks}</ul>
          <h3>کارهای ارجاع‌شده</h3>
          <ul>{referred}</ul>
        </article>
        """)
    return f"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"/>
<title>{escape(heading)} | شاتوفلو</title>
<link rel="stylesheet" href="/fonts/vazirmatn.css"/>
<style>
  :root {{
    --ink:#1A1512; --muted:#4A433C; --teal:#1F8F82; --teal-s:#E7F4F1;
    --bg:#F3EEE8; --card:#FFFcf8; --line:#D9D0C6;
  }}
  * {{ box-sizing:border-box; }}
  html, body {{ margin:0; padding:0; }}
  body {{
    font-family: Vazirmatn, Tahoma, sans-serif;
    background: var(--bg); color: var(--ink);
    font-size: 16px; line-height: 1.7;
    padding: max(16px, env(safe-area-inset-top, 0px)) max(16px, env(safe-area-inset-right, 0px)) max(24px, env(safe-area-inset-bottom, 0px)) max(16px, env(safe-area-inset-left, 0px));
  }}
  .wrap {{ width: min(100%, 40rem); margin: 0 auto; }}
  @media (min-width: 900px) {{ .wrap {{ width: min(100%, 56rem); }} }}
  header.brand {{ display:flex; flex-direction:column; gap:8px; margin-bottom:20px; }}
  h1 {{ margin:0; font-size: clamp(1.25rem, 1.05rem + 1vw, 1.75rem); line-height:1.3; text-wrap:balance; }}
  h2 {{ margin:0 0 10px; font-size:1.05rem; }}
  h3 {{ margin:8px 0 6px; font-size:1rem; }}
  .meta {{ color:var(--muted); font-size:0.95rem; }}
  .stats {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; margin: 0 0 22px; }}
  @media (min-width: 720px) {{ .stats {{ grid-template-columns:repeat(4,minmax(0,1fr)); }} }}
  .stat, .item {{ background:var(--card); border:1px solid var(--line); border-radius:16px; padding:16px; }}
  .stat b {{ display:block; font-size:1.35rem; color:var(--teal); }}
  .section {{ margin: 24px 0 12px; }}
  .stack {{ display:grid; gap:10px; }}
  table {{ width:100%; border-collapse:collapse; }}
  th, td {{ text-align:right; padding:12px; border-bottom:1px solid var(--line); font-size:0.95rem; }}
  th {{ background:var(--teal-s); color:var(--muted); font-size:0.85rem; }}
  .table-wrap {{ display:none; border:1px solid var(--line); border-radius:16px; overflow:hidden; background:var(--card); }}
  @media (min-width: 720px) {{
    .cards-only {{ display:none; }}
    .table-wrap {{ display:block; }}
  }}
  .empty, .muted {{ color:var(--muted); }}
  .pill {{ display:inline-flex; align-items:center; border-radius:999px; padding:2px 8px; font-size:0.75rem; background:var(--teal-s); color:var(--teal); margin-inline-start:6px; }}
  .pill.overdue {{ background:#FDE8E8; color:#8A1F16; }}
  .pill.done {{ background:#E7F8EF; color:#027A48; }}
  .remain {{ background:#FFF4D6; border-radius:10px; padding:8px 10px; }}
  pre {{ white-space:pre-wrap; overflow-wrap:anywhere; background:#F7F3EE; padding:12px; border-radius:12px; font: inherit; }}
  .daily-bar {{ display:flex; align-items:center; justify-content:space-between; gap:8px; margin:0 0 8px; font-size:0.9rem; }}
  .link {{ appearance:none; border:0; background:none; color:var(--teal); font:inherit; font-weight:700; cursor:pointer; min-height:44px; padding:0 4px; }}
  .days {{ display:grid; gap:8px; margin:0 0 12px; }}
  .day {{ background:#F7F3EE; border:1px solid var(--line); border-radius:12px; }}
  .day > summary {{ list-style:none; cursor:pointer; display:grid; gap:4px; padding:12px; min-height:44px; }}
  .day > summary::-webkit-details-marker {{ display:none; }}
  .day > summary:focus-visible {{ outline:2px solid var(--teal); outline-offset:2px; border-radius:12px; }}
  .day-head {{ display:flex; flex-wrap:wrap; align-items:baseline; justify-content:space-between; gap:4px 12px; }}
  .day-head .muted {{ font-size:0.85rem; }}
  .day-summary {{ color:var(--muted); font-size:0.95rem; overflow-wrap:anywhere; display:-webkit-box; -webkit-line-clamp:2; -webkit-box-orient:vertical; overflow:hidden; }}
  .day-toggle {{ color:var(--teal); font-weight:700; font-size:0.9rem; }}
  .day .close-label, .day[open] .open-label, .day[open] .day-summary {{ display:none; }}
  .day[open] .close-label {{ display:inline; }}
  .report-text {{ padding:0 12px 12px; margin:0; direction:rtl; unicode-bidi:plaintext; text-align:right; white-space:pre-wrap; overflow-wrap:anywhere; line-height:1.9; }}
  ul {{ padding-inline-start:1.15rem; }}
  .kpis {{ display:flex; gap:12px; flex-wrap:wrap; margin:12px 0; font-size:0.95rem; }}
  .actions {{ margin: 8px 0 20px; }}
  .btn {{ appearance:none; border:0; background:var(--teal); color:#fff; border-radius:12px; padding:12px 16px; font: inherit; font-weight:700; cursor:pointer; min-height:44px; min-width:44px; }}
  .btn:focus-visible {{ outline:2px solid var(--ink); outline-offset:2px; }}
  @page {{ size: A4; margin: 14mm; }}
  @media print {{
    body {{ background:#fff; padding:0; }}
    .no-print {{ display:none !important; }}
    .item, .stat, table, .day {{ break-inside: avoid; }}
    .item:has(.days) {{ break-inside: auto; }}
    .table-wrap {{ display:block; }}
    .cards-only {{ display:none; }}
    .day-toggle {{ display:none; }}
  }}
</style>
</head>
<body>
  <div class="wrap">
    <header class="brand">
      <h1>{escape(heading)}</h1>
      <p class="meta">{escape(title)} · {escape(subject_name)}</p>
    </header>
    <div class="actions no-print">
      <button class="btn" type="button" onclick="window.print()">چاپ یا ذخیره PDF</button>
    </div>
    <section class="stats" aria-label="خلاصه">
      <div class="stat"><b>{fa_num(provider.get('completed_count') or ts['total_completed'])}</b>تسک انجام‌شده</div>
      <div class="stat"><b>{fa_num(provider.get('follow_count') or 0)}</b>پیگیری خود فرد</div>
      <div class="stat"><b>{fa_num(provider.get('customer_count') or 0)}</b>پزشک / کلینیک</div>
      <div class="stat"><b>{escape(ts['total_active_time_fa'])}</b>{escape(work_label)}</div>
    </section>
    <section class="section">
      <h2>تسک‌های انجام‌شده</h2>
      <div class="stack cards-only">{done_cards}</div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>عنوان</th><th>اولویت</th><th>زمان کار</th><th>پایان</th></tr></thead>
          <tbody>{done_rows}</tbody>
        </table>
      </div>
    </section>
    <section class="section">
      <h2>پیگیری‌های خود این فرد</h2>
      <div class="stack">{follow_cards}</div>
    </section>
    <section class="section">
      <h2>{escape(work_section)}</h2>
      <div class="stack">{''.join(member_cards)}</div>
    </section>
  </div>
  <script>
    document.querySelectorAll('[data-toggle-days]').forEach(function (btn) {{
      btn.addEventListener('click', function () {{
        var days = btn.closest('.item').querySelectorAll('details.day');
        var openAll = Array.prototype.some.call(days, function (d) {{ return !d.open; }});
        days.forEach(function (d) {{ d.open = openAll; }});
        btn.textContent = openAll ? 'بستن همه' : 'باز کردن همه';
      }});
    }});
    window.addEventListener('beforeprint', function () {{
      document.querySelectorAll('details.day').forEach(function (d) {{ d.open = true; }});
    }});
  </script>
</body>
</html>"""


def _render_customer_html(report: dict, requester: Employee) -> str:
    c = report.get("customer") or {}
    follows = c.get("follow_ups") or []
    follow_html = "".join(
        f"""<article class="follow">
          <header><strong>{escape(f.get('title') or '')}</strong>
            <span class="pill">{escape(f.get('channel_label') or f.get('channel') or '')}</span>
            <span class="pill">{escape(FOLLOW_STATUS_FA.get(f.get('status'), f.get('status') or ''))}</span>
          </header>
          <p>{escape((f.get('happened') or f.get('notes') or '').strip() or '—')}</p>
          {f"<p class='remain'>باقی‌مانده: {escape(f.get('remaining'))}</p>" if f.get('remaining') else ""}
        </article>"""
        for f in follows
    ) or "<p class='muted'>پیگیری ثبت نشده است.</p>"
    works = "".join(
        f"<li>{escape(w.get('title') or '')} <span class='muted'>({escape(w.get('status') or '')})</span></li>"
        for w in (c.get("works") or [])
    ) or "<li class='muted'>کار مرتبطی نیست</li>"
    return f"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"/>
<title>گزارش {escape(c.get('name') or '')} | شاتوفلو</title>
<link rel="stylesheet" href="/fonts/vazirmatn.css"/>
<style>
  :root {{ --ink:#151C1F; --muted:#5b6b73; --teal:#32B8A6; --bg:#F5F8F7; --card:#fff; --line:#d7e4e0; }}
  * {{ box-sizing:border-box; }}
  body {{ font-family: Vazirmatn, Tahoma, sans-serif; background:var(--bg); color:var(--ink); margin:0; padding:20px; line-height:1.85; }}
  .wrap {{ max-width:800px; margin:0 auto; }}
  h1 {{ font-size:clamp(18px,4vw,26px); margin:0 0 6px; }}
  .card, .follow {{ background:var(--card); border:1px solid var(--line); border-radius:18px; padding:16px; margin-bottom:12px; }}
  .meta {{ color:var(--muted); font-size:13px; }}
  .pill {{ display:inline-flex; border-radius:999px; padding:2px 8px; font-size:11px; background:#eef7f5; color:#1F8F82; margin-inline-start:6px; }}
  .remain {{ background:#fff8e8; border-radius:10px; padding:8px 10px; }}
  .btn {{ appearance:none; border:0; background:var(--teal); color:#fff; border-radius:12px; padding:12px 16px; font:inherit; font-weight:700; min-height:44px; }}
  @media print {{ .no-print {{ display:none !important; }} body {{ background:#fff; padding:0; }} }}
</style>
</head>
<body>
  <div class="wrap">
    <p class="no-print"><button class="btn" onclick="window.print()">چاپ / ذخیره HTML</button></p>
    <div class="card">
      <h1>{escape(c.get('kind_label') or 'پرونده')} «{escape(c.get('name') or '')}»</h1>
      <p class="meta">{escape(c.get('status_label') or '')} · {escape(c.get('phone') or 'بدون شماره')} · {escape(c.get('city') or '')} {escape(c.get('neighborhood') or '')}</p>
      <p class="meta">مسئول: {escape(c.get('owner_name') or '—')} · تهیه‌کننده: {escape(requester.full_name)}</p>
      <p>{escape(report.get('summary') or '')}</p>
    </div>
    <h2>پیگیری‌ها</h2>
    {follow_html}
    <h2>کارهای مرتبط</h2>
    <div class="card"><ul>{works}</ul></div>
  </div>
</body>
</html>"""


def export_excel_bytes(data: dict) -> bytes:
    from io import BytesIO
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "گزارش تیم"
    ws.append(["بازه گزارش", data.get("date_label") or "—"])
    ws.append([])
    ws.append(["نام", "واحد", "وضعیت حضور", "وظایف", "تکمیل", "زمان کار (ثانیه)", "گزارش روزانه"])
    for m in data.get("members") or []:
        reports = m.get("daily_reports") or ([m.get("daily_report")] if m.get("daily_report") else [])
        daily_text = "\n\n".join(
            f"{(r or {}).get('report_date_fa') or (r or {}).get('report_date') or ''} — ثبت {(r or {}).get('created_at_fa') or ''}\n{(r or {}).get('summary') or _report_plain((r or {}).get('work_report_text') or '')}".strip()
            for r in reports if r
        )
        ws.append([
            m.get("full_name"),
            m.get("department"),
            m.get("presence", {}).get("status"),
            m.get("stats", {}).get("total_tasks"),
            m.get("stats", {}).get("completed_tasks"),
            m.get("stats", {}).get("active_time_seconds"),
            daily_text,
        ])
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
