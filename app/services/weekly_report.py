"""Weekly report, Saturday through Wednesday, for employees on Wednesday."""

from __future__ import annotations

import json
from datetime import timedelta
from html import escape

from .. import timeutil
from ..config import settings
from ..models import DailyWorkReport, Employee, Task


def _fail(message: str, status: int):
    from .auth import FnError
    raise FnError(message, status)

WEEKDAYS = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه"]
JALALI_MONTHS = [
    "فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور",
    "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند",
]


def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    if gy > 1600:
        jy = 979
        gy -= 1600
    else:
        jy = 0
        gy -= 621
    gy2 = gy + 1 if gm > 2 else gy
    days = (365 * gy) + ((gy2 + 3) // 4) - ((gy2 + 99) // 100) + ((gy2 + 399) // 400) - 80 + gd + g_d_m[gm - 1]
    jy += 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + days // 31
        jd = 1 + days % 31
    else:
        jm = 7 + (days - 186) // 30
        jd = 1 + (days - 186) % 30
    return jy, jm, jd


def _fa_date(day) -> str:
    jy, jm, jd = gregorian_to_jalali(day.year, day.month, day.day)
    return f"{timeutil.fa_num(jd)} {JALALI_MONTHS[jm - 1]} {timeutil.fa_num(jy)}"


def _weekday(day) -> str:
    return WEEKDAYS[day.weekday()]


def _weekly_allowed(emp: Employee) -> bool:
    if emp.role == "user":
        return True
    return settings.is_staging


def week_window(today=None):
    today = today or timeutil.tehran_now().date()
    if today.weekday() != 2:
        return None
    start = today - timedelta(days=4)
    days = [start + timedelta(days=i) for i in range(5)]
    return {"today": today, "start": start, "days": days}


def _finished_on(task: Task, day) -> bool:
    dt = timeutil.parse_dt(task.finished_at)
    if not dt:
        return False
    return dt.astimezone(timeutil.TEHRAN).date() == day


def _collect(db, emp: Employee, window: dict) -> list[dict]:
    dates = [d.isoformat() for d in window["days"]]
    reports = (
        db.query(DailyWorkReport)
        .filter(
            DailyWorkReport.user_id == emp.id,
            DailyWorkReport.report_date.in_(dates),
            DailyWorkReport.status != "archived",
        )
        .all()
    )
    by_date = {r.report_date: (r.work_report_text or "").strip() for r in reports}
    tasks = (
        db.query(Task)
        .filter(Task.assigned_to_id == emp.id, Task.status == "Done")
        .all()
    )
    days = []
    for day in window["days"]:
        titles = []
        for task in tasks:
            if _finished_on(task, day):
                title = (task.title or "").strip()
                if title and title not in titles:
                    titles.append(title)
        days.append({
            "date": day.isoformat(),
            "heading": f"{_weekday(day)} {_fa_date(day)}",
            "report_text": by_date.get(day.isoformat()) or "",
            "tasks": titles,
        })
    return days


def wednesday_ready(db, emp: Employee) -> dict:
    if not _weekly_allowed(emp):
        return {"enabled": False}
    window = week_window()
    if not window:
        return {"enabled": False}
    days = _collect(db, emp, window)
    today = days[-1]
    has_report = bool(today["report_text"])
    has_tasks = bool(today["tasks"])
    if not has_report and not has_tasks:
        return {"enabled": False}
    return {
        "enabled": True,
        "range_label": f"{days[0]['heading']} تا {today['heading']}",
    }


def _fallback_paragraph(day: dict) -> str:
    if day["report_text"] or day["tasks"]:
        return "کارهای این روز همان‌هایی است که در ادامه، عیناً از ثبت‌های شما آمده است."
    return "در این روز کاری ثبت نشده است."


def _ground_paragraphs(days: list[dict], paragraphs: dict[str, str]) -> dict[str, str]:
    known = {title for day in days for title in day["tasks"]}
    kept = {}
    for day in days:
        text = (paragraphs.get(day["date"]) or "").strip()
        if not text or len(text) > 2000:
            continue
        foreign = [title for title in known if title not in day["tasks"] and title in text]
        if foreign:
            continue
        if day["tasks"] and not any(title in text for title in day["tasks"]) and not day["report_text"]:
            continue
        kept[day["date"]] = text
    return kept


def _ai_paragraphs(days: list[dict]) -> dict[str, str]:
    from .llm import complete_chat, chat_endpoint
    if not chat_endpoint():
        return {}
    facts = [
        {
            "date": day["date"],
            "heading": day["heading"],
            "report_text": day["report_text"],
            "tasks": day["tasks"],
        }
        for day in days
    ]
    system = (
        "تو گزارش‌نویس شاتوفلو هستی. فقط با داده‌های داده‌شده، برای هر روز یک پاراگراف فارسی مرتب بنویس. "
        "هیچ کار، نام یا نتیجه‌ای که در داده نیست اضافه نکن. عنوان وظایف را عیناً تکرار کن. "
        "اگر آن روز هم گزارش و هم وظیفه خالی است، فقط بنویس: در این روز کاری ثبت نشده است. "
        "خروجی فقط JSON با کلید days باشد. هر عضو date و paragraph دارد."
    )
    try:
        content = complete_chat(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps({"days": facts}, ensure_ascii=False)},
            ],
            json_object=True,
            timeout=45,
        )
        if not content:
            return {}
        data = json.loads(content)
        found = {}
        for item in data.get("days") or []:
            if isinstance(item, dict) and item.get("date") and item.get("paragraph"):
                found[str(item["date"])] = str(item["paragraph"]).strip()
        return _ground_paragraphs(days, found)
    except Exception:
        return {}


def _compose_text(emp: Employee, days: list[dict], paragraphs: dict[str, str], range_label: str) -> str:
    lines = [
        "گزارش هفتگی",
        emp.full_name,
        f"بازه: {range_label}",
        "",
    ]
    for day in days:
        lines.append(day["heading"])
        if day["report_text"]:
            lines.append(day["report_text"])
        else:
            lines.append(paragraphs.get(day["date"]) or _fallback_paragraph(day))
        if day["tasks"]:
            lines.append("وظایف تکمیل‌شده:")
            for index, title in enumerate(day["tasks"], 1):
                lines.append(f"{timeutil.fa_num(index)}. {title}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _compose_html(emp: Employee, days: list[dict], paragraphs: dict[str, str], range_label: str) -> str:
    sections = []
    for day in days:
        if day["report_text"]:
            body = f"<pre>{escape(day['report_text'])}</pre>"
        else:
            body = f"<p>{escape(paragraphs.get(day['date']) or _fallback_paragraph(day))}</p>"
        tasks = ""
        if day["tasks"]:
            items = "".join(f"<li>{escape(title)}</li>" for title in day["tasks"])
            tasks = f"<h3>وظایف تکمیل‌شده</h3><ol>{items}</ol>"
        sections.append(
            f"<article class=\"day\"><h2>{escape(day['heading'])}</h2>{body}{tasks}</article>"
        )
    body = "".join(sections)
    return f"""<!doctype html>
<html lang="fa" dir="rtl">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover"/>
<title>گزارش هفتگی | شاتوفلو</title>
<link rel="stylesheet" href="/fonts/vazirmatn.css"/>
<style>
  :root {{ --ink:#151C1F; --muted:#5b6b73; --teal:#32B8A6; --teal-d:#1F8F82; --bg:#F5F8F7; --card:#fff; --line:#d7e4e0; }}
  * {{ box-sizing:border-box; }}
  body {{
    margin:0; font-family:Vazirmatn, Tahoma, sans-serif; background:var(--bg); color:var(--ink); line-height:1.9;
    padding: max(16px, env(safe-area-inset-top)) max(16px, env(safe-area-inset-right)) max(24px, env(safe-area-inset-bottom)) max(16px, env(safe-area-inset-left));
  }}
  .wrap {{ max-width:720px; margin:0 auto; }}
  h1 {{ margin:0; font-size:clamp(18px, 4vw, 26px); }}
  .meta {{ color:var(--muted); font-size:13px; }}
  .day {{ background:var(--card); border:1px solid var(--line); border-radius:18px; padding:16px; margin:12px 0; }}
  h2 {{ margin:0 0 8px; font-size:clamp(15px, 3.5vw, 18px); color:var(--teal-d); }}
  h3 {{ margin:12px 0 6px; font-size:13px; color:var(--muted); }}
  pre {{ white-space:pre-wrap; word-break:break-word; background:#F8FAFC; border-radius:12px; padding:12px; margin:0; font:inherit; }}
  ol {{ margin:0; padding-inline-start:1.2rem; }}
  li {{ margin:4px 0; }}
  .btn {{ appearance:none; border:0; background:var(--teal); color:#fff; border-radius:12px; padding:12px 16px; font:inherit; font-weight:700; min-height:44px; width:100%; }}
  @media (min-width:640px) {{ .btn {{ width:auto; }} }}
  @media print {{ .no-print {{ display:none !important; }} body {{ background:#fff; padding:0; }} .day {{ break-inside:avoid; }} }}
</style>
</head>
<body>
  <div class="wrap">
    <p class="no-print"><button class="btn" onclick="window.print()">چاپ / ذخیره PDF</button></p>
    <h1>گزارش هفتگی</h1>
    <p class="meta">{escape(emp.full_name)} · {escape(range_label)}</p>
    {body}
  </div>
</body>
</html>"""


def build_my_weekly_report(db, emp: Employee) -> dict:
    if not _weekly_allowed(emp):
        _fail("Not found", 404)
    window = week_window()
    if not window:
        _fail("گزارش هفتگی فقط روز چهارشنبه، از شنبه همان هفته تا چهارشنبه، ساخته می‌شود.", 400)
    ready = wednesday_ready(db, emp)
    if not ready.get("enabled"):
        _fail("اول گزارش کارهای چهارشنبه را ثبت کنید، یا یک وظیفه را در چهارشنبه تکمیل کنید.", 400)
    days = _collect(db, emp, window)
    paragraphs = _ai_paragraphs(days)
    range_label = ready["range_label"]
    text = _compose_text(emp, days, paragraphs, range_label)
    for day in days:
        for title in day["tasks"]:
            if title not in text:
                _fail("گزارش هفتگی با کارهای ثبت‌شده هم‌خوان نیست.", 500)
        if day["report_text"] and day["report_text"] not in text:
            _fail("گزارش هفتگی با کارهای ثبت‌شده هم‌خوان نیست.", 500)
    return {
        "title": "گزارش هفتگی",
        "range_label": range_label,
        "text": text,
        "html": _compose_html(emp, days, paragraphs, range_label),
        "days": [
            {
                "heading": day["heading"],
                "paragraph": paragraphs.get(day["date"]) or _fallback_paragraph(day),
                "report_text": day["report_text"],
                "tasks": day["tasks"],
            }
            for day in days
        ],
    }
