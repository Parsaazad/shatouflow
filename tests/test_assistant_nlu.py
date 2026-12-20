"""Assistant v6 pipeline with a mocked model: resolution + real DB answers. No network."""
from datetime import datetime, timedelta

import pytest

from app.models import (AuditLog, Customer, DailyWorkReport, Employee, FollowUp, Order, OrderLine, Task, TimeEntry)
from app.security import hash_password
from app.services import assistant_nlu as nlu
from app.timeutil import TEHRAN
from tests.conftest import login


def I(type_, **kw):
    base = {"type": type_, "tasks": [], "people": [], "all_people": False, "department": "", "period": "",
            "customer": "", "brand": "", "status_filter": "", "reply": ""}
    base.update(kw)
    return base


def TK(names, title, due_text="", due_date="", due_time="", priority="Medium", customer="", brand="", target="people", department=""):
    return {"assignees": names, "target": target, "department": department, "title": title, "due_text": due_text,
            "due_date": due_date, "due_time": due_time, "priority": priority, "customer": customer, "brand": brand}


def _mock(monkeypatch, mapping):
    monkeypatch.setattr(nlu, "_call_model", lambda text, ctx: {"intents": mapping[text]} if text in mapping else None)


@pytest.fixture
def world(client):
    from app.db import SessionLocal
    db = SessionLocal()
    ids = {}
    for i, (name, dept) in enumerate([("پارسا یگانه", "Sales"), ("ارشیا خوبرو", "Sales"), ("فامیا دهقان نیری", "Marketing"),
                                      ("نگین اکبری", "Commerce"), ("علی رضایی", "Marketing"), ("علی کریمی", "Support")]):
        e = Employee(full_name=name, email=f"w{i}@shatouflow.ir", password=hash_password("ShatouFlow@1405"),
                     must_change_password=False, role="user", department=dept, is_active=True, status="active")
        db.add(e)
        db.flush()
        ids[name] = e.id
    dr = Customer(code="DR-M", name="دکتر معتمدی", kind="doctor", city="تهران", brands=["shatou"])
    cl = Customer(code="CL-N", name="کلینیک نور", kind="clinic", city="کرج")
    db.add_all([dr, cl])
    db.flush()
    ids["dr"], ids["cl"] = dr.id, cl.id
    now = datetime.now(TEHRAN)
    y = now - timedelta(days=1)
    for k, (cust, ch, res) in enumerate([(dr, "call", "قرار ویزیت گذاشته شد"), (cl, "visit", "کاتالوگ تحویل شد")]):
        at = (now - timedelta(days=2 + k)).replace(hour=11, minute=0)
        db.add(FollowUp(customer_id=cust.id, created_by_id=ids["پارسا یگانه"], created_by_name="پارسا یگانه", title="پیگیری",
                        channel=ch, happened="صحبت شد", result=res, status="done", due_at=at, created_date=at, completed_at=at))
    late = Task(title="ارسال پیش‌فاکتور", assigned_to_id=ids["ارشیا خوبرو"], assigned_to_name="ارشیا خوبرو", status="To Do",
                priority="High", deadline=(now - timedelta(days=3)).isoformat())
    worked = Task(title="ویزیت دکتر معتمدی", assigned_to_id=ids["ارشیا خوبرو"], assigned_to_name="ارشیا خوبرو", status="Done",
                  priority="Medium", finished_at=y.replace(hour=16).isoformat())
    db.add_all([late, worked])
    db.flush()
    db.add(TimeEntry(task_id=worked.id, employee_id=ids["ارشیا خوبرو"], kind="work", started_at=y.replace(hour=9),
                     ended_at=y.replace(hour=11, minute=30), duration_seconds=9000))
    db.add(DailyWorkReport(user_id=ids["پارسا یگانه"], user_name="پارسا یگانه", report_date=now.date().isoformat(), work_report_text="تماس‌ها"))
    for n, brand in enumerate(["aiser", "aiser", "shatou"]):
        o = Order(number=f"O-{n}", customer_id=dr.id, status="confirmed", created_date=now - timedelta(hours=n + 1))
        db.add(o)
        db.flush()
        db.add(OrderLine(order_id=o.id, title="x", brand_id=brand))
    db.commit()
    db.close()
    login(client, "admin@shatouflow.ir")
    return ids


def U(client, text, cid=""):
    res = client.post("/api/v1/assistant/understand", json={"text": text, "confirmation_id": cid})
    assert res.status_code == 200, res.text
    return res.json()


def rows(body):
    return [(r["assignee_name"] or r["spoken_name"], r["title"], r["due_iso"], r.get("due_time"), r["priority"], r["status"]) for r in body["batch"]["tasks"]]


def test_two_people_two_tasks(client, world, monkeypatch):
    t = "برای پارسا یک وظیفه تماس ایجاد کن و برای ارشیا یک وظیفه ویزیت دکتر معتمدی رو ایجاد کن"
    _mock(monkeypatch, {t: [I("create_tasks", tasks=[TK(["پارسا"], "تماس"), TK(["ارشیا"], "ویزیت دکتر معتمدی", customer="دکتر معتمدی")])]})
    got = rows(U(client, t))
    assert [(g[0], g[1]) for g in got] == [("پارسا یگانه", "تماس"), ("ارشیا خوبرو", "ویزیت دکتر معتمدی")]


def test_bare_customer_title_becomes_followup(client, world, monkeypatch):
    t = "وظیفه دکتر معتمدی رو برای ارشیا ایجاد کن"
    _mock(monkeypatch, {t: [I("create_tasks", tasks=[TK(["ارشیا"], "دکتر معتمدی", customer="دکتر معتمدی")])]})
    assert rows(U(client, t))[0][1] == "پیگیری دکتر معتمدی"


def test_verb_remnants_cleaned(client, world, monkeypatch):
    a, b = "x1", "x2"
    _mock(monkeypatch, {a: [I("create_tasks", tasks=[TK(["فامیا"], "گزارش هفتگی بنویسه")])],
                        b: [I("create_tasks", tasks=[TK(["نگین"], "پیگیری کلینیک نور رو انجام")])]})
    assert rows(U(client, a))[0][1] == "نوشتن گزارش هفتگی"
    assert rows(U(client, b))[0][1] == "پیگیری کلینیک نور"


def test_meeting_tomorrow_at_ten_for_three(client, world, monkeypatch):
    t = "به پارسا و ارشیا و فامیا هر سه تا بگو فردا ساعت ۱۰ جلسه دارن"
    _mock(monkeypatch, {t: [I("create_tasks", tasks=[TK(["پارسا", "ارشیا", "فامیا"], "جلسه ساعت ۱۰", due_text="فردا ساعت ۱۰", due_time="10:00")])]})
    got = rows(U(client, t))
    tomorrow = (datetime.now(TEHRAN).date() + timedelta(days=1)).isoformat()
    assert len(got) == 3 and all(g[1] == "جلسه ساعت ۱۰" and g[2] == tomorrow and g[3] == "10:00" for g in got)


def test_commit_uses_time(client, world, monkeypatch):
    t = "پارسا فردا ساعت ۱۰ جلسه"
    _mock(monkeypatch, {t: [I("create_tasks", tasks=[TK(["پارسا"], "جلسه ساعت ۱۰", due_text="فردا ساعت ۱۰")])]})
    body = U(client, t)
    res = client.post("/api/v1/assistant/tasks/batch/commit", json={"confirmation_id": body["batch"]["confirmation_id"], "selected": [0]})
    assert res.status_code == 200 and res.json()["results"][0]["ok"]
    from app.db import SessionLocal
    db = SessionLocal()
    task = db.query(Task).filter(Task.title == "جلسه ساعت ۱۰").one()
    assert "T10:00:00+03:30" in task.deadline
    db.close()


def test_named_title_and_urgent(client, world, monkeypatch):
    t = "یه تسک واسه نگین بزن فوری، اسمش هم بذار بررسی موجودی شاتو"
    _mock(monkeypatch, {t: [I("create_tasks", tasks=[TK(["نگین"], "بررسی موجودی شاتو", priority="Urgent", brand="shatou")])]})
    g = rows(U(client, t))[0]
    assert g[:2] == ("نگین اکبری", "بررسی موجودی شاتو") and g[4] == "Urgent"


def test_fragment_is_batch_for_named_person(client, world, monkeypatch):
    t = "پارسا. تماس. فردا."
    _mock(monkeypatch, {t: [I("create_tasks", tasks=[TK(["پارسا"], "تماس", due_text="فردا")])]})
    g = rows(U(client, t))[0]
    assert g[0] == "پارسا یگانه" and g[1] == "تماس" and g[2] == (datetime.now(TEHRAN).date() + timedelta(days=1)).isoformat()


def test_person_activity_real_data(client, world, monkeypatch):
    t = "ارشیا دیروز چیکار کرد؟"
    _mock(monkeypatch, {t: [I("person_activity", people=["ارشیا"], period="دیروز")]})
    text = U(client, t)["text"]
    assert "ارشیا خوبرو" in text and "۲ ساعت و ۳۰ دقیقه" in text and "ویزیت دکتر معتمدی" in text and "گزارش روزانه: ثبت نشده" in text


def test_calls_list_customers_with_dates(client, world, monkeypatch):
    t = "پارسا هفت روز گذشته به کیا زنگ زد؟"
    _mock(monkeypatch, {t: [I("calls_followups", people=["پارسا"], period="هفت روز گذشته")]})
    text = U(client, t)["text"]
    assert "دکتر معتمدی" in text and "کلینیک نور" in text and "قرار ویزیت" in text and "ساعت" in text


def test_overdue_team(client, world, monkeypatch):
    t = "کارای عقب افتاده تیم چیه؟"
    _mock(monkeypatch, {t: [I("overdue_tasks", all_people=True)]})
    text = U(client, t)["text"]
    assert text.strip() and "ارسال پیش‌فاکتور" in text and "ارشیا خوبرو" in text


def test_missing_reports_today(client, world, monkeypatch):
    t = "امروز کی گزارش روزانه نداده؟"
    _mock(monkeypatch, {t: [I("missing_reports", all_people=True, people=["نداده"], period="امروز")]})
    text = U(client, t)["text"]
    assert "ارشیا خوبرو" in text and "پارسا یگانه" not in text and "پیدا نشد" not in text


def test_brand_interest_preview_and_commit(client, world, monkeypatch):
    t = "دکتر معتمدی آیزر می‌خواد"
    _mock(monkeypatch, {t: [I("brand_interest", customer="دکتر معتمدی", brand="aiser")]})
    body = U(client, t)
    assert body["brand"]["customer_name"] == "دکتر معتمدی" and body["brand"]["brand_id"] == "aiser" and not body["batch"]
    from app.db import SessionLocal
    db = SessionLocal()
    assert db.get(Customer, world["dr"]).brands == ["shatou"]
    db.close()
    res = client.post("/api/v1/assistant/brand-interest/commit", json={"confirmation_id": body["brand"]["confirmation_id"], "confirm": True})
    assert res.status_code == 200
    db = SessionLocal()
    assert db.get(Customer, world["dr"]).brands == ["shatou", "aiser"]
    assert db.query(AuditLog).filter(AuditLog.action == "assistant_brand_interest").count() == 1
    db.close()


def test_brand_interest_unknown_doctor(client, world, monkeypatch):
    t = "دکتر معتمدیان آیزر می‌خواد"
    _mock(monkeypatch, {t: [I("brand_interest", customer="دکتر معتمدیان", brand="aiser")]})
    body = U(client, t)
    assert not body["brand"] and "دکتر معتمدی" in body["text"]


def test_last_contact(client, world, monkeypatch):
    t = "آخرین بار کی با دکتر معتمدی تماس گرفتیم؟"
    _mock(monkeypatch, {t: [I("last_contact", customer="دکتر معتمدی")]})
    text = U(client, t)["text"]
    assert "پارسا یگانه" in text and "تماس" in text and "قرار ویزیت" in text


def test_orders_by_brand(client, world, monkeypatch):
    t = "این ماه چند تا سفارش آیزر داشتیم؟"
    _mock(monkeypatch, {t: [I("orders_count", brand="aiser", period="این ماه")]})
    assert "۲ سفارش" in U(client, t)["text"]


def test_hours_week(client, world, monkeypatch):
    t = "ارشیا این هفته چند ساعت کار کرده؟"
    _mock(monkeypatch, {t: [I("hours_worked", people=["ارشیا"], period="هفت روز گذشته")]})
    assert "۲ ساعت و ۳۰ دقیقه" in U(client, t)["text"]


def test_department_target(client, world, monkeypatch):
    t = "به همه اعضای تیم فروش بگو گزارش‌هاشون رو تا شنبه بفرستن"
    _mock(monkeypatch, {t: [I("create_tasks", tasks=[TK([], "ارسال گزارش", due_text="تا شنبه", target="department", department="Sales")])]})
    got = rows(U(client, t))
    assert sorted(g[0] for g in got) == ["ارشیا خوبرو", "پارسا یگانه"] and all(g[1] == "ارسال گزارش" for g in got)


def test_fallback_when_model_down(client, world, monkeypatch):
    monkeypatch.setattr(nlu, "_call_model", lambda *a: (_ for _ in ()).throw(RuntimeError("down")))
    assert U(client, "به پارسا تماس بده")["kind"] == "fallback"


def test_chit_chat_and_other(client, world, monkeypatch):
    _mock(monkeypatch, {"سلام": [I("chit_chat", reply="سلام! در خدمتم.")], "قیمت دلار": [I("other", reply="این از حوزهٔ من خارج است.")]})
    assert "سلام" in U(client, "سلام")["text"]
    assert "وظیفه" in U(client, "قیمت دلار")["text"]


def test_employee_forbidden(client):
    login(client, "user@shatouflow.ir")
    assert client.post("/api/v1/assistant/understand", json={"text": "سلام"}).status_code == 403


def test_health_has_version(client):
    assert client.get("/api/health").json()["assistant_version"] == nlu.VERSION


@pytest.mark.parametrize("text,expected", [("فردا ساعت ۱۰", "10:00"), ("ساعت ۵ عصر", "17:00"), ("ساعت ده و نیم", ""), ("ساعت ۱۰ و نیم", "10:30"), ("۱۴:۳۰", "14:30"), ("ساعت ۳ بعدازظهر", "15:00"), ("فردا", "")])
def test_parse_time(text, expected):
    assert nlu.parse_time(text) == expected


def test_persian_department_values(client, world, monkeypatch):
    t = "به کل تیم بازاریابی بگو فردا جلسه دارن"
    _mock(monkeypatch, {t: [I("create_tasks", tasks=[TK([], "جلسه", due_text="فردا", target="department", department="Marketing")])]})
    from app.db import SessionLocal
    db = SessionLocal()
    e = db.query(Employee).filter(Employee.full_name == "فامیا دهقان نیری").one()
    e.department = "بازاریابی"
    db.commit()
    db.close()
    got = rows(U(client, t))
    names = {g[0] for g in got}
    assert {"علی رضایی", "فامیا دهقان نیری"} <= names and "پارسا یگانه" not in names and "علی کریمی" not in names


def test_department_without_members_says_so(client, world, monkeypatch):
    t = "به تیم طراحی بگو بنر بزنن"
    _mock(monkeypatch, {t: [I("create_tasks", tasks=[TK([], "طراحی بنر", target="department", department="Design")])]})
    body = U(client, t)
    assert body["batch"] is None and "ثبت نشده" in body["text"] and "Sales" in body["text"]


def test_surname_prefix_is_not_a_match(client, world, monkeypatch):
    from app.db import SessionLocal
    db = SessionLocal()
    db.add(Customer(code="DR-Z", name="آیرین معتمدیان", kind="doctor", city="تهران"))
    db.query(Customer).filter(Customer.code == "DR-M").one().name = "دکتر امیر صالحی"
    db.commit()
    db.close()
    t = "دکتر معتمدی آیزر می‌خواد"
    _mock(monkeypatch, {t: [I("brand_interest", customer="دکتر معتمدی", brand="aiser")]})
    body = U(client, t)
    assert not body["brand"] and "آیرین معتمدیان" in body["text"] and "دقیق پیدا نشد" in body["text"]


def _add_late(world, n):
    from app.db import SessionLocal
    db = SessionLocal()
    now = datetime.now(TEHRAN)
    for k in range(n):
        db.add(Task(title=f"کار معوق {k}", assigned_to_id=world["علی کریمی"], assigned_to_name="علی کریمی", status="To Do",
                    priority="Medium", deadline=(now - timedelta(days=2, minutes=k)).isoformat()))
    db.commit()
    db.close()


def _section(text, person):
    part = text.split(f"**{person}**", 1)[1].split("\n**", 1)[0]
    return [ln for ln in part.splitlines() if ln.startswith("- ")]


def test_overdue_lists_all_items_under_cap(client, world, monkeypatch):
    _add_late(world, 12)
    _mock(monkeypatch, {"q": [I("overdue_tasks", people=["علی کریمی"])]})
    text = U(client, "q")["text"]
    lines = _section(text, "علی کریمی")
    assert "(۱۲)" in text and len(lines) == 12 and "مورد دیگر" not in text


def test_overdue_capped_says_remaining(client, world, monkeypatch):
    _add_late(world, 60)
    _mock(monkeypatch, {"q": [I("overdue_tasks", people=["علی کریمی"])]})
    lines = _section(U(client, "q")["text"], "علی کریمی")
    assert len(lines) == 51 and lines[-1] == "- و ۱۰ مورد دیگر"


def test_calls_list_matches_total(client, world, monkeypatch):
    from app.db import SessionLocal
    db = SessionLocal()
    now = datetime.now(TEHRAN)
    for k in range(9):
        at = (now - timedelta(days=1)).replace(hour=9, minute=k)
        db.add(FollowUp(customer_id=world["cl"], created_by_id=world["پارسا یگانه"], created_by_name="پارسا یگانه", title="پیگیری",
                        channel="call", happened="x", result="", status="done", due_at=at, created_date=at, completed_at=at))
    db.commit()
    db.close()
    _mock(monkeypatch, {"q": [I("calls_followups", people=["پارسا"], period="هفت روز گذشته")]})
    text = U(client, "q")["text"]
    assert "جمع: ۱۱ مورد" in text and len(_section(text, "پارسا یگانه")) == 11


def test_join_capped_helper():
    assert nlu._join_capped(["a", "b"]) == "a، b"
    assert nlu._join_capped([str(i) for i in range(53)]).endswith("و ۳ مورد دیگر")
