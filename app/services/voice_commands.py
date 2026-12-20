from __future__ import annotations

import difflib
import json
import re
from datetime import date, datetime, timedelta

from sqlalchemy.orm import Session

from ..core.rbac import ADMINS
from ..models import Employee, FollowUp, Task, TimeEntry
from ..timeutil import TEHRAN, fa_duration, fa_jalali_date, fa_num, gregorian_to_jalali, parse_dt, tehran_now, utcnow
from .assistant_context import READ_INTENTS, classify_intent
from .auth import FnError
from .report_text import to_plain_report

PRIORITIES = {"Low", "Medium", "High", "Urgent", "Critical"}
MAX_ITEMS = 200
MAX_REPORT_DAYS = 62
DEDUPE_SECONDS = 120
JALALI_MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]
WEEKDAYS_FA = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنج‌شنبه", "جمعه", "شنبه", "یکشنبه"]
NUMBER_WORDS = {
    "یک": 1, "یه": 1, "دو": 2, "سه": 3, "چهار": 4, "پنج": 5, "شش": 6, "شیش": 6, "هفت": 7,
    "هشت": 8, "نه": 9, "ده": 10, "یازده": 11, "دوازده": 12, "سیزده": 13, "چهارده": 14,
    "پانزده": 15, "پونزده": 15, "بیست": 20, "سی": 30,
}

_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_LETTERS = str.maketrans({
    "ي": "ی", "ى": "ی", "ئ": "ی", "ك": "ک", "ة": "ه", "ۀ": "ه", "أ": "ا", "إ": "ا", "آ": "ا",
    "ؤ": "و", "\u200c": " ", "\u200d": "", "\u200e": "", "\u200f": "", "ـ": "",
})
_DIACRITICS = re.compile(r"[\u064B-\u065F\u0670\u06D6-\u06ED]")
_HONORIFIC = re.compile(r"^(?:جناب|سرکار|اقای|اقا|خانم|خانوم|مهندس|دکتر)\s+")
_SELF_WORDS = {"من", "خودم", "خود من", "برای خودم"}
_ALL_USERS = re.compile(r"همه\s*(?:ی\s*)?(?:کاربران|کارمندان|کارکنان|اعضا|پرسنل|بچه|افراد|تیم|نفرات)|کل\s*(?:تیم|کاربران|کارمندان|پرسنل|افراد)|تمام\s*(?:کاربران|کارمندان|کارکنان|اعضا|پرسنل|افراد|تیم)|برای\s+همه|به\s+همه")
_CREATE_VERB = re.compile(r"ثبت[\s\u200c]*(?:کن|بشه|شود|کنید)|بساز|ایجاد[\s\u200c]*(?:کن|کنید)|تعریف[\s\u200c]*(?:کن|کنید)|بفرست|ارسال[\s\u200c]*(?:کن|کنید)|محول[\s\u200c]*کن|واگذار[\s\u200c]*کن|اضافه[\s\u200c]*کن|بذار|بگذار|بسپار|(?<![\w])بده(?![\w])")
_TASK_WORD = re.compile(r"تسک|وظیفه|وظایف")
_REPORT_WORD = re.compile(r"گزارش")
_FILE_WORD = re.compile(r"(?<!\S)(?:اکسل|فایل|دانلود|بفرست|ارسال)(?!\S)")
_FOLLOW_WORD = re.compile(r"پیگیری|زنگ\s*(?:زد|زده)|تماس\s*(?:گرفت|گرفته|داشت)|ویزیت\s*(?:کرد|کرده|رفت)|(?:رفت|رفته)\s*ویزیت|ملاقات\s*(?:کرد|داشت)")
_TELL_WORD = re.compile(r"بگو(?:یید|ید|ین)?")
_ACTIVITY_WORD = re.compile(
    r"چه\s*کار|چیکار|چی\s*کار|چه\s*تسک|چه\s*وظیف"
    r"|کار(?:ی|ها|هایی)?\s+(?:را\s+)?(?:انجام|کرد)"
    r"|(?:دیروز|پریروز|امروز|روز\s*قبل).{0,48}(?:انجام\s*داد|کار\s*کرد)"
)
_DEPTS = {
    "بازاریابی": "Marketing", "فروش": "Sales", "تجارت": "Commerce", "اداری": "Administration",
    "مالی": "Finance", "منابع انسانی": "Human Resources", "فنی": "Technical", "طراحی": "Design",
    "مدیریت": "Management", "عملیات": "Operations", "پشتیبانی": "Support",
}
PREVIEW_PEOPLE = 8


def norm(text) -> str:
    value = str(text or "").translate(_DIGITS).translate(_LETTERS)
    value = _DIACRITICS.sub("", value)
    return re.sub(r"\s+", " ", value).strip().lower()


def _light(text) -> str:
    value = str(text or "").replace("ي", "ی").replace("ى", "ی").replace("ك", "ک")
    return re.sub(r"[ \t]+", " ", value).strip()


def _roster(db: Session) -> list[dict]:
    rows = (
        db.query(Employee)
        .filter(Employee.is_active.is_(True), Employee.status == "active")
        .order_by(Employee.full_name.asc())
        .limit(2000)
        .all()
    )
    out = []
    for emp in rows:
        n = norm(emp.full_name)
        out.append({
            "id": emp.id,
            "name": emp.full_name or "",
            "department": emp.department or "",
            "job_title": emp.job_title or "",
            "_n": n,
            "_tokens": n.split(),
        })
    return out


def _variants(spoken: str) -> list[str]:
    raw = norm(spoken)
    out = [raw] if raw else []
    current = raw
    while True:
        stripped = _HONORIFIC.sub("", current)
        if stripped == current or not stripped:
            break
        out.append(stripped)
        current = stripped
    return out


def resolve_person(spoken: str, roster: list[dict]) -> list[dict]:
    variants = _variants(spoken)
    for v in variants:
        exact = [p for p in roster if p["_n"] == v or p["_n"].replace(" ", "") == v.replace(" ", "")]
        if exact:
            return exact
    for v in variants:
        if len(v) < 2:
            continue
        tokens = v.split()
        hits = [p for p in roster if all(tok in p["_tokens"] for tok in tokens)]
        if hits:
            return hits
    for v in variants:
        if len(v) < 3:
            continue
        hits = [p for p in roster if v in p["_n"] or (len(p["_n"]) >= 3 and p["_n"] in v)]
        if hits:
            return hits
    for v in variants:
        if len(v) < 3 or " " in v:
            continue
        scored = []
        for p in roster:
            score = difflib.SequenceMatcher(None, v, p["_n"]).ratio()
            for token in p["_tokens"]:
                if len(token) >= 4 and abs(len(v) - len(token)) <= 2 and (v.startswith(token) or token.startswith(v)):
                    score = max(score, 0.93)
                score = max(score, difflib.SequenceMatcher(None, v, token).ratio())
            scored.append((score, p))
        scored.sort(key=lambda item: -item[0])
        if scored and scored[0][0] >= 0.82:
            top = scored[0][0]
            return [p for s, p in scored if s >= max(0.82, top - 0.03)]
    return []


def _as_said(spoken: str, text: str) -> str:
    if not text:
        return spoken
    said = norm(text)
    if norm(spoken) in said:
        return spoken
    said_tokens = set(said.split())
    kept = [tok for tok in spoken.split() if norm(tok) in said_tokens]
    return " ".join(kept) if kept else spoken


def _is_everyone(spoken: str) -> bool:
    n = norm(spoken)
    return n in {"همه", "همگی", "همه ی", "کل تیم", "تیم"} or bool(_ALL_USERS.search(n)) or n.startswith("همه ")


def _person_from_llm(entry, roster: list[dict], actor: Employee, text: str = "") -> tuple[list[dict], str]:
    if isinstance(entry, str):
        entry = {"spoken": entry}
    if not isinstance(entry, dict):
        return [], ""
    spoken = _as_said(str(entry.get("spoken") or entry.get("name") or "").strip(), text)
    ident = str(entry.get("id") or "").strip()
    by_id = {p["id"]: p for p in roster}
    if norm(spoken) in _SELF_WORDS or (ident and ident == actor.id and not spoken):
        me = by_id.get(actor.id)
        return ([me] if me else []), spoken
    if not spoken:
        return ([by_id[ident]] if ident in by_id else []), spoken
    matches = resolve_person(spoken, roster)
    if matches:
        return matches, spoken
    if ident in by_id and difflib.SequenceMatcher(None, norm(spoken), by_id[ident]["_n"]).ratio() >= 0.6:
        return [by_id[ident]], spoken
    return [], spoken


def _public(person: dict) -> dict:
    return {"id": person["id"], "name": person["name"]}


def _today() -> date:
    return tehran_now().date()


def _jalali_parts(day: date) -> tuple[int, int, int]:
    return gregorian_to_jalali(day.year, day.month, day.day)


def _day_label(day: date) -> str:
    return f"{WEEKDAYS_FA[day.weekday()]} {fa_jalali_date(day.isoformat())}"


def _calendar_lines(today: date, days: int = 21) -> str:
    lines = []
    for offset in range(-2, days):
        day = today - timedelta(days=offset)
        jy, jm, jd = _jalali_parts(day)
        tag = {0: " (امروز)", 1: " (دیروز)", -1: " (فردا)"}.get(offset, "")
        lines.append(f"{day.isoformat()} = {WEEKDAYS_FA[day.weekday()]} {jd} {JALALI_MONTHS[jm - 1]} {jy}{tag}")
    return "\n".join(lines)


def _number(token: str) -> int | None:
    token = token.strip()
    if token.isdigit():
        return int(token)
    return NUMBER_WORDS.get(token)


_NUM = r"(?<![\w])(\d+|" + "|".join(sorted(NUMBER_WORDS, key=len, reverse=True)) + r")"
_WEEKDAY_NORM = {norm(name): idx for idx, name in enumerate(WEEKDAYS_FA)}
_WEEKDAY_NORM.update({"پنجشنبه": 3, "سهشنبه": 1})


def _week_start(day: date) -> date:
    return day - timedelta(days=(day.weekday() - 5) % 7)


def _find_jalali_day(today: date, month: int, dom: int) -> date | None:
    for offset in range(0, 400):
        day = today - timedelta(days=offset)
        _, jm, jd = _jalali_parts(day)
        if jm == month and jd == dom:
            return day
    return None


def parse_date_range(text: str, today: date | None = None) -> tuple[date, date] | None:
    today = today or _today()
    t = norm(text)
    months = "|".join(norm(m) for m in JALALI_MONTHS)
    explicit = re.findall(rf"(\d{{1,2}})\s*(?:ام|م)?\s*({months})", t)
    if explicit:
        days = []
        for dom, month_name in explicit:
            month = [norm(m) for m in JALALI_MONTHS].index(month_name) + 1
            found = _find_jalali_day(today, month, int(dom))
            if found:
                days.append(found)
        if days:
            return min(days), max(days)
    wk = None
    for word in sorted(_WEEKDAY_NORM, key=len, reverse=True):
        if re.search(rf"(?<![\w]){re.escape(word)}(?![\w])", t):
            wk = _WEEKDAY_NORM[word]
            break
    m = re.search(rf"{_NUM}\s*هفته\s*(?:پیش|قبل)", t) or re.search(r"(?<![\w])()هفته\s*(?:پیش|قبل|گذشته)", t)
    if m:
        n = _number(m.group(1)) if m.group(1) else 1
        if n:
            start = _week_start(today) - timedelta(days=7 * n)
            if wk is not None:
                day = start + timedelta(days=(wk - 5) % 7)
                return day, day
            return start, start + timedelta(days=6)
    m = re.search(rf"{_NUM}\s*ماه\s*(?:پیش|قبل)", t)
    if m and _number(m.group(1)):
        jy, jm, _jd = _jalali_parts(today)
        n = _number(m.group(1))
        jm -= n
        while jm < 1:
            jm += 12
            jy -= 1
        from .task_batch import jalali_to_gregorian
        start = jalali_to_gregorian(jy, jm, 1)
        nm, ny = (jm + 1, jy) if jm < 12 else (1, jy + 1)
        return start, jalali_to_gregorian(ny, nm, 1) - timedelta(days=1)
    if wk is not None and re.search(r"(?:گذشته|قبل|پیش)", t) and not re.search(r"هفته", t):
        back = (today.weekday() - wk) % 7 or 7
        day = today - timedelta(days=back)
        return day, day
    m = re.search(rf"{_NUM}\s*روز\s*(?:گذشته|اخیر)", t)
    if m and _number(m.group(1)):
        n = _number(m.group(1))
        return today - timedelta(days=n), today - timedelta(days=1)
    m = re.search(rf"{_NUM}\s*روز\s*(?:قبل|پیش)", t)
    if m and _number(m.group(1)):
        n = _number(m.group(1))
        return today - timedelta(days=n), today - timedelta(days=n)
    m = re.search(rf"{_NUM}\s*هفته\s*(?:گذشته|اخیر)", t)
    if m and _number(m.group(1)):
        n = _number(m.group(1))
        return today - timedelta(days=7 * n), today - timedelta(days=1)
    if re.search(r"چند\s*روز\s*(?:قبل|پیش|گذشته|اخیر)", t):
        return today - timedelta(days=7), today - timedelta(days=1)
    if re.search(r"هفته\s*(?:گذشته|قبل|پیش)", t):
        start = _week_start(today) - timedelta(days=7)
        return start, start + timedelta(days=6)
    if re.search(r"این\s*هفته", t):
        return _week_start(today), today
    if re.search(r"ماه\s*(?:گذشته|قبل|اخیر)", t):
        return today - timedelta(days=30), today - timedelta(days=1)
    if ("دیروز" in t) and ("پریروز" in t or "پری روز" in t):
        return today - timedelta(days=2), today - timedelta(days=1)
    if "پریروز" in t or "پری روز" in t:
        day = today - timedelta(days=2)
        return day, day
    if "دیروز" in t or re.search(r"روز\s*(?:قبل|گذشته|پیش)", t):
        day = today - timedelta(days=1)
        return day, day
    if "امروز" in t:
        return today, today
    for word in sorted(_WEEKDAY_NORM, key=len, reverse=True):
        if re.search(rf"(?<![\w]){re.escape(word)}(?![\w])", t):
            target = _WEEKDAY_NORM[word]
            back = (today.weekday() - target) % 7
            day = today - timedelta(days=back)
            return day, day
    return None


def _clean_title(title: str, actor: Employee) -> str:
    value = _light(title).strip(" :،,.-«»\"'“”")
    value = re.sub(r"^(?:تسک|وظیفه)(?:[\s\u200c]*(?:های|ها))?\s+", "", value)
    value = re.sub(r"^(?:ثبت|ایجاد|تعریف)\s+", "", value)
    value = re.sub(r"^(?:با\s+)?عنوان\s+", "", value)
    value = re.sub(r"\s+(?:رو|را)$", "", value)
    value = re.sub(r"(?<!\S)(به|برای|واسه)\s+(?:من|خودم)(?!\S)", rf"\1 {actor.full_name}", value)
    return value.strip(" :،,.-")[:400]


def _clean_priority(value) -> str:
    raw = str(value or "").strip()
    return raw if raw in PRIORITIES else "Medium"


def _clean_deadline(value) -> str:
    raw = str(value or "").strip()
    if not raw:
        return ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        raw += "T17:00"
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TEHRAN)
    return dt.isoformat()


def _complete_chat(messages: list[dict]) -> str | None:
    from .llm import complete_chat
    return complete_chat(messages, json_object=True, temperature=0, timeout=40)


SYSTEM_PROMPT = """You turn one Persian voice/text command from a full-access manager of the SHATOU FLOW work app into a strict JSON plan. Never invent people, tasks or dates.

Return only JSON:
{"intent": "create_tasks" | "followups" | "daily_report" | "other",
 "groups": [{"people": [{"id": "<roster id or empty>", "spoken": "<name exactly as said>"}], "all_users": false,
             "department": "",
             "tasks": [{"title": "", "description": "", "priority": "Medium", "deadline": ""}]}],
 "report": {"people": [{"id": "", "spoken": ""}], "all_users": false, "start_date": "YYYY-MM-DD", "end_date": "YYYY-MM-DD"},
 "reply": "one short Persian sentence"}

create_tasks = the user asks to define, register, create, send or assign one or more tasks.
1. A group is a set of people who receive the same tasks. Every task of a group is created separately for every person of that group.
2. Several distinct actions are several tasks. "تسک پیگیری دکتر رضایی و گزارش دادن به من" means two tasks: "پیگیری دکتر رضایی" and "گزارش دادن به <speaker>". Keep one task when "و" only joins objects of a single action (for example "خرید کاغذ و خودکار").
3. People joined by "و" / "،" / "هم" are one group. When different people get different tasks in the same message, use separate groups.
4. "همه" / "همه کاربران" / "همه کارمندان" / "کل تیم" / "همه بچه‌ها" means all_users=true. "واحد فروش" / "بخش بازاریابی" / "بچه‌های مالی" means department set to that unit's roster department value (Sales, Marketing, Commerce, Administration, Finance, Human Resources, Technical, Design, Management, Operations) and all_users=false.
5. If the receiver is من / خودم, or no receiver is said, use the speaker's id.
6. title: a short Persian action phrase in the user's own words, without receiver names and without command words (ثبت کن، بساز، ایجاد کن، تعریف کن، بفرست، تسک، وظیفه، رو، را، برو، بگو). "برو به پارسا و مریم بگو پیگیری دکتر رضایی" is one task "پیگیری دکتر رضایی" for each named person. "به پارسا بگو الف و به مریم بگو ب" is two groups. Inside a title replace only the pronoun من with the speaker's full name and keep the preposition: "گزارش دادن به من" -> "گزارش دادن به <speaker full name>".
7. people: "spoken" must be the exact words of the command, never completed or corrected (if the user said only "علی", spoken is "علی"). Copy the id from the roster only when the spoken words match exactly one person (allow Persian spelling and speech-to-text variations); if several people match or none, id "".
8. priority per task: Critical for بحرانی, Urgent for فوری/اورژانسی, High for مهم/اولویت بالا, otherwise Medium.
9. deadline: "YYYY-MM-DDTHH:MM" in Tehran time only when a date or time is said (فردا without an hour = 17:00 tomorrow), otherwise "".
10. description: extra details said for that task, otherwise "".

followups = the user wants follow-ups already done by employees (پیگیری‌های فلانی، پیگیری‌های انجام‌شده امروز توسط هر نفر، نتیجه پیگیری‌ها، پیگیری‌های معوق، اکسل پیگیری). This is not a new task.
daily_report = the user wants to know what someone did: the daily work report and the tasks that person finished (گزارش کار، «دیروز فلانی چه کاری انجام داد»، «پریروز چه تسک‌هایی را تمام کرد»). A follow-up question is followups, not daily_report. "برو به فلانی بگو ..." is create_tasks, not a report.
- Use the calendar below for dates. دیروز / روز قبل = yesterday. "N روز قبل/پیش" = that single day. "N روز گذشته/اخیر" = today-N through yesterday. "چند روز اخیر" = the last 7 days through yesterday. No date on a follow-up or work report = today.
- "توسط هر نفر" / "هر کس" / "همه" / no person said means all_users=true.

Everything else (questions, starting/pausing/finishing existing tasks, notes, team summary, how-to) is intent "other"."""


def _llm_plan(text: str, roster: list[dict], actor: Employee) -> dict | None:
    today = _today()
    roster_lines = "\n".join(
        f"{p['id']} | {p['name']}" + (f" | {p['department']}" if p["department"] else "") + (f" | {p['job_title']}" if p["job_title"] else "")
        for p in roster
    )
    user_block = (
        f"Speaker: {actor.full_name} (id: {actor.id})\n\n"
        f"Roster (id | name | department | title):\n{roster_lines}\n\n"
        f"Calendar (gregorian = Persian):\n{_calendar_lines(today)}\n\n"
        f"Command:\n<<<\n{text}\n>>>"
    )
    try:
        content = _complete_chat([
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_block},
        ])
    except Exception:
        return None
    if not content:
        return None
    try:
        parsed = json.loads(content)
    except (TypeError, ValueError):
        match = re.search(r"\{.*\}", content or "", re.S)
        if not match:
            return None
        try:
            parsed = json.loads(match.group(0))
        except ValueError:
            return None
    return parsed if isinstance(parsed, dict) else None


def _name_pattern(name: str) -> str:
    parts = []
    for ch in _light(name):
        if ch in "اآأإ":
            parts.append("[اآأإ]")
        elif ch in "یيئى":
            parts.append("[یيئى]")
        elif ch in "کك":
            parts.append("[کك]")
        elif ch in "هةۀ":
            parts.append("[هةۀ]")
        elif ch.isspace() or ch == "\u200c":
            parts.append(r"[\s\u200c]+")
        else:
            parts.append(re.escape(ch))
    return "".join(parts)


def _mentions(text: str, roster: list[dict]) -> tuple[list[tuple[int, int, list[dict], str]], bool]:
    spans: list[tuple[int, int, list[dict], str]] = []
    taken: list[tuple[int, int]] = []

    def free(a: int, b: int) -> bool:
        return all(b <= s or a >= e for s, e in taken)

    for person in sorted(roster, key=lambda p: -len(p["name"])):
        if len(person["_n"]) < 3:
            continue
        for m in re.finditer(rf"(?<![\w]){_name_pattern(person['name'])}(?![\w])", text):
            if free(m.start(), m.end()):
                spans.append((m.start(), m.end(), [person], m.group(0)))
                taken.append((m.start(), m.end()))
    tokens: dict[str, list[dict]] = {}
    for person in roster:
        for tok in person["_tokens"]:
            if len(tok) >= 3:
                tokens.setdefault(tok, []).append(person)
    for m in re.finditer(r"(?:(?<=\s)|^)(?:به|برای|واسه|و|،|,)\s+([^\s،,]+)", text):
        word = m.group(1)
        key = norm(word)
        if key in tokens and free(m.start(1), m.end(1)):
            people = tokens[key]
            spans.append((m.start(1), m.end(1), people, word))
            taken.append((m.start(1), m.end(1)))
    all_users = bool(_ALL_USERS.search(norm(text)))
    spans.sort(key=lambda s: s[0])
    return spans, all_users


def _rule_plan(text: str, roster: list[dict], actor: Employee) -> dict:
    light = _light(text)
    n = norm(text)
    creating = _creating_task(text)
    spans, all_users = _mentions(light, roster)
    people = [{"id": s[2][0]["id"] if len(s[2]) == 1 else "", "spoken": s[3]} for s in spans]
    if _is_tell(text):
        told = _tell_plan(light, roster, actor)
        if told:
            return told
    extra = _extra_assign(light, roster, actor)
    if extra:
        return extra
    if creating:
        body = light
        for start, end, _p, _w in sorted(spans, key=lambda s: -s[0]):
            body = body[:start] + " ⟂ " + body[end:]
        verb = _CREATE_VERB.search(body)
        if verb:
            body = body[:verb.start()]
        task_word = _TASK_WORD.search(body)
        if task_word:
            body = body[task_word.end():]
        body = re.sub(r"(?:^|\s)(?:به|برای|واسه)\s+⟂", " ⟂", body)
        body = re.sub(r"⟂(?:\s*(?:و|،|,)\s*⟂)*", " ", body)
        body = re.sub(r"(?:همه\s*(?:ی\s*)?(?:کاربران|کارمندان|کارکنان|اعضا|پرسنل|افراد|تیم)|کل\s*تیم)", " ", body)
        body = re.sub(r"^[\s\u200c]*(?:های|ها)[\s\u200c]+", "", body.strip())
        body = re.sub(r"\s+(?:رو|را)\s*$", "", body.strip())
        pieces = [
            p for p in re.split(r"\s+و\s+(?:(?:تسک|وظیفه)(?:[\s\u200c]*(?:های|ها))?\s+)?|،|,|\s+همچنین\s+", body)
            if p.strip(" ⟂")
        ]
        tasks = []
        for piece in pieces:
            title = _clean_title(piece.replace("⟂", " "), actor)
            if title:
                tasks.append({"title": title, "priority": _spoken_priority(piece), "task_type": "Management"})
        dept = ""
        dept_match = re.search(r"(?:واحد|بخش|دپارتمان|بچه\s*ها(?:ی)?|پرسنل)\s+(\S+)", n)
        if dept_match and dept_match.group(1) in _DEPTS:
            dept = _DEPTS[dept_match.group(1)]
        return {
            "intent": "create_tasks",
            "groups": [{"people": people, "all_users": all_users, "department": dept, "tasks": tasks}],
        }
    if not people and not all_users and (_is_follow_ask(text) or _is_activity_ask(text) or _REPORT_WORD.search(n)):
        asked, _team, _warn = _question_people(text, roster)
        if asked and not _team:
            people = [{"id": p["id"], "spoken": p["name"]} for p in asked]
    if _is_follow_ask(text):
        return {"intent": "followups", "report": {"people": people, "all_users": all_users or not people}}
    if _is_activity_ask(text) or _REPORT_WORD.search(n):
        return {"intent": "daily_report", "report": {"people": people, "all_users": all_users or not people}}
    return {"intent": "other"}


def _spoken_priority(text: str) -> str:
    n = norm(text)
    if re.search(r"بحرانی", n):
        return "Critical"
    if re.search(r"فوری|اورژانس", n):
        return "Urgent"
    if re.search(r"(?<!\S)کم(?!\S)", n):
        return "Low"
    if re.search(r"متوسط", n):
        return "Medium"
    return "High"


def _task_title(said: str, actor: Employee) -> str:
    raw = re.sub(r"(?<!\S)رو(?!\S)", "را", (said or "").strip())
    title = _clean_title(re.sub(r"^(?:که|این(?:\s*را)?|یه|یک)\s+", "", raw), actor)
    title = re.sub(r"\s+را\s+انجام\s+(?:بده(?:ند|ن|ید)?|کن(?:ند|ید|ه)?)$", "", title)
    title = re.sub(r"\s+انجام\s+(?:بده(?:ند|ن|ید)?|کن(?:ند|ید|ه)?)$", "", title)
    return _polish_order(title)


def _polish_order(title: str) -> str:
    text = re.sub(r"^(?:که|لطفا)\s+", "", (title or "").strip())
    if re.search(r"زنگ\s*بزن", text):
        target = re.sub(r"(?:یه\s+)?زنگ\s*بزن(?:ه|د|ید|ن)?", "", text)
        target = re.sub(r"^(?:به|با)\s+", "", target).strip(" ،.")
        return f"تماس با {target}".strip() if target else "تماس بگیرد"
    text = re.sub(r"تماس\s*بگیر(?:ه|د)?", "تماس بگیرد", text)
    return text.strip(" :،.-")


def _people_group(span: str, roster: list[dict]) -> tuple[list[dict], bool]:
    span = re.sub(r"^(?:برو(?:ید)?\s+)?(?:به|برای|پیش|سراغ)\s+", "", (span or "").strip())
    all_users = bool(_ALL_USERS.search(norm(span)))
    parts = [p.strip(" :،.") for p in re.split(r"\s+و\s+|،|,", span) if p.strip(" :،.")]
    if not parts:
        spans, mentioned_all = _mentions(span, roster)
        people = [{"id": s[2][0]["id"] if len(s[2]) == 1 else "", "spoken": s[3]} for s in spans]
        return people, all_users or mentioned_all
    people = []
    for part in parts:
        if _is_everyone(part):
            all_users = True
            continue
        matches = resolve_person(part, roster)
        if len(matches) == 1:
            people.append({"id": matches[0]["id"], "spoken": part})
        else:
            people.append({"id": "", "spoken": part})
    return people, all_users


def _extra_assign(light: str, roster: list[dict], actor: Employee) -> dict | None:
    specs = [
        (r"^(.+?)\s+باید\s+(.+?)\s+را\s+انجام\s+بده", 1, 2),
        (r"(?:^|\s)از\s+(.+?)\s+بخواه(?:ید|ن)?\s+(.+)$", 1, 2),
        (r"^(.+?)\s+را\s+(?:به|برای)\s+(.+?)\s+(?:بسپار|محول|واگذار)", 2, 1),
        (r"(?:به|برای)\s+(.+?)\s+(?:بسپار|محول\s*کن|واگذار\s*کن)\s+(?:که\s+)?(.+)$", 1, 2),
    ]
    for pattern, who_i, title_i in specs:
        match = re.search(pattern, light)
        if not match:
            continue
        people, all_users = _people_group(match.group(who_i), roster)
        title = _task_title(match.group(title_i), actor)
        if not title or not (people or all_users):
            continue
        return {
            "intent": "create_tasks",
            "groups": [{
                "people": people,
                "all_users": all_users,
                "department": "",
                "tasks": [{"title": title, "priority": _spoken_priority(light), "task_type": "Management"}],
            }],
        }
    return None


def _is_work_question(text: str) -> bool:
    n = norm(text)
    if _FOLLOW_WORD.search(n) and not re.search(r"تسک|وظیف|کارها|چه\s*کار|چیکار|چی\s*کار", n):
        return False
    return bool(re.search(
        r"چه\s*کار|چیکار|چی\s*کار|انجام\s*داد|انجام\s*داده|پیگیری\s*ها.{0,20}داشت",
        n,
    ))


def _creating_task(text: str) -> bool:
    n = norm(text)
    if _is_tell(text):
        return True
    return bool(_CREATE_VERB.search(n)) and bool(_TASK_WORD.search(n) or re.search(r"(?<![\w])کار(?![\w])", n))


def _is_tell(text: str) -> bool:
    if _is_work_question(text):
        return False
    n = norm(text)
    if not _TELL_WORD.search(n):
        return False
    return bool(re.search(r"(?:برو|برید)\s+(?:به|پیش|سراغ)|(?:به|برای|پیش|سراغ)\s+\S.{0,80}?بگو", n))


def _is_activity_ask(text: str) -> bool:
    if _is_work_question(text):
        return True
    n = norm(text)
    if _is_tell(text) or "چطور" in n:
        return False
    return bool(_ACTIVITY_WORD.search(n))


def _is_follow_ask(text: str) -> bool:
    n = norm(text)
    if re.search(r"بخواه|بسپار|محول|واگذار|باید", n):
        return False
    return bool(_FOLLOW_WORD.search(n)) and not _is_tell(text) and not _creating_task(text) and "چطور" not in n


def _tell_plan(light: str, roster: list[dict], actor: Employee) -> dict | None:
    pattern = re.compile(
        r"(?:برو(?:ید)?\s+)?(?:به|برای|پیش|سراغ)\s+(.+?)\s+بگو(?:یید|ید|ین)?\s+"
        r"(.+?)"
        r"(?=(?:\s*(?:و|بعد|سپس|،|,)\s+)+(?:برو(?:ید)?\s+)?(?:به|برای|پیش|سراغ)\s+.+?\s+بگو|$)",
        re.S,
    )
    chunks = [(m.group(1), m.group(2)) for m in pattern.finditer(light)]
    if not chunks:
        parts = re.split(r"بگو(?:یید|ید|ین)?", light, maxsplit=1)
        if len(parts) == 2 and parts[1].strip():
            chunks = [(parts[0], parts[1])]
    groups = []
    for who, said in chunks:
        people, all_users = _people_group(who, roster)
        title = _task_title(said, actor)
        if not title:
            continue
        groups.append({
            "people": people,
            "all_users": all_users,
            "department": "",
            "tasks": [{"title": title, "priority": _spoken_priority(said), "task_type": "Management"}],
        })
    if not groups:
        return None
    return {"intent": "create_tasks", "groups": groups}


def _wants_file(text: str) -> bool:
    return bool(_FILE_WORD.search(norm(text)))


def _is_direct_assign(text: str) -> bool:
    n = norm(text)
    return bool(re.search(
        r"باید\s+.+\s+را\s+انجام\s+بده|بخواه|را\s+(?:به|برای)\s+.+\s+(?:بسپار|محول|واگذار)|(?:بسپار|محول\s*کن|واگذار\s*کن)\s+(?:که\s+)?",
        n,
    ))


def _wants_llm(text: str) -> bool:
    n = norm(text)
    if _is_tell(text) or _is_activity_ask(text) or _is_follow_ask(text) or _is_direct_assign(text):
        return True
    has_create = bool(_CREATE_VERB.search(n))
    has_report = bool(_REPORT_WORD.search(n))
    if not has_create and not has_report:
        return False
    if classify_intent(text) in READ_INTENTS and not _TASK_WORD.search(n):
        return False
    return True


def _build_task_plan(raw: dict, text: str, roster: list[dict], actor: Employee) -> dict:
    items: list[dict] = []
    warnings: list[str] = []
    seen: set[tuple[str, str]] = set()
    by_id = {p["id"]: p for p in roster}
    others = [p for p in roster if p["id"] != actor.id]
    groups = raw.get("groups") if isinstance(raw.get("groups"), list) else []
    to_me = re.search(r"(?<!\S)(به|برای|واسه)\s+(?:من|خودم)(?!\S)", _light(text))
    me_with_prep = re.compile(rf"(?:به|برای|واسه)\s+{re.escape(actor.full_name or '')}")
    for group in groups:
        if not isinstance(group, dict):
            continue
        tasks = [t for t in (group.get("tasks") or []) if isinstance(t, (dict, str))]
        clean_tasks = []
        for task in tasks:
            if isinstance(task, str):
                task = {"title": task}
            title = _clean_title(task.get("title") or "", actor)
            if not title:
                continue
            if to_me and actor.full_name and actor.full_name in title and not me_with_prep.search(title):
                title = title.replace(actor.full_name, f"{to_me.group(1)} {actor.full_name}", 1)
            priority = _clean_priority(task.get("priority"))
            if priority == "Medium" and "متوسط" not in norm(text):
                priority = "High"
            clean_tasks.append({
                "title": title,
                "description": str(task.get("description") or "").strip()[:2000],
                "priority": priority,
                "deadline": _clean_deadline(task.get("deadline")),
                "task_type": "Management",
            })
        if not clean_tasks:
            continue
        receivers: list[dict] = []
        pending: list[tuple[str, list[dict]]] = []
        everyone = bool(group.get("all_users"))
        entries = []
        for entry in group.get("people") or []:
            spoken = entry.get("spoken") if isinstance(entry, dict) else entry
            if spoken and _is_everyone(str(spoken)):
                everyone = True
            else:
                entries.append(entry)
        if everyone:
            receivers.extend(others)
        dept = str(group.get("department") or "").strip()
        if dept:
            wanted = {_DEPTS.get(norm(dept), dept), dept}
            receivers.extend(p for p in roster if p["department"] in wanted or norm(p["department"]) == norm(dept))
            if not any(p["department"] in wanted or norm(p["department"]) == norm(dept) for p in roster):
                warnings.append(f"در واحد «{dept}» کاربر فعالی پیدا نشد.")
        for entry in entries:
            matches, spoken = _person_from_llm(entry, roster, actor, text)
            if len(matches) == 1:
                receivers.append(matches[0])
            elif spoken:
                pending.append((spoken, matches))
        named_someone = bool(entries) or everyone or bool(dept)
        if not receivers and not pending and not named_someone and actor.id in by_id:
            receivers.append(by_id[actor.id])
        unique: list[dict] = []
        for person in receivers:
            if person["id"] not in {u["id"] for u in unique}:
                unique.append(person)
        for person in unique:
            for task in clean_tasks:
                key = (person["id"], norm(task["title"]))
                if key in seen:
                    continue
                seen.add(key)
                items.append({**task, "assigned_to_id": person["id"], "assigned_to_name": person["name"], "spoken": ""})
        for spoken, matches in pending:
            if matches:
                names = "، ".join(p["name"] for p in matches[:6])
                warnings.append(f"برای «{spoken}» چند نفر پیدا شد ({names})؛ مسئول درست را انتخاب کنید.")
            else:
                warnings.append(f"«{spoken}» در فهرست کاربران فعال پیدا نشد؛ مسئول را انتخاب کنید.")
            for task in clean_tasks:
                items.append({
                    **task,
                    "assigned_to_id": "",
                    "assigned_to_name": "",
                    "spoken": spoken,
                    "candidates": [_public(p) for p in matches[:6]],
                })
    if len(items) > MAX_ITEMS:
        warnings.append(f"حداکثر {fa_num(MAX_ITEMS)} وظیفه در یک دستور ثبت می‌شود.")
        items = items[:MAX_ITEMS]
    for idx, item in enumerate(items):
        item["key"] = f"r{idx}"
    if not items:
        return {
            "intent": "create_tasks",
            "response": "عنوان وظیفه یا نام کارمند را دقیق متوجه نشدم. لطفاً دوباره بگویید؛ مثلاً: «برای علی رضایی تسک تماس با مشتری را ثبت کن».",
            "items": [],
            "warnings": warnings,
        }
    people = {i["assigned_to_id"] or f"?{i['spoken']}" for i in items}
    response = f"{fa_num(len(items))} وظیفه برای {fa_num(len(people))} نفر. قبل از ارسال، نام و عنوان را بررسی کنید."
    return {"intent": "create_tasks", "response": response, "items": items, "warnings": warnings}


_ASK_SKIP = {
    "دیروز", "پریروز", "امروز", "امروزه", "پری", "روز", "چه", "کاری", "کار", "کارها", "کارهایی",
    "انجام", "داد", "داده", "دادن", "کرد", "کرده", "کردن", "کردند", "شد", "شده",
    "پریروز", "کارهایی", "کارهای", "آیا", "داشت", "داشتند", "داشته", "پیگیری", "پیگیریها", "پیگیریهایی",
    "گزارش", "روزانه", "رو", "را", "بده", "بگو", "من", "تیم", "بچه", "بچهها", "کاربران", "همه",
    "هر", "کس", "نفر", "لطفا", "برای", "از", "در", "به", "و", "که", "چی", "چطور", "وضعیت",
    "نشان", "میخوام", "میخواهم", "برام", "اون", "این", "یک", "یه", "ها", "های", "شون", "شان",
    "ثبت", "شده", "نشد", "نیست", "بود", "باشه", "کن", "کنه", "کنند",
    "هفته", "هفتهی", "پیش", "قبل", "گذشته", "اخیر", "ماه", "ماهه", "شنبه", "یکشنبه", "دوشنبه", "سهشنبه", "سه",
    "چهارشنبه", "پنجشنبه", "جمعه", "کسانی", "کسایی", "کسی", "کی", "کیا", "کیها", "چند", "چندتا", "تا", "کدوم", "کدام",
    "افرادی", "تماس", "زنگ", "زد", "زدن", "زدند", "زده", "گرفت", "گرفتن", "گرفتند", "با", "دکتر", "مشتری", "مشتریها",
    "پزشک", "پزشکان", "دکترها", "دادند", "داشتن", "ویزیت", "رفت", "رفتن", "ملاقات", "دو", "چهار", "پنج", "شش", "هفت",
    "ده", "اول", "آخر", "اخر", "مهر", "آبان", "شهریور", "دی", "نتیجه", "نتایج", "خلاصه", "اکسل", "فایل", "لیست", "ای",
}


def _wants_team(text: str) -> bool:
    n = norm(text)
    return bool(re.search(r"چه\s*کس|کیا|کیها|کی\s*ها|چه\s*افراد|چند\s*نفر|کدوم\s*(?:نفر|ها)|تیم\s*من|بچه\s*ها|کل\s*تیم|همه\s*(?:ی\s*)?(?:کاربران|بچه|پرسنل|نفرات)?|هر\s*(?:کس|نفر|کی)|کاربران", n))


def _question_people(text: str, roster: list[dict]) -> tuple[list[dict], bool, list[str]]:
    tokens = [tok for tok in norm(text).split() if tok]
    warnings: list[str] = []
    found: list[dict] = []
    seen: set[str] = set()
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
        if tok in _ASK_SKIP:
            i += 1
            continue
        if nxt and nxt not in _ASK_SKIP:
            pair = resolve_person(f"{tok} {nxt}", roster)
            if len(pair) == 1:
                if pair[0]["id"] not in seen:
                    found.append(pair[0])
                    seen.add(pair[0]["id"])
                i += 2
                continue
        matches = resolve_person(tok, roster)
        if len(matches) == 1:
            if matches[0]["id"] not in seen:
                found.append(matches[0])
                seen.add(matches[0]["id"])
        elif len(matches) > 1:
            warnings.append(f"برای «{tok}» چند نفر پیدا شد: " + "، ".join(p["name"] for p in matches[:4]) + ". نام کامل را بگویید.")
        elif len(tok) >= 4:
            warnings.append(f"«{tok}» در فهرست کاربران فعال پیدا نشد.")
        i += 1
    if _wants_team(text) and not found:
        return list(roster), True, warnings
    return found, False, warnings


def _report_people(raw: dict, text: str, roster: list[dict], actor: Employee) -> tuple[list[dict], list[str]]:
    report = raw.get("report") if isinstance(raw.get("report"), dict) else {}
    entries = list(report.get("people") or [])
    for group in raw.get("groups") or []:
        if isinstance(group, dict):
            entries.extend(group.get("people") or [])
    warnings: list[str] = []
    chosen: list[dict] = []
    everyone = bool(_ALL_USERS.search(norm(text)))
    for entry in entries:
        spoken = entry.get("spoken") if isinstance(entry, dict) else entry
        if spoken and _is_everyone(str(spoken)):
            everyone = True
            continue
        matches, spoken = _person_from_llm(entry, roster, actor, text)
        if len(matches) == 1:
            chosen.append(matches[0])
        elif matches:
            warnings.append(f"برای «{spoken}» چند نفر پیدا شد: " + "، ".join(p["name"] for p in matches[:6]) + ". نام کامل را بگویید.")
        elif spoken:
            warnings.append(f"«{spoken}» در فهرست کاربران فعال پیدا نشد.")
    if everyone or (not chosen and not warnings):
        chosen = chosen + list(roster)
    unique: list[dict] = []
    for person in chosen:
        if person["id"] not in {u["id"] for u in unique}:
            unique.append(person)
    return unique, warnings


def _report_range(raw: dict, text: str) -> tuple[date, date]:
    today = _today()
    parsed = parse_date_range(text, today)
    if parsed:
        start, end = parsed
    else:
        report = raw.get("report") if isinstance(raw.get("report"), dict) else {}
        try:
            start = date.fromisoformat(str(report.get("start_date") or "")[:10])
            end = date.fromisoformat(str(report.get("end_date") or "")[:10])
        except ValueError:
            start, end = today, today
    if start > end:
        start, end = end, start
    end = min(end, today)
    start = min(start, end)
    if (end - start).days + 1 > MAX_REPORT_DAYS:
        start = end - timedelta(days=MAX_REPORT_DAYS - 1)
    return start, end


def _tehran_day(value) -> str:
    dt = parse_dt(value)
    return dt.astimezone(TEHRAN).date().isoformat() if dt else ""


def _span_label(start: date, end: date) -> str:
    if start == end:
        return _day_label(start)
    return f"{_day_label(start)} تا {_day_label(end)}"


def _snip(text: str, limit: int = 72) -> str:
    plain = re.sub(r"\s+", " ", to_plain_report(text or "")).strip()
    if len(plain) <= limit:
        return plain
    return plain[:limit].rstrip() + "…"


def _bounds(start: date, end: date) -> tuple[datetime, datetime]:
    start_dt = datetime(start.year, start.month, start.day, tzinfo=TEHRAN)
    end_dt = datetime(end.year, end.month, end.day, tzinfo=TEHRAN) + timedelta(days=1)
    return start_dt, end_dt


def _follow_mode(text: str) -> str:
    return "overdue" if re.search(r"معوق|عقب\s*افتاده|انجام\s*نشده", norm(text)) else "logged"


def _load_followups(db: Session, people: list[dict], start: date, end: date, mode: str) -> list:
    from ..models import Customer

    ids = [p["id"] for p in people]
    if not ids:
        return []
    start_dt, end_dt = _bounds(start, end)
    q = db.query(FollowUp).filter(FollowUp.created_by_id.in_(ids))
    if mode == "overdue":
        q = q.filter((FollowUp.status == "overdue") | ((FollowUp.status == "scheduled") & (FollowUp.due_at < utcnow())))
    else:
        q = q.filter(
            ((FollowUp.created_date >= start_dt) & (FollowUp.created_date < end_dt))
            | ((FollowUp.completed_at.isnot(None)) & (FollowUp.completed_at >= start_dt) & (FollowUp.completed_at < end_dt))
        )
    rows = q.order_by(FollowUp.created_date.asc()).limit(2000).all()
    customers = {}
    out = []
    for row in rows:
        cust = None
        if row.customer_id:
            cust = customers.get(row.customer_id)
            if cust is None and row.customer_id not in customers:
                cust = db.get(Customer, row.customer_id)
                customers[row.customer_id] = cust
            else:
                cust = customers.get(row.customer_id)
        person = next((p for p in people if p["id"] == row.created_by_id), None)
        out.append({
            "person_id": row.created_by_id or "",
            "person": (person or {}).get("name") or row.created_by_name or "",
            "at": row.completed_at or row.created_date,
            "customer": cust.name if cust else (row.title or ""),
            "city": cust.city if cust else "",
            "kind": cust.kind if cust else "",
            "channel": row.channel or "",
            "happened": (row.happened or row.notes or "").strip(),
            "result": (row.result or row.happened or row.notes or "").strip(),
            "remaining": (row.remaining or "").strip(),
            "status": row.status or "",
        })
    return out


def _follow_card(rows: list[dict], people: list[dict], start: date, end: date, mode: str, named: bool, deliver: bool) -> dict:
    from ..catalog import CHANNEL_LABELS

    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(row["person_id"], []).append(row)
    shown = people if named else [p for p in people if grouped.get(p["id"])]
    idle = 0 if named else len(people) - len(shown)
    lines = []
    for person in shown[:PREVIEW_PEOPLE]:
        own = grouped.get(person["id"]) or []
        last = own[-1] if own else None
        lines.append({
            "name": person["name"],
            "count": len(own),
            "count_fa": fa_num(len(own)),
            "last_customer": (last or {}).get("customer") or "",
            "last_result": _snip((last or {}).get("result") or "", 64),
            "last_at": fa_jalali_date((last or {}).get("at")) if last else "",
        })
    preview = []
    if len(shown) == 1 and len(rows) <= 4 and not deliver:
        for row in rows[:4]:
            preview.append({
                "at": fa_jalali_date(row["at"]) if row["at"] else "",
                "customer": row["customer"],
                "result": _snip(row["result"], 80),
                "channel": CHANNEL_LABELS.get(row["channel"], row["channel"]),
            })
    title = "پیگیری‌های معوق" if mode == "overdue" else "پیگیری‌های انجام‌شده"
    return {
        "kind": "followups",
        "title": title,
        "span": _span_label(start, end),
        "total": len(rows),
        "total_fa": fa_num(len(rows)),
        "people_fa": fa_num(len([p for p in people if grouped.get(p["id"])])),
        "idle_fa": fa_num(idle) if idle else "",
        "lines": lines,
        "more_fa": fa_num(max(0, len(shown) - PREVIEW_PEOPLE)),
        "preview": preview,
        "excel": bool(rows),
        "deliver": bool(deliver and rows),
        "query": {
            "kind": "followups",
            "people": [p["id"] for p in people],
            "start": start.isoformat(),
            "end": end.isoformat(),
            "mode": mode,
        },
    }


def _work_facts(db: Session, people: list[dict], start: date, end: date) -> list[dict]:
    from .reports import _daily_rows_in_window, _report_day

    ids = [p["id"] for p in people]
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    day_set = {d.isoformat() for d in days}
    start_dt, end_dt = _bounds(start, end)
    reports = _daily_rows_in_window(db, ids, start.isoformat(), end.isoformat()) if ids else {}
    report_map: dict[tuple[str, str], str] = {}
    for uid, rows in reports.items():
        for row in rows:
            day = _report_day(row)
            if day in day_set and (uid, day) not in report_map:
                report_map[(uid, day)] = row.work_report_text or ""
    done: dict[tuple[str, str], list[str]] = {}
    if ids:
        for task in db.query(Task).filter(
            Task.assigned_to_id.in_(ids),
            Task.status == "Done",
            Task.finished_at >= (start - timedelta(days=1)).isoformat(),
        ).all():
            day = _tehran_day(task.finished_at)
            if day in day_set:
                done.setdefault((task.assigned_to_id, day), []).append(task.title)
    worked: dict[tuple[str, str], float] = {}
    if ids:
        from ..domains.time_ledger import union_seconds_by
        _rows = db.query(TimeEntry).filter(
            TimeEntry.employee_id.in_(ids),
            TimeEntry.kind == "work",
            TimeEntry.ended_at.is_not(None),
            TimeEntry.started_at >= start_dt,
            TimeEntry.started_at < end_dt,
        ).all()
        # v6.5: concurrent tasks are counted once per person
        worked = union_seconds_by(_rows, lambda entry: (entry.employee_id, _tehran_day(entry.started_at)))
    follows: dict[tuple[str, str], int] = {}
    if ids:
        for row in db.query(FollowUp).filter(
            FollowUp.created_by_id.in_(ids),
            FollowUp.created_date >= start_dt,
            FollowUp.created_date < end_dt,
        ).all():
            key = (row.created_by_id, _tehran_day(row.created_date))
            follows[key] = follows.get(key, 0) + 1
    facts = []
    for person in people:
        for day in days:
            key = (person["id"], day.isoformat())
            facts.append({
                "person_id": person["id"],
                "person": person["name"],
                "day": day.isoformat(),
                "day_label": _day_label(day),
                "text": report_map.get(key, ""),
                "done": done.get(key, []),
                "seconds": worked.get(key, 0),
                "follows": follows.get(key, 0),
            })
    return facts


def _work_card(facts: list[dict], people: list[dict], start: date, end: date, deliver: bool) -> dict:
    by_person: dict[str, list[dict]] = {}
    for fact in facts:
        by_person.setdefault(fact["person_id"], []).append(fact)
    lines = []
    for person in people[:PREVIEW_PEOPLE]:
        own = by_person.get(person["id"]) or []
        filled = [f for f in own if (f["text"] or "").strip()]
        latest = next((f for f in reversed(filled)), None)
        done_titles = [title for f in own for title in f["done"]]
        report = " ".join(to_plain_report(f["text"]).strip() for f in filled)
        shown = [] if deliver else done_titles[:6]
        lines.append({
            "name": person["name"],
            "count": len(filled),
            "count_fa": fa_num(len(filled)),
            "days_fa": fa_num(len(own)),
            "snippet": _snip(report or (latest or {}).get("text") or "", 90),
            "report": "" if deliver else (report if len(report) <= 220 else ""),
            "tasks": shown,
            "task_count": len(done_titles),
            "task_count_fa": fa_num(len(done_titles)),
            "task_more_fa": fa_num(len(done_titles) - len(shown)) if len(done_titles) > len(shown) else "",
            "last_at": (latest or {}).get("day_label") or "",
        })
    report_len = sum(len(to_plain_report(f["text"] or "")) for f in facts)
    done_n = sum(len(f["done"]) for f in facts)
    rich = (not deliver) and len(people) == 1 and report_len <= 220 and done_n <= 6
    return {
        "kind": "work",
        "title": "گزارش کار و وظایف انجام‌شده",
        "rich": rich,
        "span": _span_label(start, end),
        "total": sum(1 for f in facts if (f["text"] or "").strip()),
        "total_fa": fa_num(sum(1 for f in facts if (f["text"] or "").strip())),
        "done_fa": fa_num(done_n),
        "people_fa": fa_num(len(people)),
        "idle_fa": "",
        "lines": lines,
        "more_fa": fa_num(max(0, len(people) - PREVIEW_PEOPLE)),
        "preview": [],
        "excel": bool(facts),
        "deliver": bool(deliver),
        "query": {
            "kind": "work",
            "people": [p["id"] for p in people],
            "start": start.isoformat(),
            "end": end.isoformat(),
            "mode": "logged",
        },
    }


def _paint_sheet(sheet, headers, rows, widths, title, subtitle, table_name):
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo

    font_name = "Vazirmatn"
    title_font = Font(name=font_name, bold=True, color="FFFFFF", size=14)
    header_font = Font(name=font_name, bold=True, color="FFFFFF", size=11)
    body_font = Font(name=font_name, size=11)
    meta_font = Font(name=font_name, size=10, color="134E4A")
    title_fill = PatternFill("solid", fgColor="0F766E")
    header_fill = PatternFill("solid", fgColor="115E59")
    alt_fill = PatternFill("solid", fgColor="F0FDFA")
    meta_fill = PatternFill("solid", fgColor="CCFBF1")
    thin = Border(
        left=Side(style="thin", color="99F6E4"), right=Side(style="thin", color="99F6E4"),
        top=Side(style="thin", color="99F6E4"), bottom=Side(style="thin", color="99F6E4"),
    )
    center = Alignment(horizontal="center", vertical="center", wrap_text=True, readingOrder=2)
    right = Alignment(horizontal="right", vertical="center", wrap_text=True, readingOrder=2)
    sheet.sheet_view.rightToLeft = True
    sheet.sheet_properties.tabColor = "0F766E"
    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToPage = True
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.page_setup.rightToLeft = True
    sheet.sheet_properties.pageSetUpPr.fitToPage = True
    last_col = get_column_letter(len(headers))
    sheet.merge_cells(f"A1:{last_col}1")
    sheet.merge_cells(f"A2:{last_col}2")
    head = sheet.cell(1, 1, title)
    head.font = title_font
    head.fill = title_fill
    head.alignment = center
    meta = sheet.cell(2, 1, subtitle)
    meta.font = meta_font
    meta.fill = meta_fill
    meta.alignment = right
    for col in range(2, len(headers) + 1):
        sheet.cell(1, col).fill = title_fill
        sheet.cell(2, col).fill = meta_fill
    for col, text in enumerate(headers, 1):
        cell = sheet.cell(3, col, text)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center
        cell.border = thin
    for r_i, values in enumerate(rows, 4):
        for col, value in enumerate(values, 1):
            cell = sheet.cell(r_i, col, value if value not in (None, "") else "—")
            cell.font = body_font
            cell.alignment = center if col <= 2 else right
            cell.border = thin
            if (r_i - 3) % 2 == 0:
                cell.fill = alt_fill
    for col, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    sheet.row_dimensions[1].height = 28
    sheet.row_dimensions[2].height = 22
    sheet.freeze_panes = "A4"
    sheet.sheet_view.zoomScale = 120
    if rows:
        table = Table(displayName=table_name, ref=f"A3:{last_col}{3 + len(rows)}")
        table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
        sheet.add_table(table)


def _excel_bytes(kind: str, card: dict, detail: list[dict], span: str) -> bytes:
    import base64
    from io import BytesIO
    from openpyxl import Workbook

    book = Workbook()
    if kind == "followups":
        from ..catalog import CHANNEL_LABELS, KIND_LABELS
        from ..domains.crm import FOLLOW_STATUS_FA

        labels = {"channel": CHANNEL_LABELS, "kind": KIND_LABELS, "status": FOLLOW_STATUS_FA}
        by_person: dict[str, list[dict]] = {}
        order: list[str] = []
        for row in detail:
            if row["person"] not in by_person:
                order.append(row["person"])
            by_person.setdefault(row["person"], []).append(row)
        summary_rows = []
        for name in order:
            own = by_person[name]
            last = own[-1]
            summary_rows.append([fa_num(len(summary_rows) + 1), name, fa_num(len(own)), last.get("customer") or "—", _snip(last.get("result") or "", 180) or "—"])
        summary = book.active
        summary.title = "به تفکیک نفر"
        _paint_sheet(
            summary,
            ["ردیف", "پیگیری‌کننده", "تعداد", "آخرین طرف", "آخرین نتیجه"],
            summary_rows,
            [8, 24, 12, 28, 42],
            card["title"],
            span,
            "ByPerson",
        )
        sheet = book.create_sheet("جزئیات")
        _paint_sheet(
            sheet,
            ["ردیف", "زمان", "پیگیری‌کننده", "طرف پیگیری", "نوع", "شهر", "کانال", "اتفاق", "نتیجه", "باقی‌مانده", "وضعیت"],
            [[
                fa_num(i),
                fa_jalali_date(row["at"]) if row.get("at") else "—",
                row.get("person") or "—",
                row.get("customer") or "—",
                labels.get("kind", {}).get(row.get("kind"), row.get("kind") or "—"),
                row.get("city") or "—",
                labels.get("channel", {}).get(row.get("channel"), row.get("channel") or "—"),
                row.get("happened") or "—",
                row.get("result") or "—",
                row.get("remaining") or "—",
                labels.get("status", {}).get(row.get("status"), row.get("status") or "—"),
            ] for i, row in enumerate(detail, 1)],
            [8, 16, 22, 26, 14, 14, 16, 36, 36, 28, 16],
            card["title"],
            span,
            "FollowDetail",
        )
    else:
        sheet = book.active
        sheet.title = "گزارش کار"
        _paint_sheet(
            sheet,
            ["ردیف", "تاریخ", "نام", "گزارش کار", "وظایف تکمیل‌شده", "زمان کار", "پیگیری"],
            [[
                fa_num(i),
                row["day_label"],
                row["person"],
                to_plain_report(row["text"]) or "ثبت نشده",
                "، ".join(row["done"]) or "—",
                fa_duration(row["seconds"]) if row["seconds"] else "—",
                fa_num(row["follows"]) if row["follows"] else "—",
            ] for i, row in enumerate(detail, 1)],
            [8, 22, 22, 55, 36, 18, 12],
            "گزارش کار",
            span,
            "WorkDays",
        )
        done_rows = []
        for row in detail:
            for title in row.get("done") or []:
                done_rows.append([fa_num(len(done_rows) + 1), row["day_label"], row["person"], title])
        done_sheet = book.create_sheet("وظایف انجام‌شده")
        _paint_sheet(
            done_sheet,
            ["ردیف", "تاریخ", "نام", "وظیفه انجام‌شده"],
            done_rows,
            [8, 22, 22, 42],
            "وظایف انجام‌شده",
            span,
            "DoneTasks",
        )
    out = BytesIO()
    book.save(out)
    return base64.b64encode(out.getvalue()).decode("ascii")


def _public_card(card: dict) -> dict:
    return {k: v for k, v in card.items() if not k.startswith("_")}


def build_daily_report(db: Session, people: list[dict], start: date, end: date) -> str:
    facts = _work_facts(db, people, start, end)
    lines = []
    for fact in facts:
        if (fact["text"] or "").strip():
            lines.append(f"{fact['person']} {_snip(fact['text'], 80)}")
    return "\n".join(lines)


def _activity_text(db: Session, person: dict, start: date, end: date, with_follows: bool) -> str:
    facts = [fact for fact in _work_facts(db, [person], start, end) if fact["person_id"] == person["id"]]
    follows = _load_followups(db, [person], start, end, "logged") if with_follows else []
    by_day: dict[str, list] = {}
    for row in follows:
        by_day.setdefault(_tehran_day(row["at"]), []).append(row)
    lines = [person["name"]]
    for fact in facts:
        lines.append(fact["day_label"])
        lines.append(to_plain_report(fact["text"]).strip() or "گزارش روزانه ثبت نشده است.")
        if fact["done"]:
            lines.append("کارهای تمام‌شده: " + "، ".join(fact["done"]))
        if with_follows:
            day_rows = by_day.get(fact["day"], [])
            if day_rows:
                lines.append("پیگیری‌ها: " + "؛ ".join(
                    f"{row['customer']} — {row['result']}".strip(" —") for row in day_rows[:6]
                ))
            else:
                lines.append("پیگیری ثبت‌شده‌ای ندارد.")
        lines.append("")
    return "\n".join(lines).strip()


def _view(db: Session, text: str, raw: dict, roster: list[dict], actor: Employee, kind: str) -> dict:
    people, warnings = _report_people(raw, text, roster, actor)
    if not people:
        return {"intent": kind, "response": warnings[0] if warnings else "نام کارمند را متوجه نشدم.", "card": None}
    start, end = _report_range(raw, text)
    named = not bool(_ALL_USERS.search(norm(text))) and bool((raw.get("report") or {}).get("people") or any(
        isinstance(g, dict) and g.get("people") for g in (raw.get("groups") or [])
    ))
    if kind == "followups":
        mode = _follow_mode(text)
        rows = _load_followups(db, people, start, end, mode)
        deliver = _wants_file(text) or len(rows) > 6
        card = _follow_card(rows, people, start, end, mode, named, deliver)
        if rows:
            who = people[0]["name"] if len(people) == 1 else f"{card['people_fa']} نفر"
            response = f"{card['total_fa']} پیگیری · {who} · {card['span']}"
        else:
            who = people[0]["name"] if len(people) == 1 else "این افراد"
            response = f"در {card['span']} پیگیری ثبت‌شده‌ای برای {who} نیست."
    else:
        asked, team, name_warnings = _question_people(text, roster)
        warnings = name_warnings + [w for w in warnings if w not in name_warnings]
        if asked:
            people = asked
        elif team:
            people = list(roster)
        elif warnings:
            return {"intent": kind, "response": warnings[0], "card": None}
        if not parse_date_range(text, _today()):
            day = _today() - timedelta(days=1)
            start, end = day, day
        facts = _work_facts(db, people, start, end)
        days = (end - start).days + 1
        texts = []
        for fact in facts:
            plain = to_plain_report(fact["text"] or "").strip()
            if plain:
                texts.append((fact, plain))
        if len(people) == 1 and days <= 7 and not team and not _wants_file(text):
            return {"intent": kind, "response": _activity_text(db, people[0], start, end, "پیگیری" in norm(text)), "card": None}
        card = _work_card(facts, people, start, end, False)
        card["deliver"] = False
        card["excel"] = True
        card["rich"] = False
        who = people[0]["name"] if len(people) == 1 else f"{fa_num(len(people))} نفر"
        response = f"گزارش کار روزانه {_span_label(start, end)} برای {who} آماده است. فایل را با دکمه دریافت اکسل بگیرید."
    if card and card.get("deliver"):
        response += " · فایل اکسل آماده است"
    if warnings and card:
        card["warnings"] = warnings
    return {"intent": kind, "response": response, "card": _public_card(card) if card else None}


def plan_command(db: Session, actor: Employee, text: str) -> dict:
    text = (text or "").strip()
    if not text:
        return {"intent": "other"}
    if not _wants_llm(text):
        return {"intent": "other"}
    roster = _roster(db)
    fast = _is_tell(text) or _creating_task(text) or _extra_assign(_light(text), roster, actor) is not None or _is_follow_ask(text) or _is_activity_ask(text) or (
        bool(_REPORT_WORD.search(norm(text))) and not _creating_task(text)
    )
    raw = None if fast else _llm_plan(text, roster, actor)
    if _is_work_question(text):
        raw = _rule_plan(text, roster, actor)
        if isinstance(raw, dict):
            raw["intent"] = "daily_report"
    elif _is_tell(text):
        ruled = _rule_plan(text, roster, actor)
        if isinstance(ruled, dict) and ruled.get("intent") == "create_tasks":
            raw = ruled
        elif not isinstance(raw, dict) or raw.get("intent") != "create_tasks":
            raw = ruled if isinstance(ruled, dict) else {"intent": "create_tasks", "groups": []}
        raw["intent"] = "create_tasks"
    elif _is_follow_ask(text):
        if not raw or raw.get("intent") != "followups":
            report = raw.get("report") if isinstance(raw, dict) else None
            raw = _rule_plan(text, roster, actor)
            if isinstance(report, dict) and report.get("people"):
                raw["report"] = report
        raw["intent"] = "followups"
    elif _is_activity_ask(text):
        if not raw or raw.get("intent") != "daily_report":
            report = raw.get("report") if isinstance(raw, dict) else None
            raw = _rule_plan(text, roster, actor)
            if isinstance(report, dict) and report.get("people"):
                raw["report"] = report
        if isinstance(raw, dict):
            raw["intent"] = "daily_report"
    elif not raw or raw.get("intent") not in {"create_tasks", "daily_report", "followups", "other"}:
        raw = _rule_plan(text, roster, actor)
    intent = raw.get("intent")
    if intent == "create_tasks":
        return _build_task_plan(raw, text, roster, actor)
    if intent in {"followups", "daily_report"}:
        return _view(db, text, raw, roster, actor, intent)
    return {"intent": "other"}


def export_report(db: Session, query: dict) -> dict:
    if not isinstance(query, dict):
        raise FnError("درخواست فایل نامعتبر است.", 400)
    kind = str(query.get("kind") or "")
    try:
        start = date.fromisoformat(str(query.get("start") or "")[:10])
        end = date.fromisoformat(str(query.get("end") or "")[:10])
    except ValueError:
        raise FnError("بازه گزارش نامعتبر است.", 400)
    if start > end or (end - start).days + 1 > MAX_REPORT_DAYS:
        raise FnError("بازه گزارش نامعتبر است.", 400)
    roster = {p["id"]: p for p in _roster(db)}
    people = [roster[str(i)] for i in (query.get("people") or []) if str(i) in roster][:200]
    if not people:
        raise FnError("کسی برای گزارش انتخاب نشده.", 400)
    span = _span_label(start, end)
    if kind == "followups":
        rows = _load_followups(db, people, start, end, str(query.get("mode") or "logged"))
        card = {"title": "پیگیری‌ها", "span": span}
        payload = _excel_bytes("followups", card, rows, span)
        filename = f"پیگیری-{fa_jalali_date(start.isoformat())}.xlsx"
    elif kind == "work":
        facts = _work_facts(db, people, start, end)
        card = {"title": "گزارش کار", "span": span}
        payload = _excel_bytes("work", card, facts, span)
        filename = f"گزارش-کار-{fa_jalali_date(start.isoformat())}.xlsx"
    else:
        raise FnError("نوع گزارش نامعتبر است.", 400)
    return {"filename": filename, "content_base64": payload}


def execute_plan(db: Session, actor: Employee, items) -> dict:
    from ..engine import entity_create

    if not isinstance(items, list) or not items:
        raise FnError("وظیفه‌ای برای ثبت ارسال نشده است.", 400)
    if len(items) > MAX_ITEMS:
        raise FnError(f"حداکثر {fa_num(MAX_ITEMS)} وظیفه در یک دستور ثبت می‌شود.", 400)
    roster = {p["id"]: p for p in _roster(db)}
    clean: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = _light(item.get("title") or "").strip()[:400]
        assignee_id = str(item.get("assigned_to_id") or "")
        if not title:
            raise FnError("عنوان همه وظایف لازم است.", 400)
        if assignee_id not in roster:
            raise FnError(f"مسئول وظیفه «{title}» مشخص یا فعال نیست.", 400)
        clean.append({
            "title": title,
            "description": str(item.get("description") or "").strip()[:2000],
            "priority": _clean_priority(item.get("priority")) if item.get("priority") else "High",
            "deadline": _clean_deadline(item.get("deadline")),
            "assigned_to_id": assignee_id,
            "task_type": "Management",
        })
    since = utcnow() - timedelta(seconds=DEDUPE_SECONDS)
    recent = {
        (t.assigned_to_id, norm(t.title))
        for t in db.query(Task).filter(Task.creator_id == actor.id, Task.created_date >= since).all()
    }
    created: list[dict] = []
    skipped: list[dict] = []
    done_keys: set[tuple[str, str]] = set()
    for item in clean:
        key = (item["assigned_to_id"], norm(item["title"]))
        person = roster[item["assigned_to_id"]]
        if key in recent or key in done_keys:
            skipped.append({"title": item["title"], "assigned_to_name": person["name"]})
            continue
        done_keys.add(key)
        row = entity_create(db, "Task", actor, {
            **item,
            "assigned_to_name": person["name"],
            "department": person["department"] or actor.department or "",
            "task_type": item.get("task_type") or "Management",
            "status": "To Do",
        })
        created.append({
            "id": row.get("id"),
            "title": row.get("title"),
            "assigned_to_id": row.get("assigned_to_id"),
            "assigned_to_name": row.get("assigned_to_name"),
        })
    notified = sorted({c["assigned_to_id"] for c in created if c["assigned_to_id"] and c["assigned_to_id"] != actor.id})
    return {"ok": True, "created": created, "skipped": skipped, "notified": notified}


def handle_assistant_command(db: Session, body: dict, actor: Employee) -> dict:
    if actor.role not in ADMINS:
        raise FnError("این قابلیت فقط برای کاربران با دسترسی کامل فعال است.", 403)
    action = (body or {}).get("action") or "plan"
    if action == "plan":
        return plan_command(db, actor, str((body or {}).get("text") or ""))
    if action == "execute":
        return execute_plan(db, actor, (body or {}).get("items"))
    if action == "export":
        return export_report(db, (body or {}).get("query") or {})
    raise FnError("Unknown action", 400)
