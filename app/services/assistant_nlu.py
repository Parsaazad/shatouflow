"""Manager assistant v6: LLM structured extraction (function calling, strict schema) + deterministic resolution and real DB queries.

The model only *labels* the message (intents, names as spoken, short titles, date expressions).
Names, dates, permissions and every number in an answer come from server code and the database.
If the model is unavailable the caller falls back to the rule-based path.
"""

from __future__ import annotations

import difflib
import json
import os
import re
from datetime import date, datetime, timedelta, timezone

from ..timeutil import TEHRAN, fa_jalali_date, fa_num, gregorian_to_jalali, utcnow
from .task_batch import (
    BRANDS, PRI_FA, WEEKDAYS, _can_assign, _due_from_phrase, _due_labels, _exact_person, clean_task_title,
    duplicate_warnings, jalali_to_gregorian, people_index, present_tasks, speech_summary,
)
from .voice_commands import _DEPTS, _load_followups, norm, parse_date_range, resolve_person

VERSION = "assistant-v6.5.3"
MODEL = os.environ.get("ASSISTANT_NLU_MODEL", "gpt-4.1-mini")
INTENTS = [
    "create_tasks", "person_activity", "calls_followups", "overdue_tasks", "missing_reports", "last_contact",
    "orders_count", "hours_worked", "kpis", "team_ranking", "brand_interest", "correction", "chit_chat", "other",
]
BRAND_IDS = ["", "shatou", "aiser", "ossteo", "flotecno"]
BRAND_FA = {b[0]: b[1] for b in BRANDS}
DEPT_EN = sorted(set(_DEPTS.values()))
DEPT_FA = {v: k for k, v in _DEPTS.items()}
CHANNEL_FA = {"call": "تماس", "visit": "ویزیت", "whatsapp": "پیام‌رسان", "messenger": "پیام‌رسان", "meeting": "جلسه",
              "sms": "پیامک", "email": "ایمیل", "other": "سایر"}
ADMIN_ROLES = {"admin", "super_admin", "manager"}
DEPT_SYN = {
    "Sales": {"sales", "فروش", "واحد فروش", "تیم فروش"},
    "Marketing": {"marketing", "بازاریابی", "مارکتینگ", "تبلیغات"},
    "Technical": {"technical", "فنی", "it", "آی تی", "تکنیکال", "برنامه نویسی"},
    "Finance": {"finance", "مالی", "حسابداری"},
    "Operations": {"operations", "عملیات", "عملیاتی"},
    "Commerce": {"commerce", "تجارت", "بازرگانی"},
    "Administration": {"administration", "اداری"},
    "Human Resources": {"human resources", "منابع انسانی", "hr"},
    "Design": {"design", "طراحی", "گرافیک"},
    "Management": {"management", "مدیریت"},
    "Support": {"support", "پشتیبانی"},
}


def dept_matches(value: str, canonical: str) -> bool:
    v = norm(value or "")
    if not v or not canonical:
        return False
    names = {norm(x) for x in DEPT_SYN.get(canonical, set())} | {norm(canonical)}
    return v in names


def dept_members(roster: list[dict], canonical: str) -> list[dict]:
    return [p for p in roster if dept_matches(p.get("department") or "", canonical)]

TOOL = {
    "type": "function",
    "function": {
        "name": "route_message",
        "description": "Structured reading of one Persian manager message for the ShatouFlow work assistant.",
        "strict": True,
        "parameters": {
            "type": "object",
            "additionalProperties": False,
            "required": ["intents"],
            "properties": {
                "intents": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["type", "tasks", "people", "all_people", "department", "period", "customer", "brand", "status_filter", "metric", "order", "breakdown", "reply"],
                        "properties": {
                            "type": {"type": "string", "enum": INTENTS},
                            "tasks": {
                                "type": "array",
                                "items": {
                                    "type": "object",
                                    "additionalProperties": False,
                                    "required": ["assignees", "target", "department", "title", "due_text", "due_date", "due_time", "priority", "customer", "brand"],
                                    "properties": {
                                        "assignees": {"type": "array", "items": {"type": "string"}},
                                        "target": {"type": "string", "enum": ["people", "all", "department", "self"]},
                                        "department": {"type": "string", "enum": [""] + DEPT_EN},
                                        "title": {"type": "string"},
                                        "due_text": {"type": "string"},
                                        "due_date": {"type": "string"},
                                        "due_time": {"type": "string"},
                                        "priority": {"type": "string", "enum": ["Low", "Medium", "High", "Urgent", "Critical"]},
                                        "customer": {"type": "string"},
                                        "brand": {"type": "string", "enum": BRAND_IDS},
                                    },
                                },
                            },
                            "people": {"type": "array", "items": {"type": "string"}},
                            "all_people": {"type": "boolean"},
                            "department": {"type": "string", "enum": [""] + DEPT_EN},
                            "period": {"type": "string"},
                            "customer": {"type": "string"},
                            "brand": {"type": "string", "enum": BRAND_IDS},
                            "status_filter": {"type": "string", "enum": ["", "done", "overdue", "scheduled"]},
                            "metric": {"type": "string", "enum": ["", "activity", "followups", "reports", "tasks_done", "hours", "overdue"]},
                            "order": {"type": "string", "enum": ["", "asc", "desc"]},
                            "breakdown": {"type": "string", "enum": ["", "per_day", "compare_previous", "none_only"]},
                            "reply": {"type": "string"},
                        },
                    },
                },
            },
        },
    },
}

SYSTEM = """ROLE: you are the language-understanding layer of the ShatouFlow manager assistant and reporting assistant. You never write the answer and never state facts or numbers: the server answers every question from the real database. Your only job is to label the message precisely so the right database report runs. Do not invent people, customers, dates or numbers; copy names and time words as spoken. A message that gives or lists work for people is create_tasks; only a QUESTION about past/current work is a report intent. Prefer a report intent over chit_chat/other for such questions.

You read ONE Persian message (typed or speech-to-text, often colloquial, fragmented, noisy, with fillers like اممم/چیز/یعنی) from a manager of the ShatouFlow work app, and call route_message. Never answer from your own knowledge: the server answers from the database.

Intents (a message may contain several; keep their order; output one intent per request, e.g. a task plus "بگو آخرین بار کی باهاش حرف زدیم" = create_tasks + last_contact):
- create_tasks: assign/define/send work to people ("به X بگو ...", "برای X یه تسک بزن", "X فردا تماس بگیره", "X. تماس. فردا."). One tasks[] item per distinct job. People who get the SAME job go in one item's assignees. Different jobs for different people = separate items. "هر سه تا"/"هر کدوم"/"همه‌شون" after names = the same job for each named person.
  title: short clean Persian noun phrase of the job, never a verb remnant, never command words (ایجاد کن، بساز، بزن، بده، ثبت کن، تسک، وظیفه، بگو، انجام بده), never the assignee's name. Turn verbs into nouns: "تماس بگیره با دکتر احمدی"→"تماس با دکتر احمدی", "گزارش هفتگی بنویسه"→"نوشتن گزارش هفتگی", "پیگیری کلینیک نور رو انجام بده"→"پیگیری کلینیک نور", "فردا ساعت ۱۰ جلسه دارن"→"جلسه ساعت ۱۰", "اسمش رو بذار بررسی موجودی شاتو"→"بررسی موجودی شاتو", "گزارش‌هاشون رو بفرستن"→"ارسال گزارش". A bare customer like "وظیفه دکتر معتمدی" → "پیگیری دکتر معتمدی". A bare "یه وظیفه تماس" → "تماس". A bare list "نام کامل + کار" without any question word (e.g. "پارسا یگانه تماس دکتر معتمدی ارشیا خوبرو ویزیت دکتر احمدی") is create_tasks with one item per person.
  assignees: names exactly as said (first name alone is fine). target: "people" normally; "self" when for من/خودم or nobody named; "all" for همه/کل تیم/همه بچه‌ها; "department" for a unit (تیم فروش/واحد مالی/بچه‌های بازاریابی) with department set (Sales, Marketing, Commerce, Administration, Finance, Human Resources, Technical, Design, Management, Operations, Support).
  due_text: the deadline words exactly as said ("فردا ساعت ۱۰", "تا شنبه", "آخر هفته", "۲۵ مهر") or "". due_date: the same as Gregorian YYYY-MM-DD using the calendar given, or "". due_time: "HH:MM" 24h if an hour is said, else "".
  priority: Urgent for فوری/اورژانسی/همین الان, Critical for بحرانی, High for مهم/اولویت بالا, Low for اولویت کم, else Medium.
  customer: doctor/clinic named in the job ("دکتر معتمدی", "کلینیک نور") or "". brand: shatou/aiser/ossteo/flotecno if mentioned (شاتو، آیزر/آیسر، استئو/بایونیکس، فلوتکنو).
  Reminders for the speaker ("یادم باشه/یادم بنداز فردا ... کنم") are create_tasks with target "self". Problem reports addressed to a person ("ماهان بحرانی: دیتابیس از دسترس خارج شده") are create_tasks for that person (title like "رفع مشکل دیتابیس", priority from the words).
- person_activity: what someone did / work report / "X دیروز چیکار کرد" / "X این هفته چه کارایی کرد".
- calls_followups: follow-ups, calls, visits, contacts by people in a period ("X به کیا زنگ زد", "چه کسانی پیگیری انجام دادن", "پیگیری‌های امروز", "X کدوم دکترها رو ویزیت کرد"). "پیگیری‌های انجام شده توسط هر نفر" is calls_followups with all_people. Overdue FOLLOW-UPS ("پیگیری‌های معوق", "پیگیری‌های عقب افتاده X") are calls_followups with status_filter "overdue" (not overdue_tasks); "scheduled" for upcoming follow-ups.
- overdue_tasks: late/overdue/عقب‌افتاده/دیرکرد TASKS only — never follow-ups ("پیگیری‌های معوق" is calls_followups) — (of a person, a department or the team), incl. "کی کار عقب افتاده داره؟" (a list). Use team_ranking metric overdue only when a ranking word (بیشترین/کمترین/رتبه) is said.
- missing_reports: who has not submitted the daily report (گزارش روزانه نداده/نفرستاده) for ONE day (today/yesterday/a date). For a multi-day period (این هفته، هفت روز گذشته) use team_ranking metric reports breakdown none_only.
- last_contact: about ONE doctor/clinic: last time we contacted/followed it, or since when it has not been followed ("آخرین بار کی با دکتر X تماس گرفتیم؟", "دکتر X از کی پیگیری نشده؟").
- orders_count: number of orders, optionally by brand and period.
- hours_worked: hours/time worked by people in a period.
- team_ranking: rankings / comparisons / "who did least or most" / per-person-per-day / who did NOT do something / trend vs previous period. metric: activity (overall work, کارکرد کلی, فعالیت, default), followups (پیگیری/تماس/ویزیت), reports (گزارش روزانه), tasks_done (وظیفه/تسک تمام‌شده), hours (ساعت کار/زمان), overdue (کارهای عقب‌افتاده/معوق, e.g. "کی بیشترین کار عقب‌افتاده رو داره"). order: asc for کمترین/کمتر/ضعیف‌ترین/از همه کمتر, desc for بیشترین/بهترین/فعال‌ترین/رتبه‌بندی/مقایسه. breakdown: per_day for "هر روز"/"روزبه‌روز"/"به تفکیک روز"; compare_previous for "نسبت به هفته قبل"/"مقایسه با هفته پیش"/روند/پیشرفت; none_only whenever the question asks WHO HAS ZERO / NOT DONE something (هیچ ... نداشتن/نکردن/ندادن, "کی هیچ پیگیری نداشته"/"چه کسانی گزارش ندادن این هفته"/"کیا هیچ کاری نکردن"; else "". all_people=true unless names or a unit are given. Questions about exactly ONE named person's own list (what X did) stay person_activity/calls_followups; a single-day "who has not submitted today's report" stays missing_reports.
- kpis: overall numbers / وضعیت کلی / اوضاع کلی شرکت / داشبورد / آمار.
- brand_interest: a doctor/clinic wants/likes/asked for a brand ("دکتر معتمدی آیزر می‌خواد", "کلینیک نور به شاتو علاقه داره"). customer + brand required. This is NOT a task. If the same message also asks someone to do something, output BOTH intents (brand_interest and create_tasks).
- correction: changing or extending the previous preview, including "یکی هم برای X اضافه کن" / "یه دونه هم برای X اضافه کن" ("نه مال رضا رو بکن شنبه", "دومی رو حذف کن", "اولویت سارا رو بالا کن", "یکی هم برای علی اضافه کن").
- chit_chat: greetings/thanks/small talk/questions about you; put a short friendly Persian reply in reply.
- other: anything else (out of scope); reply = one short Persian sentence saying what you can do.

For query intents: people = names as said; all_people=true for همه/تیم/چه کسانی/کیا/کی with no name; department if a unit is named; period = the time words exactly as said ("دیروز", "هفت روز گذشته", "سه هفته پیش سه‌شنبه", "این ماه", "این هفته") or "". Never put words like نداده/کیا/چه کسانی/تیم in people.
metric/order/breakdown are "" for every intent except team_ranking.
Ask nothing back: if a name is unclear just copy it; the server will ask the clarifying question.
Fill every field; use "" / [] / false when not applicable. reply is "" except for chit_chat/other."""


def _today() -> date:
    return datetime.now(TEHRAN).date()


def _calendar(today: date) -> str:
    lines = []
    for off in range(-1, 15):
        d = today + timedelta(days=off)
        jy, jm, jd = gregorian_to_jalali(d.year, d.month, d.day)
        lines.append(f"{d.isoformat()}={WEEKDAYS[d.weekday()]} {jm}/{jd}")
    return "; ".join(lines)


def _call_model(text: str, context: str) -> dict | None:
    """One cheap structured call. Returns parsed arguments or None."""
    from ..config import settings
    import httpx

    key = settings.openai_api_key
    if not key:
        return None
    payload = {
        "model": MODEL,
        "temperature": 0,
        "max_tokens": 900,
        "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": context + "\n\nMessage:\n<<<\n" + text[:1500] + "\n>>>"}],
        "tools": [TOOL],
        "tool_choice": {"type": "function", "function": {"name": "route_message"}},
    }
    from .llm import openai_http_client
    with openai_http_client(25) as client:
        res = client.post("https://api.openai.com/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, json=payload)
        res.raise_for_status()
        body = res.json()
    calls = body["choices"][0]["message"].get("tool_calls") or []
    if not calls:
        return None
    args = json.loads(calls[0]["function"]["arguments"])
    args["_usage"] = body.get("usage") or {}
    return args


def model_context(roster: list[dict], actor, today: date) -> str:
    jy, jm, jd = gregorian_to_jalali(today.year, today.month, today.day)
    people = "\n".join(f"- {p['name']}" + (f" ({p['department']})" if p.get("department") else "") for p in roster[:300])
    return (
        f"Today: {WEEKDAYS[today.weekday()]} {jy}/{jm:02d}/{jd:02d} = {today.isoformat()} (Asia/Tehran). Weeks start on شنبه.\n"
        f"Speaker (manager): {actor.full_name}\n"
        f"Departments: {', '.join(DEPT_EN)}\n"
        f"Active users:\n{people}\n\nCalendar (gregorian = weekday jalali):\n{_calendar(today)}"
    )


# ------------------------------------------------------------------ helpers

def _roster(db) -> list[dict]:
    from ..models import Employee
    rows = db.query(Employee).filter(Employee.is_active.is_(True), Employee.status == "active").all()
    return people_index([{
        "id": e.id, "name": e.full_name, "department": e.department or "", "active": True, "manager_id": e.manager_id or "",
    } for e in rows])


def _fa_digits(text) -> str:
    return str(text).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def parse_time(text: str) -> str:
    n = norm(text)
    m = re.search(r"ساعت\s*(\d{1,2})(?:\s*[:٫.]\s*(\d{1,2}))?(?:\s*و\s*(نیم|ربع))?", n)
    if not m:
        m = re.search(r"(?<!\d)(\d{1,2}):(\d{2})(?!\d)", n)
        if not m:
            return ""
    h = int(m.group(1))
    mi = int(m.group(2)) if m.lastindex and m.lastindex >= 2 and m.group(2) else 0
    if m.lastindex and m.lastindex >= 3 and m.group(3):
        mi = 30 if m.group(3) == "نیم" else 15
    if re.search(r"عصر|بعد\s*از\s*ظهر|بعدازظهر|شب", n) and h < 12:
        h += 12
    elif 1 <= h <= 6 and not re.search(r"صبح|بامداد", n):
        h += 12  # office hours: "ساعت ۲" means 14:00
    if h > 23 or mi > 59:
        return ""
    return f"{h:02d}:{mi:02d}"


def resolve_due(due_text: str, due_date: str, due_time: str, today: date) -> tuple[date | None, str]:
    text = due_text or ""
    n = norm(text)
    day = None
    if n:
        if "امروز" in n or "الان" in n or "امشب" in n:
            day = today
        else:
            day = _due_from_phrase(text, today)
    if day is None and re.fullmatch(r"\d{4}-\d{2}-\d{2}", due_date or ""):
        try:
            cand = date.fromisoformat(due_date)
            if today <= cand <= today + timedelta(days=400):
                day = cand
        except ValueError:
            pass
    tm = parse_time(text) or (due_time if re.fullmatch(r"\d{2}:\d{2}", due_time or "") else "")
    if tm and day is None:
        day = today
    return day, tm


_RECENT_WEEK = re.compile(r"(?:(?:یک|یه|1)[\s\u200c]*)?هفته[\s\u200c]*(?:ی|ای|ه)?[\s\u200c]*(?:اخیر|جاری[\s\u200c]*اخیر)|اخیرا|اخیراً|این[\s\u200c]*(?:چند[\s\u200c]*وقت|مدت|روزها|روزا|اواخر)|تازگی|این[\s\u200c]*(?:یک|یه)[\s\u200c]*هفته")
_RECENT_MONTH = re.compile(r"(?:(?:یک|یه|1)[\s\u200c]*)?ماه[\s\u200c]*(?:ی|ه)?[\s\u200c]*اخیر|سی[\s\u200c]*روز[\s\u200c]*(?:اخیر|گذشته)")


def resolve_period(expr: str, today: date, default: tuple[date, date]) -> tuple[date, date]:
    n = norm(expr or "")
    if not n:
        return default
    if n == "__7d__" or _RECENT_WEEK.search(n):
        return today - timedelta(days=6), today
    if _RECENT_MONTH.search(n):
        return today - timedelta(days=29), today
    if re.search(r"این\s*ماه|ماه\s*جاری", n):
        jy, jm, _ = gregorian_to_jalali(today.year, today.month, today.day)
        return jalali_to_gregorian(jy, jm, 1), today
    if re.search(r"اول\s*هفته|ابتدای\s*هفته", n):
        return today - timedelta(days=(today.weekday() - 5) % 7), today
    if re.search(r"امسال", n):
        jy, _, _ = gregorian_to_jalali(today.year, today.month, today.day)
        return jalali_to_gregorian(jy, 1, 1), today
    got = parse_date_range(expr, today)
    return got or default


def _span(start: date, end: date) -> str:  # noqa: D401
    if start == end:
        return f"{WEEKDAYS[start.weekday()]} {fa_jalali_date(start.isoformat())}"
    return f"{fa_jalali_date(start.isoformat())} تا {fa_jalali_date(end.isoformat())}"


def _bounds(start: date, end: date) -> tuple[datetime, datetime]:
    a = datetime.combine(start, datetime.min.time()).replace(tzinfo=TEHRAN)
    b = datetime.combine(end + timedelta(days=1), datetime.min.time()).replace(tzinfo=TEHRAN)
    return a.astimezone(timezone.utc), b.astimezone(timezone.utc)


def _aware(dt):
    if dt is None:
        return None
    if isinstance(dt, str):
        try:
            dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _tehran_date(dt) -> date | None:
    dt = _aware(dt)
    return dt.astimezone(TEHRAN).date() if dt else None


def _fa_dt(dt) -> str:
    dt = _aware(dt)
    if not dt:
        return ""
    t = dt.astimezone(TEHRAN)
    return f"{WEEKDAYS[t.weekday()]} {fa_jalali_date(t.date().isoformat())} ساعت {_fa_digits(f'{t.hour:02d}:{t.minute:02d}')}"


def _hours(seconds: float) -> str:
    total = int(round(seconds / 60))
    h, m = divmod(total, 60)
    if h and m:
        return f"{fa_num(h)} ساعت و {fa_num(m)} دقیقه"
    if h:
        return f"{fa_num(h)} ساعت"
    return f"{fa_num(m)} دقیقه"


_SELF = {"من", "خودم", "برای خودم", "به خودم", "خودمون"}
_NOT_NAME = {"نداده", "ندادن", "نفرستاده", "کیا", "کی", "چه کسانی", "تیم", "همه", "همه‌ی", "بچه‌ها", "هیچکس", "کسی"}


_PHON = str.maketrans({"ص": "س", "ث": "س", "ذ": "ز", "ض": "ز", "ظ": "ز", "ط": "ت", "ح": "ه", "غ": "ق", "ع": "ا", "آ": "ا", "ئ": "ی"})


def match_name(name: str, roster: list[dict]) -> list[dict]:
    hits = _exact_person(name, roster) or resolve_person(name, roster)
    if hits:
        return hits
    key = norm(name).translate(_PHON).replace("‌", "")
    if len(key) < 3:
        return []
    out = [p for p in roster if key in [t.translate(_PHON) for t in p["_tokens"]] or key == p["_n"].translate(_PHON)]
    if out:
        return out
    near = [p for p in roster if any(difflib.SequenceMatcher(None, key, t.translate(_PHON)).ratio() >= 0.8 for t in p["_tokens"])]
    return near


def _people_from_names(names: list[str], roster: list[dict], actor) -> tuple[list[dict], list[str]]:
    found, warns = [], []
    for raw in names or []:
        name = str(raw or "").strip()
        if not name or norm(name) in {norm(x) for x in _NOT_NAME}:
            continue
        if norm(name) in {norm(x) for x in _SELF}:
            me = next((p for p in roster if p["id"] == actor.id), None)
            if me:
                found.append(me)
            continue
        hits = match_name(name, roster)
        if len(hits) == 1:
            found.append(hits[0])
        elif hits:
            warns.append(f"برای «{name}» چند نفر پیدا شد: " + "، ".join(p["name"] for p in hits[:5]) + ". نام کامل را بگویید.")
        elif len(close := difflib.get_close_matches(norm(name), [p["_n"] for p in roster], n=2, cutoff=0.82)) == 1:
            guess = next(p for p in roster if p["_n"] == close[0])
            found.append(guess)
            warns.append(f"«{name}» را «{guess['name']}» در نظر گرفتم.")
        else:
            near = difflib.get_close_matches(norm(name), [p["_n"] for p in roster], n=3, cutoff=0.5)
            sug = "، ".join(p["name"] for p in roster if p["_n"] in near)
            warns.append(f"«{name}» در فهرست کاربران فعال پیدا نشد." + (f" نزدیک‌ترین: {sug}" if sug else ""))
    uniq = []
    for p in found:
        if p["id"] not in {u["id"] for u in uniq}:
            uniq.append(p)
    return uniq, warns


def _scope(intent: dict, roster: list[dict], actor) -> tuple[list[dict], list[str], str]:
    people, warns = _people_from_names(intent.get("people") or [], roster, actor)
    dept = intent.get("department") or ""
    if dept:
        members = dept_members(roster, dept)
        if not members:
            have = sorted({p.get("department") for p in roster if p.get("department")})
            return [], warns + [f"در سامانه کسی در واحد {DEPT_FA.get(dept, dept)} ثبت نشده است. واحدهای موجود: " + "، ".join(have)], ""
        return members, warns, f"واحد {DEPT_FA.get(dept, dept)}"
    if people:
        return people, warns, "، ".join(p["name"] for p in people)
    if warns and not intent.get("all_people"):
        return [], warns, ""
    return list(roster), warns, "همهٔ تیم"


def find_customer(db, name: str) -> tuple[object | None, list]:
    from ..models import Customer
    n = norm(name)
    if not n:
        return None, []
    rows = db.query(Customer).limit(5000).all()
    core = re.sub(r"^(?:دکتر|کلینیک|مطب|آقای|خانم)\s+", "", n).strip()
    exact = [c for c in rows if norm(c.name) == n]
    if len(exact) == 1:
        return exact[0], []
    core_toks = core.split()
    contains = [c for c in rows if core_toks and all(t in norm(c.name).split() for t in core_toks)]
    if len(contains) == 1:
        return contains[0], []
    pool = contains or rows
    scored = sorted(((difflib.SequenceMatcher(None, n, norm(c.name)).ratio(), c) for c in pool), key=lambda x: -x[0])
    if scored and scored[0][0] >= 0.97 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.08):
        return scored[0][1], []
    return None, [c for s, c in scored[:4] if s >= 0.45]


# ------------------------------------------------------------------ tasks

def _clean_title(title: str, customer: str) -> str:
    t = clean_task_title(title or "")
    t = re.sub(r"^(?:اسمش(?:\s*هم|\s*رو|\s*را)?\s*(?:بذار|بزار|بگذار)\s*)", "", t).strip()
    t = re.sub(r"\s+(?:رو|را)?\s*انجام(?:\s*بده|\s*بدن|\s*بدهد|\s*بدید)?$", "", t).strip()
    for pat, rep in ((r"^(.+?)\s+بنویس(?:ه|د|ن|ند|ید)?$", r"نوشتن \1"), (r"^(.+?)\s+(?:بفرست|ارسال\s*کن)(?:ه|د|ن|ند|ید)?$", r"ارسال \1")):
        t = re.sub(pat, rep, t)
    nt = norm(t)
    if customer and (nt == norm(customer) or re.fullmatch(r"(?:دکتر|کلینیک|مطب)\s+\S+(?:\s+\S+)?", nt)):
        t = f"پیگیری {t}"
    return _fa_digits(t.strip())[:200]


def resolve_tasks(actor, tasks: list[dict], roster: list[dict], today: date) -> tuple[list[dict], list[str]]:
    """Pure: model task items -> preview rows (names, dates, permissions). No DB."""
    items, warnings = [], []
    for t in tasks:
        title = _clean_title(t.get("title") or "", t.get("customer") or "")
        due, tm = resolve_due(t.get("due_text") or "", t.get("due_date") or "", t.get("due_time") or "", today)
        brand = t.get("brand") or ""
        target = t.get("target") or "people"
        dept = t.get("department") or ""
        members = []
        if target == "department" and dept:
            members = [{"spoken": p["name"], "matches": [p]} for p in dept_members(roster, dept) if p["id"] != actor.id]
            if not members:
                have = sorted({p.get("department") for p in roster if p.get("department")})
                warnings.append(f"در سامانه کسی در واحد {DEPT_FA.get(dept, dept)} ثبت نشده است. واحدهای موجود: " + "، ".join(have) + ". نام افراد را بگویید.")
        elif target == "all":
            members = [{"spoken": p["name"], "matches": [p]} for p in roster if p["id"] != actor.id]
        else:
            names = [n for n in (t.get("assignees") or []) if str(n).strip()]
            if target == "self" or not names:
                names = ["خودم"]
            for name in names:
                if norm(name) in {norm(x) for x in _SELF}:
                    me = next((p for p in roster if p["id"] == actor.id), None)
                    members.append({"spoken": "خودم", "matches": [me] if me else []})
                    continue
                hits = match_name(name, roster)
                members.append({"spoken": name, "matches": hits})
        for m in members:
            items.append({
                "spoken_name": m["spoken"], "matches": m["matches"], "title": title,
                "priority": t.get("priority") or "Medium", "due": due.isoformat() if due else "", "due_time": tm,
                "shared": len(members) > 1, "brand_id": brand, "brand_label": BRAND_FA.get(brand, ""),
                "customer_name": t.get("customer") or "",
            })
    from .task_batch import BATCH_MAX
    if len(items) > BATCH_MAX:
        warnings.append(f"حداکثر {fa_num(BATCH_MAX)} وظیفه در هر دستور ساخته می‌شود؛ {fa_num(len(items) - BATCH_MAX)} مورد کنار گذاشته شد.")
        items = items[:BATCH_MAX]
    rows = present_tasks({"tasks": items}, roster, today)
    for row, item in zip(rows, items):
        row["due_time"] = item.get("due_time") or ""
        if row["due_time"] and row.get("due_iso"):
            row["due_label"] = f"{row['due_label']} ساعت {_fa_digits(row['due_time'])}"
        if row.get("task_type") == "Unplanned Work" and re.search(r"تماس|زنگ", row.get("title") or ""):
            row["task_type"] = "Follow Up"
        person = next((p for p in roster if p["id"] == row.get("assignee_id")), None)
        if person and not _can_assign(actor, person):
            row.update(status="forbidden", blocked=True, message="اجازهٔ تخصیص به این فرد را ندارید.")
    return rows, warnings


def build_tasks(db, actor, text: str, tasks: list[dict], roster: list[dict], today: date) -> dict:
    from ..models import Conversation, Message, Task

    rows, warnings = resolve_tasks(actor, tasks, roster, today)
    since = utcnow() - timedelta(hours=24)
    existing = [(x.assigned_to_id, x.title) for x in db.query(Task).filter(Task.created_date >= since).all()]
    duplicate_warnings(rows, existing)
    conv = Conversation(user_id=actor.id, agent_name="assistant_batch", title="تخصیص وظیفه")
    db.add(conv)
    db.flush()
    msg = Message(conversation_id=conv.id, user_id=actor.id, role="assistant", content=text, msg_type="task_batch",
                  card_status="pending", task_data={"utterance": text, "tasks": rows, "committed": {}})
    db.add(msg)
    db.flush()
    return {"kind": "batch", "confirmation_id": msg.id, "summary": speech_summary(rows), "tasks": rows, "warnings": warnings}


# ------------------------------------------------------------------ queries

def q_person_activity(db, intent, roster, actor, today) -> str:
    from ..models import DailyWorkReport, Task, TimeEntry
    start, end = resolve_period(intent.get("period"), today, (today, today))
    people, warns, label = _scope(intent, roster, actor)
    if not people:
        return "\n".join(warns) or "کسی پیدا نشد."
    if len(people) > 20:
        warns = warns + [f"گزارش ۲۰ نفر اول نمایش داده شد ({_more(len(people), 20).replace('مورد', 'نفر')})."]
        people = people[:20]
    a, b = _bounds(start, end)
    out = [f"**کارکرد {label} — {_span(start, end)}**"] + warns
    tot = []
    for p in sorted(people, key=lambda x: _fa_key(x["name"])):
        entries = db.query(TimeEntry).filter(TimeEntry.employee_id == p["id"], TimeEntry.kind == "work",
                                             TimeEntry.started_at >= a, TimeEntry.started_at < b).all()
        secs = _union_entry_seconds(entries)  # v6.5: concurrent tasks counted once
        task_ids = {e.task_id for e in entries if e.task_id}
        worked = db.query(Task).filter(Task.id.in_(task_ids)).all() if task_ids else []
        done = [t for t in db.query(Task).filter(Task.assigned_to_id == p["id"], Task.status == "Done").all()
                if (d := _tehran_date(t.finished_at)) and start <= d <= end]
        follows = _load_followups(db, [p], start, end, "logged")
        reports = db.query(DailyWorkReport).filter(DailyWorkReport.user_id == p["id"],
                                                   DailyWorkReport.report_date >= start.isoformat(),
                                                   DailyWorkReport.report_date <= end.isoformat()).all()
        tot.append((p["name"], secs, len(done), len(follows), len(reports)))
        out.append(f"\n**{p['name']}**")
        out.append(f"- زمان کار ثبت‌شده: {_hours(secs)}" + (f" روی {fa_num(len(worked))} وظیفه" if worked else ""))
        if worked:
            out.append("- روی این‌ها کار کرد: " + _join_capped(t.title for t in worked))
        out.append(f"- وظایف تمام‌شده: {fa_num(len(done))}" + ((": " + _join_capped(t.title for t in done)) if done else ""))
        if follows:
            out.append(f"- پیگیری‌ها: {fa_num(len(follows))} — " + _join_capped(f"{r['customer']} ({CHANNEL_FA.get(r['channel'], r['channel'])})" for r in follows))
        else:
            out.append("- پیگیری ثبت‌شده‌ای ندارد.")
        if reports:
            snippet = re.sub(r"\s+", " ", reports[-1].work_report_text or "")[:220]
            out.append(f"- گزارش روزانه: ثبت شده ({fa_num(len(reports))} روز). «{snippet}»")
        else:
            out.append("- گزارش روزانه: ثبت نشده.")
    if len(tot) == 1:
        n_, sec_, d_, f_, r_ = tot[0]
        line = f"{n_}: {_hours(sec_)} کار ثبت‌شده، {fa_num(d_)} وظیفهٔ تمام‌شده، {fa_num(f_)} پیگیری، گزارش روزانه در {fa_num(r_)} روز."
    else:
        line = (f"جمع {fa_num(len(tot))} نفر: {_hours(sum(t[1] for t in tot))} کار، {fa_num(sum(t[2] for t in tot))} وظیفهٔ تمام‌شده، "
                f"{fa_num(sum(t[3] for t in tot))} پیگیری.")
    out.insert(1 + len(warns), line)
    return "\n".join(out)


LIST_CAP = 50
_FA_ABC = "ءآأاإبپتثجچحخدذرزژسشصضطظعغفقکكگلمنوؤهةیيئ"
_FA_ORD = {ch: i for i, ch in enumerate(_FA_ABC)}


def _fa_key(text) -> tuple:
    """Persian alphabetical order (پ چ ژ گ in their real place; plain codepoint order gets them wrong)."""
    return tuple(_FA_ORD.get(ch, 100 + ord(ch)) for ch in str(text or "").replace("\u200c", " "))



def _more(n_total: int, cap: int = LIST_CAP) -> str:
    return f"و {fa_num(n_total - cap)} مورد دیگر" if n_total > cap else ""


def _join_capped(names, cap: int = LIST_CAP) -> str:
    names = list(names)
    txt = "، ".join(names[:cap])
    more = _more(len(names), cap)
    return f"{txt} {more}" if more else txt


def _entry_seconds(e) -> float:
    if e.ended_at is None:
        st = _aware(e.started_at)
        return max(0.0, (utcnow() - st).total_seconds()) if st else 0.0
    return float(e.duration_seconds or (_aware(e.ended_at) - _aware(e.started_at)).total_seconds())


def _union_entry_seconds_by(entries, key) -> dict:
    """Per-group worked seconds where overlapping (concurrent) entries count once."""
    from ..domains.time_ledger import union_seconds_by
    return union_seconds_by(entries, key, now=utcnow())


def _union_entry_seconds(entries) -> float:
    return _union_entry_seconds_by(entries, lambda e: 0).get(0, 0.0)


def q_calls(db, intent, roster, actor, today) -> str:
    start, end = resolve_period(intent.get("period"), today, (today, today))
    people, warns, label = _scope(intent, roster, actor)
    if not people:
        return "\n".join(warns) or "کسی پیدا نشد."
    mode = "overdue" if intent.get("status_filter") == "overdue" else "logged"
    rows = _load_followups(db, people, start, end, mode)
    head = f"**{'پیگیری‌های معوق' if mode == 'overdue' else 'پیگیری‌ها و تماس‌ها'} — {label}" + ("" if mode == "overdue" else f" — {_span(start, end)}") + "**"
    if not rows:
        return "\n".join([head] + warns + ["هیچ پیگیری یا تماسی در این بازه ثبت نشده است."])
    by = {}
    for r in rows:
        by.setdefault(r["person"], []).append(r)
    out = [head] + warns + [f"جمع: {fa_num(len(rows))} مورد از {fa_num(len(by))} نفر"]
    far = datetime.max.replace(tzinfo=timezone.utc)
    for person, items in sorted(by.items(), key=lambda kv: _fa_key(kv[0])):
        items = sorted(items, key=lambda r: (_aware(r["at"]) or far, r.get("customer") or ""))
        out.append(f"\n**{person}** ({fa_num(len(items))})")
        for r in items[:LIST_CAP]:
            res = f" — {r['result'][:90]}" if r.get("result") else ""
            out.append(f"- {_fa_dt(r['at'])}: {r['customer']} ({CHANNEL_FA.get(r['channel'], r['channel'] or 'تماس')}){res}")
        if len(items) > LIST_CAP:
            out.append(f"- {_more(len(items))}")
    return "\n".join(out)


def q_overdue(db, intent, roster, actor, today) -> str:
    from ..models import Task
    people, warns, label = _scope(intent, roster, actor)
    ids = {p["id"] for p in people}
    now = datetime.now(TEHRAN)
    late = []
    for t in db.query(Task).filter(Task.status != "Done").all():
        if t.assigned_to_id not in ids:
            continue
        dl = _aware(t.deadline) if t.deadline else None
        if (dl and dl < now) or t.is_delayed:
            late.append((t, dl))
    head = f"**کارهای عقب‌افتاده — {label}**"
    if not late:
        return "\n".join([head] + warns + ["هیچ وظیفهٔ عقب‌افتاده‌ای نیست. 👌"])
    by = {}
    for t, dl in late:
        by.setdefault(t.assigned_to_name or "بدون مسئول", []).append((t, dl))
    out = [head] + warns + [f"جمع: {fa_num(len(late))} وظیفه از {fa_num(len(by))} نفر"]
    for person, items in sorted(by.items(), key=lambda kv: _fa_key(kv[0])):
        out.append(f"\n**{person}** ({fa_num(len(items))})")
        for t, dl in sorted(items, key=lambda x: (x[1] or now, x[0].title or ""))[:LIST_CAP]:
            days = (now - dl).days if dl else 0
            out.append(f"- {t.title} — مهلت {fa_jalali_date(dl.astimezone(TEHRAN).date().isoformat()) if dl else 'نامشخص'}" + (f" ({fa_num(days)} روز تأخیر)" if days > 0 else ""))
        if len(items) > LIST_CAP:
            out.append(f"- {_more(len(items))}")
    return "\n".join(out)


def q_missing_reports(db, intent, roster, actor, today) -> str:
    from ..models import DailyWorkReport, Employee
    start, end = resolve_period(intent.get("period"), today, (today, today))
    day = end
    people, warns, label = _scope(intent, roster, actor)
    roles = {e.id: e.role for e in db.query(Employee).filter(Employee.id.in_([p["id"] for p in people])).all()}
    staff = [p for p in people if roles.get(p["id"]) not in {"super_admin", "viewer"}]
    have = {r.user_id for r in db.query(DailyWorkReport).filter(DailyWorkReport.report_date == day.isoformat()).all()}
    missing = [p for p in staff if p["id"] not in have]
    head = f"**گزارش روزانهٔ {_span(day, day)}**"
    if not missing:
        return "\n".join([head] + warns + [f"همه ({fa_num(len(staff))} نفر) گزارش داده‌اند. ✅"])
    return "\n".join([head] + warns + [f"{fa_num(len(missing))} نفر از {fa_num(len(staff))} نفر هنوز گزارش نداده‌اند:"] + [f"- {p['name']}" + (f" ({DEPT_FA.get(p['department'], p['department'])})" if p.get("department") else "") for p in missing])


def q_last_contact(db, intent, roster, actor, today) -> str:
    from ..models import FollowUp
    name = intent.get("customer") or ""
    cust, near = find_customer(db, name)
    if not cust:
        if near:
            return f"«{name}» دقیق پیدا نشد. منظورتان کدام است؟ " + "، ".join(c.name for c in near)
        return f"«{name}» در فهرست پزشکان و کلینیک‌ها پیدا نشد."
    rows = db.query(FollowUp).filter(FollowUp.customer_id == cust.id).all()
    done = [r for r in rows if r.status == "done" or r.completed_at]
    pool = done or rows
    if not pool:
        extra = f" آخرین فعالیت ثبت‌شده: {_fa_dt(cust.last_follow_up_at)}" if cust.last_follow_up_at else ""
        return f"برای **{cust.name}** هنوز پیگیری‌ای ثبت نشده است.{extra}"
    last = max(pool, key=lambda r: _aware(r.completed_at or r.created_date) or datetime.min.replace(tzinfo=timezone.utc))
    at = last.completed_at or last.created_date
    out = [f"**آخرین تماس با {cust.name}**",
           f"- زمان: {_fa_dt(at)}",
           f"- توسط: {last.created_by_name or '—'}",
           f"- نوع: {CHANNEL_FA.get(last.channel, last.channel or 'تماس')}"]
    if last.happened:
        out.append(f"- چه شد: {last.happened[:200]}")
    if last.result:
        out.append(f"- نتیجه: {last.result[:200]}")
    if last.remaining:
        out.append(f"- کار باقی‌مانده: {last.remaining[:160]}")
    out.append(f"- تعداد کل پیگیری‌ها: {fa_num(len(rows))}")
    nxt = [r for r in rows if r.status == "scheduled"]
    if nxt:
        n = min(nxt, key=lambda r: _aware(r.due_at) or datetime.max.replace(tzinfo=timezone.utc))
        out.append(f"- پیگیری بعدی: {_fa_dt(n.due_at)}")
    return "\n".join(out)


def q_orders(db, intent, roster, actor, today) -> str:
    from ..models import Order, OrderLine
    jy, jm, _ = gregorian_to_jalali(today.year, today.month, today.day)
    start, end = resolve_period(intent.get("period"), today, (jalali_to_gregorian(jy, jm, 1), today))
    a, b = _bounds(start, end)
    orders = db.query(Order).filter(Order.created_date >= a, Order.created_date < b).all()
    ids = [o.id for o in orders]
    lines = db.query(OrderLine).filter(OrderLine.order_id.in_(ids)).all() if ids else []
    brands = {}
    for ln in lines:
        brands.setdefault(ln.brand_id or "", set()).add(ln.order_id)
    brand = intent.get("brand") or ""
    active = [o for o in orders if o.status != "cancelled"]
    if brand:
        bid = brands.get(brand, set())
        n = len([o for o in active if o.id in bid])
        c = len([o for o in orders if o.id in bid and o.status == "cancelled"])
        return f"**سفارش‌های {BRAND_FA.get(brand, brand)} — {_span(start, end)}**\n- {fa_num(n)} سفارش" + (f" (به‌علاوهٔ {fa_num(c)} لغوشده)" if c else "")
    out = [f"**سفارش‌ها — {_span(start, end)}**", f"- کل: {fa_num(len(active))} سفارش" + (f" (به‌علاوهٔ {fa_num(len(orders) - len(active))} لغوشده)" if len(orders) != len(active) else "")]
    for bid, label in BRAND_FA.items():
        n = len([o for o in active if o.id in brands.get(bid, set())])
        out.append(f"- {label}: {fa_num(n)}")
    return "\n".join(out)


def q_hours(db, intent, roster, actor, today) -> str:
    from ..models import TimeEntry
    ws = today - timedelta(days=(today.weekday() - 5) % 7)
    start, end = resolve_period(intent.get("period"), today, (ws, today))
    people, warns, label = _scope(intent, roster, actor)
    a, b = _bounds(start, end)
    ids = [p["id"] for p in people]
    entries = db.query(TimeEntry).filter(TimeEntry.employee_id.in_(ids), TimeEntry.kind == "work",
                                         TimeEntry.started_at >= a, TimeEntry.started_at < b).all() if ids else []
    per = _union_entry_seconds_by(entries, lambda e: e.employee_id)  # v6.5: no double counting
    names = {p["id"]: p["name"] for p in people}
    out = [f"**ساعت کار — {label} — {_span(start, end)}**"] + warns
    if not per:
        return "\n".join(out + ["زمان کاری‌ای در این بازه ثبت نشده است."])
    for pid, secs in sorted(per.items(), key=lambda kv: (-kv[1], _fa_key(names.get(kv[0], "")))):
        out.append(f"- {names.get(pid, '—')}: {_hours(secs)}")
    if len(per) > 1:
        out.append(f"- **جمع: {_hours(sum(per.values()))}**")
    missing = [p["name"] for p in people if p["id"] not in per]
    if missing and len(people) <= 20:
        out.append("- بدون زمان ثبت‌شده: " + "، ".join(missing))
    return "\n".join(out)


def q_kpis(db, intent, roster, actor, today) -> str:
    from ..models import DailyWorkReport, FollowUp, Order, Task
    ws = today - timedelta(days=(today.weekday() - 5) % 7)
    a, b = _bounds(ws, today)
    now = datetime.now(TEHRAN)
    tasks = db.query(Task).all()
    open_ = [t for t in tasks if t.status != "Done"]
    late = [t for t in open_ if (t.deadline and (_aware(t.deadline) or now) < now) or t.is_delayed]
    done_week = [t for t in tasks if t.status == "Done" and (d := _tehran_date(t.finished_at)) and ws <= d <= today]
    fu = db.query(FollowUp).filter(FollowUp.created_date >= a, FollowUp.created_date < b).count()
    jy, jm, _ = gregorian_to_jalali(today.year, today.month, today.day)
    ma, mb = _bounds(jalali_to_gregorian(jy, jm, 1), today)
    orders = db.query(Order).filter(Order.created_date >= ma, Order.created_date < mb, Order.status != "cancelled").count()
    reps = db.query(DailyWorkReport).filter(DailyWorkReport.report_date == today.isoformat()).count()
    return "\n".join([
        f"**وضعیت کلی — {_span(today, today)}**",
        f"- وظایف باز: {fa_num(len(open_))} (عقب‌افتاده: {fa_num(len(late))})",
        f"- وظایف تمام‌شده این هفته: {fa_num(len(done_week))}",
        f"- پیگیری‌های این هفته: {fa_num(fu)}",
        f"- سفارش‌های این ماه: {fa_num(orders)}",
        f"- گزارش روزانهٔ امروز: {fa_num(reps)} از {fa_num(len(roster))} نفر",
    ])


def brand_preview(db, actor, text, intent) -> dict:
    from ..models import Conversation, Message
    name = intent.get("customer") or ""
    brand = intent.get("brand") or ""
    if not brand:
        return {"text": "کدام برند؟ شاتو، آیزر، استئو بایونیکس یا فلوتکنو؟"}
    cust, near = find_customer(db, name)
    if not cust:
        if near:
            return {"text": f"«{name}» دقیق پیدا نشد. منظورتان کدام است؟ " + "، ".join(c.name for c in near) + " — نام کامل را بگویید."}
        return {"text": f"«{name}» در فهرست پزشکان و کلینیک‌ها پیدا نشد. اول او را در بخش پزشکان ثبت کنید."}
    already = brand in (cust.brands or [])
    conv = Conversation(user_id=actor.id, agent_name="assistant_brand", title="علاقه به برند")
    db.add(conv)
    db.flush()
    data = {"customer_id": cust.id, "customer_name": cust.name, "city": cust.city or "", "brand_id": brand,
            "brand_label": BRAND_FA.get(brand, brand), "already": already, "current": list(cust.brands or []), "utterance": text}
    msg = Message(conversation_id=conv.id, user_id=actor.id, role="assistant", content=text, msg_type="brand_interest",
                  card_status="pending", task_data=data)
    db.add(msg)
    db.flush()
    data = dict(data, confirmation_id=msg.id, kind="brand_interest", link=f"/customers/{cust.id}")
    say = (f"{cust.name} از قبل به {data['brand_label']} علاقه‌مند ثبت شده است." if already
           else f"علاقهٔ {cust.name} به {data['brand_label']} ثبت شود؟")
    return {"text": say, "brand": data}


def commit_brand(db, actor, confirmation_id: str, confirm: bool) -> dict:
    from ..models import AuditLog, Customer, Message
    from .auth import FnError
    if actor.role not in ADMIN_ROLES:
        raise FnError("این قابلیت فقط برای مدیر است.", 403)
    msg = db.get(Message, confirmation_id)
    if not msg or msg.user_id != actor.id or msg.msg_type != "brand_interest":
        raise FnError("پیش‌نمایش پیدا نشد.", 404)
    data = dict(msg.task_data or {})
    if msg.card_status == "confirmed":
        return {"ok": True, "already": True, "customer_name": data.get("customer_name"), "link": f"/customers/{data.get('customer_id')}"}
    if not confirm:
        msg.card_status = "dismissed"
        return {"ok": True, "cancelled": True}
    cust = db.get(Customer, data.get("customer_id"))
    if not cust:
        raise FnError("پرونده پیدا نشد.", 404)
    brands = list(cust.brands or [])
    if data.get("brand_id") and data["brand_id"] not in brands:
        brands.append(data["brand_id"])
        cust.brands = brands
    db.add(AuditLog(actor_id=actor.id, actor_name=actor.full_name, actor_role=actor.role, action="assistant_brand_interest",
                    entity_type="Customer", entity_id=cust.id, entity_name=cust.name,
                    details=f"دستیار: علاقه به {data.get('brand_label')} — {str(data.get('utterance') or '')[:400]}"))
    msg.card_status = "confirmed"
    db.flush()
    return {"ok": True, "customer_name": cust.name, "brand_label": data.get("brand_label"), "link": f"/customers/{cust.id}"}


# ------------------------------------------------------------------ v6.3 rankings / comparisons

METRIC_FA = {"activity": "فعالیت کلی", "followups": "پیگیری", "reports": "گزارش روزانه", "tasks_done": "وظیفهٔ تمام‌شده",
             "hours": "ساعت کار", "overdue": "کار عقب‌افتاده"}


def _staff(db, people: list[dict]) -> list[dict]:
    from ..models import Employee
    roles = {e.id: e.role for e in db.query(Employee).filter(Employee.id.in_([p["id"] for p in people])).all()} if people else {}
    return [p for p in people if roles.get(p["id"]) not in {"super_admin", "viewer"}]


def _metrics(db, people: list[dict], start: date, end: date) -> dict:
    """Exact per-person counts from the database for [start, end] (Tehran days). Read-only."""
    from ..models import DailyWorkReport, Task, TimeEntry
    ids = [p["id"] for p in people]
    m = {pid: {"followups": 0, "reports": 0, "tasks_done": 0, "hours": 0.0, "overdue": 0, "days": {}} for pid in ids}
    if not ids:
        return m
    a, b = _bounds(start, end)

    def day(pid, d, key):
        if d and start <= d <= end:
            m[pid]["days"].setdefault(d, {"followups": 0, "reports": 0, "tasks_done": 0})[key] += 1

    for r in _load_followups(db, people, start, end, "logged"):
        if r["person_id"] in m:
            m[r["person_id"]]["followups"] += 1
            day(r["person_id"], _tehran_date(r["at"]), "followups")
    for rep in db.query(DailyWorkReport).filter(DailyWorkReport.user_id.in_(ids), DailyWorkReport.report_date >= start.isoformat(),
                                                DailyWorkReport.report_date <= end.isoformat()).all():
        m[rep.user_id]["reports"] += 1
        try:
            day(rep.user_id, date.fromisoformat(str(rep.report_date)[:10]), "reports")
        except ValueError:
            pass
    for t in db.query(Task).filter(Task.assigned_to_id.in_(ids), Task.status == "Done").all():
        fd = _tehran_date(t.finished_at)  # finished_at is stored as text
        if fd and start <= fd <= end:
            m[t.assigned_to_id]["tasks_done"] += 1
            day(t.assigned_to_id, fd, "tasks_done")
    _rows = db.query(TimeEntry).filter(TimeEntry.employee_id.in_(ids), TimeEntry.kind == "work",
                                       TimeEntry.started_at >= a, TimeEntry.started_at < b).all()
    for _pid, _secs in _union_entry_seconds_by(_rows, lambda e: e.employee_id).items():
        m[_pid]["hours"] += _secs  # v6.5: concurrent tasks counted once
    now = datetime.now(TEHRAN)
    for t in db.query(Task).filter(Task.assigned_to_id.in_(ids), Task.status != "Done").all():
        dl = _aware(t.deadline) if t.deadline else None
        if (dl and dl < now) or t.is_delayed:
            m[t.assigned_to_id]["overdue"] += 1
    for v in m.values():
        v["activity"] = v["followups"] + v["reports"] + v["tasks_done"]
    return m


def _val(metric: str, v: dict) -> str:
    return _hours(v["hours"]) if metric == "hours" else fa_num(v[metric])


def q_ranking(db, intent, roster, actor, today) -> dict:
    metric = intent.get("metric") or "activity"
    order = intent.get("order") or "desc"
    mode = intent.get("breakdown") or ""
    start, end = resolve_period(intent.get("period"), today, (today - timedelta(days=6), today))
    if start > end:
        start, end = end, start
    people, warns, label = _scope(intent, roster, actor)
    people = _staff(db, people)
    span = "وضعیت فعلی" if metric == "overdue" else _span(start, end)
    mfa = METRIC_FA.get(metric, metric)
    rep = {"title": "", "period": span, "summary": "", "sections": [], "notes": list(warns)}
    if not people:
        rep.update(title="گزارش مقایسه‌ای", summary="کسی در این محدوده پیدا نشد.")
        return rep
    names = {p["id"]: p["name"] for p in people}
    cur = _metrics(db, people, start, end)
    if mode == "per_day":
        rep["title"] = f"فعالیت روزانهٔ هر نفر — {label}"
        total_days = 0
        d = start
        while d <= end:
            rows = []
            for pid in sorted(names, key=lambda i: _fa_key(names[i])):
                c = cur[pid]["days"].get(d)
                if c and sum(c.values()):
                    rows.append([names[pid], fa_num(c["followups"]), fa_num(c["tasks_done"]), fa_num(c["reports"])])
            if rows:
                total_days += 1
                rep["sections"].append({"title": _span(d, d), "count": len(rows), "columns": ["نام", "پیگیری", "وظیفهٔ تمام‌شده", "گزارش روزانه"], "rows": rows})
            d += timedelta(days=1)
        idle = sorted((names[pid] for pid in names if not cur[pid]["activity"]), key=_fa_key)
        rep["summary"] = f"در {fa_num(total_days)} روز از بازه فعالیت ثبت شده است؛ {fa_num(len(names) - len(idle))} نفر از {fa_num(len(names))} نفر فعالیت داشته‌اند."
        if idle:
            rep["notes"].append("بدون هیچ فعالیت ثبت‌شده: " + "، ".join(idle))
        if not rep["sections"]:
            rep["summary"] = "در این بازه هیچ پیگیری، وظیفهٔ تمام‌شده یا گزارش روزانه‌ای ثبت نشده است."
        return rep
    if mode == "none_only":
        zero = sorted((names[pid] for pid in names if not cur[pid][metric]), key=_fa_key)
        rep["title"] = f"افراد بدون {mfa} — {label}"
        rep["summary"] = (f"{fa_num(len(zero))} نفر از {fa_num(len(names))} نفر در این بازه هیچ {mfa} ثبت‌شده‌ای ندارند." if zero
                          else f"همهٔ {fa_num(len(names))} نفر در این بازه دست‌کم یک {mfa} دارند. ✅")
        if zero:
            rep["sections"].append({"title": "فهرست", "count": len(zero), "items": zero})
        return rep
    if mode == "compare_previous" and metric != "overdue":
        n = (end - start).days + 1
        ps, pe = start - timedelta(days=n), start - timedelta(days=1)
        prev = _metrics(db, people, ps, pe)
        key = lambda pid: (-(cur[pid][metric] - prev[pid][metric]), _fa_key(names[pid]))  # noqa: E731
        rows = []
        for pid in sorted(names, key=key):
            a, b = cur[pid][metric], prev[pid][metric]
            diff = a - b
            dtxt = ("+" if diff > 0 else "−" if diff < 0 else "") + (_hours(abs(diff)) if metric == "hours" else fa_num(abs(diff)))
            rows.append([names[pid], _val(metric, cur[pid]), _val(metric, prev[pid]), dtxt if diff else "بدون تغییر"])
        tc, tp = sum(cur[p][metric] for p in names), sum(prev[p][metric] for p in names)
        fmt = (lambda x: _hours(x)) if metric == "hours" else fa_num
        trend = "افزایش" if tc > tp else "کاهش" if tc < tp else "بدون تغییر"
        rep["title"] = f"مقایسهٔ {mfa} با دورهٔ قبل — {label}"
        rep["period"] = f"{_span(start, end)} در برابر {_span(ps, pe)}"
        rep["summary"] = f"جمع تیم: {fmt(tc)} در این دوره در برابر {fmt(tp)} در دورهٔ قبل ({trend})."
        rep["sections"].append({"title": "به تفکیک نفر", "count": len(rows), "columns": ["نام", "این دوره", "دورهٔ قبل", "تغییر"], "rows": rows})
        return rep
    sign = 1 if order == "asc" else -1
    ranked = sorted(names, key=lambda pid: (sign * cur[pid][metric], _fa_key(names[pid])))
    rows = [[fa_num(i + 1), names[pid], fa_num(cur[pid]["followups"]), fa_num(cur[pid]["tasks_done"]), fa_num(cur[pid]["reports"]),
             _hours(cur[pid]["hours"]), fa_num(cur[pid]["overdue"])] for i, pid in enumerate(ranked)]
    first = ranked[0]
    ties = [names[p] for p in ranked if cur[p][metric] == cur[first][metric]]
    word = "کمترین" if order == "asc" else "بیشترین"
    rep["title"] = f"رتبه‌بندی {mfa} ({word}) — {label}"
    who = "، ".join(ties[:6]) + (f" و {fa_num(len(ties) - 6)} نفر دیگر" if len(ties) > 6 else "")
    rep["summary"] = f"{word} {mfa}: {who} با {_val(metric, cur[first])}" + (" (هم‌رتبه)" if len(ties) > 1 else "") + f" — از {fa_num(len(names))} نفر."
    rep["sections"].append({"title": "جدول رتبه‌بندی", "count": len(rows),
                            "columns": ["رتبه", "نام", "پیگیری", "وظیفهٔ تمام‌شده", "گزارش روزانه", "ساعت کار", "عقب‌افتاده"], "rows": rows})
    if metric == "activity":
        rep["notes"].append("فعالیت کلی = پیگیری‌ها + وظایف تمام‌شده + گزارش‌های روزانه.")
    return rep


def report_to_text(rep: dict) -> str:
    out = [f"**{rep['title']}**", f"بازه: {rep['period']}" if rep.get("period") else "", rep.get("summary") or ""]
    for sec in rep.get("sections") or []:
        out.append(f"\n**{sec['title']}** ({fa_num(sec.get('count') or 0)})")
        if sec.get("rows"):
            cols = sec["columns"]
            for r in sec["rows"]:
                out.append("- " + " · ".join(f"{c}: {v}" if j else str(v) for j, (c, v) in enumerate(zip(cols, r))))
        for it in sec.get("items") or []:
            out.append(f"- {it}")
    out += [f"⚠️ {n}" for n in rep.get("notes") or []]
    return "\n".join(x for x in out if x)


_HEAD = re.compile(r"^\*\*(.+?)\*\*\s*(?:\(([۰-۹0-9]+)\))?\s*$")


def structure(text: str) -> dict:
    """Parses a markdown answer from the q_* functions into {title, period, summary, sections, notes}."""
    rep = {"title": "", "period": "", "summary": "", "sections": [], "notes": []}
    summary, sec = [], None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _HEAD.match(line)
        if m and not rep["title"]:
            t = m.group(1)
            parts = [x.strip() for x in t.split(" — ")]
            dated = len(parts) >= 2 and bool(re.search(r"[۰-۹0-9]{2}|(?<!\S)تا(?!\S)", parts[-1]))
            rep["title"] = " — ".join(parts[:-1]) if dated else t
            rep["period"] = parts[-1] if dated else ""
            continue
        if m:
            cnt = m.group(2)
            sec = {"title": m.group(1), "count": int(cnt.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789"))) if cnt else None, "items": []}
            rep["sections"].append(sec)
            continue
        if line.startswith("- "):
            if sec is None:
                sec = {"title": "", "count": None, "items": []}
                rep["sections"].append(sec)
            sec["items"].append(line[2:].replace("**", ""))
            continue
        (rep["notes"] if sec is not None or line.startswith(("⚠", "برای «", "«")) else summary).append(line.replace("**", ""))
    rep["summary"] = " ".join(summary)
    for s_ in rep["sections"]:
        if s_["count"] is None:
            s_["count"] = len(s_["items"])
    if not rep["summary"] and len(rep["sections"]) == 1 and not rep["sections"][0]["title"]:
        rep["summary"] = " · ".join(rep["sections"][0]["items"][:2])
    elif not rep["summary"] and rep["sections"]:
        rep["summary"] = f"{fa_num(sum(s_['count'] for s_ in rep['sections']))} مورد در {fa_num(len(rep['sections']))} بخش."
    return rep


_PRI_WORDS = {"بحرانی": "Critical", "فوری": "Urgent", "اورژانسی": "Urgent", "مهم": "High"}
_ZERO_Q = re.compile(r"(?:هیچ|اصلا|اصلاً|حتی\s*یک)")
_NEG_V = re.compile(r"(?<!\S)ن(?:داشت|کرد|داد|زد|فرستاد|نوشت|رفت|گرفت)")


def _normalize_intent(intent: dict, today: date, text: str = "") -> None:
    """Deterministic guards: 'who did not report' over several days is a zero-list ranking; 'who had NO X' is none_only."""
    if intent.get("type") == "create_tasks":
        for t in intent.get("tasks") or []:
            fixed = []
            for nm in t.get("assignees") or []:
                parts = str(nm or "").split()
                if len(parts) > 1 and parts[-1] in _PRI_WORDS:
                    if (t.get("priority") or "Medium") == "Medium":
                        t["priority"] = _PRI_WORDS[parts[-1]]
                    nm = " ".join(parts[:-1])
                fixed.append(nm)
            t["assignees"] = fixed
    if intent.get("type") == "team_ranking" and not intent.get("order"):
        intent["order"] = "desc"
    if (intent.get("type") == "team_ranking" and intent.get("metric") == "overdue" and not intent.get("breakdown") and text
            and not re.search(r"بیشترین|کمترین|بیشتر|کمتر|رتبه|از\s*همه|مقایسه|ترین", text)):
        intent.update(type="overdue_tasks", metric="", order="")
    if intent.get("type") == "overdue_tasks" and text and re.search(r"پیگیری", text) and not re.search(r"تسک|وظیفه|وظایف|(?<!\S)کار", text):
        intent.update(type="calls_followups", status_filter="overdue")
    if intent.get("type") == "team_ranking" and not intent.get("breakdown") and text and _ZERO_Q.search(text) and _NEG_V.search(norm(text)):
        intent["breakdown"] = "none_only"
    if intent.get("type") == "missing_reports" and intent.get("period"):
        s_, e_ = resolve_period(intent["period"], today, (today, today))
        if s_ != e_:
            intent.update(type="team_ranking", metric="reports", breakdown="none_only", order="asc")


def run_query(db, intent, roster, actor, today) -> tuple[str, dict]:
    got = QUERIES[intent.get("type")](db, intent, roster, actor, today)
    if isinstance(got, dict):
        return report_to_text(got), got
    return got, structure(got)


REPORT_ONLY_HINT = "این بخش فقط گزارش می‌دهد و چیزی ثبت نمی‌کند. برای ساخت وظیفه یا ثبت علاقه به برند از «دستیار هوشمند» استفاده کنید."


_CMD = re.compile(r"(?:بگو|بده|بزن|بساز|ایجاد|ثبت\s*کن|تسک|وظیفه\s*(?:بده|بزن|بساز|تعریف)|یادم\s*(?:باشه|بنداز)|اضافه\s*کن|حذف\s*کن)")
_CUST_HINT = re.compile(r"دکتر|کلینیک|درمانگاه|مطب|بیمارستان|پزشک|clinic|dr", re.I)
_TIME_HINT = re.compile(r"(?<![\w])(?:امروز|دیروز|پریروز|فردا|هفته|ماه|روز|روزها|روزا|امسال|پارسال|(?:یک|دو|سه|چهار|پنج)?[\s\u200c]*شنبه|جمعه|اخیر|اخیرا|اخیراً|ساعت|الان|مهر|آبان|شهریور|آذر|دی|بهمن|اسفند|فروردین|اردیبهشت|خرداد|تیر|مرداد)(?![\w])")


def _blank(kind: str, **kw) -> dict:
    base = {"type": kind, "tasks": [], "people": [], "all_people": False, "department": "", "period": "", "customer": "",
            "brand": "", "status_filter": "", "metric": "", "order": "", "breakdown": "", "reply": ""}
    base.update(kw)
    return base


def report_route(intents: list[dict], text: str, roster: list[dict], today: date) -> list[dict]:
    """Reporting assistant only: turn every message into at least one read-only report intent (no DB access here).
    bare person name -> that person's last-7-days activity; bare doctor/clinic -> last contact; tasks/brand -> report on them;
    small talk / unclear -> team overview. Periods the server cannot read fall back to the last 7 days, never to 'today only'."""
    raw = (text or "").strip()
    has_time = bool(_TIME_HINT.search(raw))
    out = []
    for it in intents or []:
        it = dict(it)
        _normalize_intent(it, today, raw)
        kind = it.get("type")
        if kind == "create_tasks":
            names = [n for t in it.get("tasks") or [] for n in (t.get("assignees") or [])]
            cust = next((t.get("customer") for t in it.get("tasks") or [] if t.get("customer")), "")
            if names:
                it = _blank("person_activity", people=names, period=it.get("period") or "")
            elif cust:
                it = _blank("last_contact", customer=cust)
            else:
                continue
            kind = it["type"]
        elif kind == "brand_interest":
            it = _blank("last_contact", customer=it.get("customer") or "")
            kind = "last_contact"
        elif kind == "correction":
            continue
        if kind in QUERIES:
            if _RECENT_WEEK.search(norm(raw)) and (not it.get("period") or "هفته" in it.get("period", "")) and kind != "orders_count":
                it["period"] = "__7d__"
            if kind in {"person_activity", "calls_followups", "team_ranking", "hours_worked"} and not it.get("period") and not has_time:
                it["period"] = "__7d__"
            elif it.get("period") and resolve_period(it["period"], today, (date.min, date.min)) == (date.min, date.min):
                it["period"] = "__7d__"
            out.append(it)
    if not out:
        cleaned = re.sub(r"[؟?!.،,:؛«»\"']+", " ", raw).strip()
        cleaned = re.sub(r"^(?:گزارش|وضعیت|کارکرد|عملکرد|فعالیت|پیگیری(?:‌?ها)?)\s+", "", cleaned)
        hits = match_name(cleaned, roster) if cleaned and len(cleaned) <= 40 else []
        if len(hits) == 1 or (hits and len({p["id"] for p in hits}) == 1):
            out.append(_blank("person_activity", people=[hits[0]["name"]], period="__7d__"))
        elif hits:
            out.append(_blank("person_activity", people=[cleaned], period="__7d__"))
        elif _CUST_HINT.search(raw):
            out.append(_blank("last_contact", customer=cleaned))
        elif re.search(r"سفارش", raw):
            out.append(_blank("orders_count", period=raw if has_time else ""))
        elif re.search(r"پیگیری|تماس|زنگ|ویزیت", raw):
            out.append(_blank("calls_followups", all_people=True, period="__7d__" if not has_time else raw))
        else:
            out.append(_blank("kpis"))
    return out[:6]


def report_answer(db, actor, text: str, today: date | None = None) -> dict | None:
    """Read-only answer for the reporting assistant. Never writes to the DB. None = let the caller use its old path."""
    if actor.role not in ADMIN_ROLES or not (text or "").strip():
        return None
    today = today or _today()
    roster = _roster(db)
    try:
        parsed = _call_model(text.strip(), model_context(roster, actor, today))
    except Exception:
        parsed = None
    intents = parsed.get("intents") if parsed and isinstance(parsed.get("intents"), list) else []
    chat = next((i.get("reply") for i in intents if i.get("type") == "chit_chat" and i.get("reply")), "")
    other = any(i.get("type") == "create_tasks" for i in intents) and bool(_CMD.search(text))
    texts, reports = [], []
    for intent in report_route(intents, text, roster, today):
        t, r = run_query(db, intent, roster, actor, today)
        texts.append(t)
        reports.append(r)
    if chat and reports:
        reports[0]["notes"] = [chat] + list(reports[0].get("notes") or [])
    if other:
        texts.append(REPORT_ONLY_HINT)
        if reports:
            reports[-1]["notes"] = list(reports[-1].get("notes") or []) + [REPORT_ONLY_HINT]
    if not reports:
        return {"text": REPORT_ONLY_HINT if other else (chat or HELP), "reports": []}
    lead = " · ".join(r["summary"] for r in reports if r.get("summary"))[:400]
    return {"text": lead or texts[0][:400], "full_text": "\n\n".join(texts), "reports": reports}


QUERIES = {
    "person_activity": q_person_activity, "calls_followups": q_calls, "overdue_tasks": q_overdue,
    "missing_reports": q_missing_reports, "last_contact": q_last_contact, "orders_count": q_orders,
    "hours_worked": q_hours, "kpis": q_kpis, "team_ranking": q_ranking,
}
HELP = "می‌توانم برای چند نفر هم‌زمان وظیفه بسازم، رتبه‌بندی و مقایسهٔ افراد (کمترین/بیشترین فعالیت، مقایسه با هفتهٔ قبل، فعالیت روزبه‌روز) را بدهم، کارکرد و تماس‌ها و پیگیری‌های هر نفر را در هر بازهٔ زمانی بگویم، کارهای عقب‌افتاده، گزارش‌های روزانهٔ ثبت‌نشده، آخرین تماس با هر پزشک، تعداد سفارش‌ها و ساعت کار را گزارش کنم و علاقهٔ پزشک به برند را ثبت کنم."


def understand(db, actor, text: str, confirmation_id: str = "", today: date | None = None) -> dict:
    """Entry point. Returns {kind:'fallback'} when the model is unavailable."""
    from .auth import FnError
    if actor.role not in ADMIN_ROLES:
        raise FnError("این قابلیت فقط برای مدیر است.", 403)
    text = (text or "").strip()
    if not text:
        return {"kind": "result", "text": "", "version": VERSION}
    today = today or _today()
    roster = _roster(db)
    try:
        parsed = _call_model(text, model_context(roster, actor, today))
    except Exception:
        parsed = None
    if not parsed or not isinstance(parsed.get("intents"), list) or not parsed["intents"]:
        return {"kind": "fallback", "version": VERSION}
    texts, batch, brand = [], None, None
    reports = []
    tasks = []
    for intent in parsed["intents"][:6]:
        _normalize_intent(intent, today, text)
        kind = intent.get("type")
        if kind == "create_tasks":
            tasks.extend(intent.get("tasks") or [])
        elif kind in QUERIES:
            t, r = run_query(db, intent, roster, actor, today)
            texts.append(t)
            reports.append(r)
        elif kind == "brand_interest":
            got = brand_preview(db, actor, text, intent)
            texts.append(got["text"])
            brand = got.get("brand") or brand
        elif kind == "correction":
            if confirmation_id:
                from .task_batch import build_preview
                batch = build_preview(db, actor, text, today=today, confirmation_id=confirmation_id)
                batch["summary"] = "پیش‌نمایش به‌روز شد. " + batch.get("summary", "")
            else:
                texts.append("پیش‌نمایش بازی برای اصلاح نیست. دستور را کامل بگویید.")
        elif kind == "chit_chat":
            texts.append((intent.get("reply") or "در خدمتم 🌱").strip())
        else:
            texts.append(((intent.get("reply") or "").strip() + "\n\n" + HELP).strip())
    if tasks:
        batch = build_tasks(db, actor, text, tasks, roster, today)
        if not batch["tasks"]:
            texts.append("\n".join(batch.get("warnings") or ["وظیفه‌ای ساخته نشد؛ نام افراد را بگویید."]))
            batch = None
    return {"kind": "result", "text": "\n\n".join(t for t in texts if t), "batch": batch, "brand": brand, "reports": reports,
            "intents": [i.get("type") for i in parsed["intents"]], "version": VERSION}
