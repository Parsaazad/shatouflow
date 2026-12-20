"""v5 voice upgrade: bug repro, 10+ people, complex phrasing, historical Jalali queries. Fixed clock 19 Mehr 1405. No OpenAI."""
from datetime import date, datetime, timedelta

import pytest

from app.models import Customer, Employee, FollowUp, Task
from app.security import hash_password
from app.services.task_batch import parse_assignments, people_index, present_tasks
from app.services.voice_commands import parse_date_range
from tests.conftest import login

TODAY = date(2026, 10, 11)
NAMES = ["پارسا یگانه", "ارشیا کریمی", "فامیا رحیمی", "نگین صادقی", "سارا احمدی", "رضا محمدی",
         "مریم نوری", "علی رضایی", "حسین مرادی", "زهرا کاظمی", "امیر حسینی", "نیلوفر جعفری"]
ROSTER = people_index([{"id": f"u{i}", "name": n} for i, n in enumerate(NAMES)])
CUSTOMERS = [{"id": "c1", "name": "دکتر معتمدی"}, {"id": "c2", "name": "دکتر احمدی"}]


def rows(text):
    return present_tasks(parse_assignments(text, ROSTER, CUSTOMERS, TODAY), ROSTER, TODAY)


def pairs(text):
    return [(r["assignee_name"], r["title"]) for r in rows(text)]


def test_reported_bug_two_people_two_titles():
    assert pairs("برای پارسا یک وظیفه تماس ایجاد کن و برای ارشیا یک وظیفه ویزیت دکتر معتمدی رو ایجاد کن") == [
        ("پارسا یگانه", "تماس"), ("ارشیا کریمی", "ویزیت دکتر معتمدی")]


def test_object_first_phrase():
    assert pairs("وظیفه ویزیت دکتر معتمدی رو برای ارشیا ایجاد کن") == [("ارشیا کریمی", "ویزیت دکتر معتمدی")]


def test_name_first_without_preposition():
    assert pairs("پارسا با دکتر معتمدی تماس بگیره و ارشیا بره ویزیت دکتر احمدی") == [
        ("پارسا یگانه", "تماس با دکتر معتمدی"), ("ارشیا کریمی", "ویزیت دکتر احمدی")]


def test_doctor_surname_is_not_a_person():
    # «دکتر احمدی» must never be read as سارا احمدی
    r = rows("برای پارسا یه وظیفه تماس با دکتر احمدی بساز")
    assert [(x["assignee_name"], x["title"], x["customer_name"]) for x in r] == [("پارسا یگانه", "تماس با دکتر احمدی", "دکتر احمدی")]


def test_mixed_dates_priorities_tell():
    r = rows("به پارسا بگو فردا با دکتر معتمدی تماس بگیره، فامیا هم گزارش فروش رو تا پنجشنبه بفرسته، نگین پیگیری پرداخت آیزر با اولویت بالا")
    assert [(x["assignee_name"], x["title"], x["due_iso"], x["priority"]) for x in r] == [
        ("پارسا یگانه", "تماس با دکتر معتمدی", "2026-10-12", "Medium"),
        ("فامیا رحیمی", "ارسال گزارش فروش", "2026-10-15", "Medium"),
        ("نگین صادقی", "پیگیری پرداخت آیزر", "", "High")]
    assert r[2]["brand_id"] == "aiser"


TEN = ("به پارسا تماس با دکتر معتمدی، به ارشیا ویزیت دکتر احمدی، به فامیا گزارش فروش، به نگین پیگیری پرداخت، "
       "به سارا آپدیت قیمت، به رضا ارسال نمونه شاتو، به مریم هماهنگی جلسه، به علی تهیه کاتالوگ، به حسین بررسی موجودی، "
       "به زهرا تماس با دکتر احمدی، به امیر پیگیری سفارش فلوتکنو و به نیلوفر آماده‌سازی ارائه")


def test_twelve_people_twelve_tasks():
    got = pairs(TEN)
    assert len(got) == 12
    assert [g[0] for g in got] == NAMES
    assert got[0][1] == "تماس با دکتر معتمدی"
    assert got[11][1] == "آماده‌سازی ارائه"
    assert all(r["status"] == "ok" for r in rows(TEN))


def test_same_task_for_each():
    got = pairs("به پارسا و ارشیا و نگین هر کدوم یه وظیفه پیگیری دکتر معتمدی بده")
    assert got == [(n, "پیگیری دکتر معتمدی") for n in ("پارسا یگانه", "ارشیا کریمی", "نگین صادقی")]


def test_group_then_individual():
    got = pairs("برای پارسا و فامیا جلسه هماهنگی تا شنبه، و برای نگین تماس با دکتر احمدی")
    assert got == [("پارسا یگانه", "جلسه هماهنگی"), ("فامیا رحیمی", "جلسه هماهنگی"), ("نگین صادقی", "تماس با دکتر احمدی")]


@pytest.mark.parametrize("text,expected", [
    ("سه هفته پیش روز سه‌شنبه چه کسانی پیگیری انجام دادن", (date(2026, 9, 22), date(2026, 9, 22))),
    ("سه هفته پیش سه شنبه", (date(2026, 9, 22), date(2026, 9, 22))),
    ("هفته پیش پنجشنبه", (date(2026, 10, 8), date(2026, 10, 8))),
    ("دو هفته پیش", (date(2026, 9, 26), date(2026, 10, 2))),
    ("هفته گذشته", (date(2026, 10, 3), date(2026, 10, 9))),
    ("سه‌شنبه گذشته", (date(2026, 10, 6), date(2026, 10, 6))),
    ("دو ماه پیش", (date(2026, 7, 23), date(2026, 8, 22))),
    ("۷ روز گذشته", (date(2026, 10, 4), date(2026, 10, 10))),
    ("دیروز", (date(2026, 10, 10), date(2026, 10, 10))),
    ("پریروز", (date(2026, 10, 9), date(2026, 10, 9))),
    ("از ۱۰ مهر تا ۱۵ مهر", (date(2026, 10, 2), date(2026, 10, 7))),
])
def test_historical_ranges(text, expected):
    assert parse_date_range(text, TODAY) == expected


def _seed_followups():
    from app.db import SessionLocal
    from app.timeutil import TEHRAN
    db = SessionLocal()
    ids = {}
    for i, name in enumerate(("پارسا یگانه", "ارشیا کریمی")):
        emp = Employee(full_name=name, email=f"v5-{i}@shatouflow.ir", password=hash_password("ShatouFlow@1405"),
                       must_change_password=False, role="user", department="Sales", is_active=True, status="active")
        db.add(emp)
        db.flush()
        ids[name] = emp.id
    doc = Customer(code="DR-M", name="دکتر معتمدی", kind="doctor", city="تهران")
    db.add(doc)
    db.flush()
    now = datetime.now(TEHRAN)
    week_start = now.date() - timedelta(days=(now.date().weekday() - 5) % 7)
    tuesday = week_start - timedelta(days=21) + timedelta(days=3)
    when = datetime.combine(tuesday, datetime.min.time()).replace(hour=11, tzinfo=TEHRAN)
    db.add(FollowUp(customer_id=doc.id, created_by_id=ids["ارشیا کریمی"], created_by_name="ارشیا کریمی", title="تماس",
                    channel="call", happened="صحبت شد", result="نمونه ارسال شود", status="done", due_at=when, created_date=when))
    db.commit()
    db.close()
    return ids


def test_who_followed_up_three_weeks_ago_tuesday(client, monkeypatch):
    from app.services import voice_commands
    monkeypatch.setattr(voice_commands, "_complete_chat", lambda messages: None)
    _seed_followups()
    login(client, "admin@shatouflow.ir")
    res = client.post("/api/functions/assistantCommand", json={"action": "plan", "text": "سه هفته پیش روز سه‌شنبه چه کسانی پیگیری انجام دادن؟"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["intent"] == "followups", body
    flat = str(body)
    assert "ارشیا کریمی" in flat and "دکتر معتمدی" in flat


def test_batch_preview_api_bug_sentence(client):
    from app.db import SessionLocal
    ids = _seed_followups()
    login(client, "admin@shatouflow.ir")
    res = client.post("/api/v1/assistant/tasks/batch/preview",
                      json={"text": "برای پارسا یک وظیفه تماس ایجاد کن و برای ارشیا یک وظیفه ویزیت دکتر معتمدی رو ایجاد کن"})
    assert res.status_code == 200, res.text
    tasks = res.json()["tasks"]
    assert [(t["assignee_id"], t["title"]) for t in tasks] == [(ids["پارسا یگانه"], "تماس"), (ids["ارشیا کریمی"], "ویزیت دکتر معتمدی")]
    db = SessionLocal()
    assert db.query(Task).count() == 0
    db.close()


@pytest.mark.parametrize("text,intent", [
    ("ارشیا هفت روز گذشته به کیا زنگ زد؟", "followups"),
    ("ارشیا سه هفته پیش سه‌شنبه با چه کسانی تماس گرفت", "followups"),
    ("پیگیری‌های ارشیا در دو هفته پیش", "followups"),
    ("پارسا دیروز چیکار کرد؟", "daily_report"),
    ("هفته پیش پنجشنبه پارسا چه کارهایی انجام داد", "daily_report"),
])
def test_history_routing(client, monkeypatch, text, intent):
    from app.services import voice_commands
    monkeypatch.setattr(voice_commands, "_complete_chat", lambda messages: None)
    _seed_followups()
    login(client, "admin@shatouflow.ir")
    body = client.post("/api/functions/assistantCommand", json={"action": "plan", "text": text}).json()
    assert body["intent"] == intent, body
    assert "پیدا نشد" not in str(body.get("response", "")), body


def test_named_person_call_history_is_only_that_person(client, monkeypatch):
    from app.services import voice_commands
    monkeypatch.setattr(voice_commands, "_complete_chat", lambda messages: None)
    _seed_followups()
    login(client, "admin@shatouflow.ir")
    body = client.post("/api/functions/assistantCommand", json={"action": "plan", "text": "ارشیا هفت روز گذشته به کیا زنگ زد؟"}).json()
    assert body["intent"] == "followups"
    card = body.get("card") or body.get("report") or {}
    assert "۱ نفر" in str(body) or "ارشیا کریمی" in str(card), body
    assert "پارسا یگانه" not in str(card), body
