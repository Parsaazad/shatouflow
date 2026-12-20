import json
from datetime import date

from app.models import DailyWorkReport, Employee, Notification, Task
from app.security import hash_password
from app.timeutil import tehran_date_offset
from tests.conftest import login


def _add_people(*names):
    from app.db import SessionLocal
    db = SessionLocal()
    ids = {}
    for idx, name in enumerate(names):
        emp = Employee(
            full_name=name,
            email=f"p{idx}@shatouflow.ir",
            password=hash_password("ShatouFlow@1405"),
            must_change_password=False,
            role="user",
            department="Sales",
            is_active=True,
            status="active",
        )
        db.add(emp)
        db.flush()
        ids[name] = emp.id
    db.commit()
    db.close()
    return ids


def _no_llm(monkeypatch):
    from app.services import voice_commands
    monkeypatch.setattr(voice_commands, "_complete_chat", lambda messages: None)


def _plan(client, text):
    res = client.post("/api/functions/assistantCommand", json={"action": "plan", "text": text})
    assert res.status_code == 200, res.text
    return res.json()


def test_two_tasks_for_one_person_without_llm(client, monkeypatch):
    _no_llm(monkeypatch)
    ids = _add_people("پارسا یگانه", "علی رضایی")
    login(client, "admin@shatouflow.ir")
    plan = _plan(client, "به پارسا یگانه تسک پیگیری دکتر رضایی و گزارش دادن به من رو ثبت کن")
    assert plan["intent"] == "create_tasks"
    rows = [(i["assigned_to_id"], i["title"]) for i in plan["items"]]
    assert rows == [
        (ids["پارسا یگانه"], "پیگیری دکتر رضایی"),
        (ids["پارسا یگانه"], "گزارش دادن به ساره شکاری"),
    ]


def test_tasks_cross_people_without_llm(client, monkeypatch):
    _no_llm(monkeypatch)
    ids = _add_people("پارسا یگانه", "مریم احمدی")
    login(client, "admin@shatouflow.ir")
    plan = _plan(client, "تسک‌های تماس با مشتری و تسک های ارسال کاتالوگ رو برای پارسا یگانه و مریم احمدی ثبت کن")
    pairs = sorted((i["assigned_to_id"], i["title"]) for i in plan["items"])
    expected = sorted(
        (ids[name], title)
        for name in ("پارسا یگانه", "مریم احمدی")
        for title in ("تماس با مشتری", "ارسال کاتالوگ")
    )
    assert pairs == expected


def test_llm_plan_all_users_and_execute_notifies(client, monkeypatch):
    ids = _add_people("پارسا یگانه", "مریم احمدی")
    from app.services import voice_commands

    def fake(messages):
        return json.dumps({
            "intent": "create_tasks",
            "groups": [{"people": [], "all_users": True, "tasks": [{"title": "ارسال گزارش هفتگی", "priority": "Urgent"}]}],
        })

    monkeypatch.setattr(voice_commands, "_complete_chat", fake)
    login(client, "admin@shatouflow.ir")
    plan = _plan(client, "برای همه کاربران تسک ارسال گزارش هفتگی رو ثبت کن")
    receivers = {i["assigned_to_id"] for i in plan["items"]}
    assert receivers == {ids["پارسا یگانه"], ids["مریم احمدی"], client.user_id}
    assert client.admin_id not in receivers
    assert all(i["priority"] == "High" for i in plan["items"])
    assert all(i["task_type"] == "Management" for i in plan["items"])

    res = client.post("/api/functions/assistantCommand", json={"action": "execute", "items": plan["items"]})
    assert res.status_code == 200, res.text
    body = res.json()
    assert len(body["created"]) == 3
    assert set(body["notified"]) == receivers

    from app.db import SessionLocal
    db = SessionLocal()
    tasks = db.query(Task).filter(Task.title == "ارسال گزارش هفتگی").all()
    assert {t.assigned_to_id for t in tasks} == receivers
    assert all(t.creator_id == client.admin_id and t.status == "To Do" for t in tasks)
    notes = db.query(Notification).filter(Notification.title == "وظیفه جدید").all()
    assert {n.user_id for n in notes} == receivers
    db.close()

    again = client.post("/api/functions/assistantCommand", json={"action": "execute", "items": plan["items"]})
    assert again.status_code == 200
    assert again.json()["created"] == []
    assert len(again.json()["skipped"]) == 3


def test_llm_wrong_id_is_overridden_by_spoken_name(client, monkeypatch):
    ids = _add_people("پارسا یگانه", "مریم احمدی")
    from app.services import voice_commands

    def fake(messages):
        return json.dumps({
            "intent": "create_tasks",
            "groups": [{"people": [{"id": ids["مریم احمدی"], "spoken": "پارسا یگانه"}], "tasks": [{"title": "تماس"}]}],
        })

    monkeypatch.setattr(voice_commands, "_complete_chat", fake)
    login(client, "admin@shatouflow.ir")
    plan = _plan(client, "برای پارسا یگانه تسک تماس رو ثبت کن")
    assert [i["assigned_to_id"] for i in plan["items"]] == [ids["پارسا یگانه"]]


def test_ambiguous_first_name_requires_choice(client, monkeypatch):
    _no_llm(monkeypatch)
    _add_people("علی رضایی", "علی کریمی")
    login(client, "admin@shatouflow.ir")
    plan = _plan(client, "به علی تسک تماس با کلینیک رو ثبت کن")
    assert plan["items"] and all(i["assigned_to_id"] == "" for i in plan["items"])
    assert plan["warnings"] and "چند نفر" in plan["warnings"][0]
    res = client.post("/api/functions/assistantCommand", json={"action": "execute", "items": plan["items"]})
    assert res.status_code == 400


def test_non_admin_cannot_use_command(client):
    login(client, "user@shatouflow.ir")
    res = client.post("/api/functions/assistantCommand", json={"action": "plan", "text": "تسک تست رو ثبت کن"})
    assert res.status_code == 403


def test_daily_report_by_name_without_llm(client, monkeypatch):
    _no_llm(monkeypatch)
    ids = _add_people("پارسا یگانه")
    from app.db import SessionLocal
    db = SessionLocal()
    db.add(DailyWorkReport(
        user_id=ids["پارسا یگانه"],
        user_name="پارسا یگانه",
        report_date=tehran_date_offset(1),
        work_report_text="تماس با سه کلینیک و ارسال پیش‌فاکتور",
    ))
    db.commit()
    db.close()
    login(client, "admin@shatouflow.ir")
    plan = _plan(client, "گزارش دیروز پارسا یگانه رو بده")
    assert plan["intent"] == "daily_report"
    assert plan.get("card") is None
    assert "پارسا یگانه" in plan["response"]
    assert "تماس با سه کلینیک و ارسال پیش‌فاکتور" in plan["response"]

    many = _plan(client, "گزارش سه روز گذشته پارسا یگانه")
    assert many.get("card") is None
    assert "تماس با سه کلینیک" in many["response"]


def test_spoken_names_return_that_persons_yesterday_text(client, monkeypatch):
    _no_llm(monkeypatch)
    ids = _add_people("پارسا یگانه", "مصطفی گنجی‌زاده", "پیمان محمدی")
    from app.db import SessionLocal
    db = SessionLocal()
    db.add(DailyWorkReport(
        user_id=ids["پارسا یگانه"],
        user_name="پارسا یگانه",
        report_date=tehran_date_offset(1),
        work_report_text="پیگیری سه کلینیک",
    ))
    db.add(DailyWorkReport(
        user_id=ids["مصطفی گنجی‌زاده"],
        user_name="مصطفی گنجی‌زاده",
        report_date=tehran_date_offset(1),
        work_report_text="هماهنگی با دکتر جهانگیرنیا",
    ))
    db.commit()
    db.close()
    login(client, "admin@shatouflow.ir")

    one = _plan(client, "پارسال دیروز چه کاری انجام داد")
    assert one["intent"] == "daily_report"
    assert one.get("card") is None
    assert "پیگیری سه کلینیک" in one["response"]
    assert "پارسا یگانه" in one["response"]

    mostafa = _plan(client, "مصطفی چه کاری انجام داد")
    assert mostafa.get("card") is None
    assert "هماهنگی با دکتر جهانگیرنیا" in mostafa["response"]
    assert "مصطفی گنجی‌زاده" in mostafa["response"]

    team = _plan(client, "دیروز تیم من چه کاری انجام داد")
    assert team["card"]["excel"] is True
    assert team["card"]["deliver"] is False
    assert team["card"]["query"]["people"]
    exported = client.post("/api/functions/assistantCommand", json={"action": "export", "query": team["card"]["query"]})
    assert exported.status_code == 200
    assert exported.json()["filename"].endswith(".xlsx")


def test_tell_me_what_they_did_is_not_a_new_task(client, monkeypatch):
    _no_llm(monkeypatch)
    ids = _add_people("پارسا یگانه")
    from app.db import SessionLocal
    from app.models import DailyWorkReport, FollowUp, Customer
    from datetime import datetime
    from app.timeutil import TEHRAN
    db = SessionLocal()
    db.add(DailyWorkReport(
        user_id=ids["پارسا یگانه"], user_name="پارسا یگانه",
        report_date=tehran_date_offset(1), work_report_text="گزارش دیروز پارسا",
    ))
    db.add(DailyWorkReport(
        user_id=ids["پارسا یگانه"], user_name="پارسا یگانه",
        report_date=tehran_date_offset(2), work_report_text="گزارش پریروز پارسا",
    ))
    clinic = Customer(code="CL-Q", name="کلینیک نور", kind="clinic")
    db.add(clinic)
    db.flush()
    moment = datetime.fromisoformat(tehran_date_offset(1) + "T12:00:00").replace(tzinfo=TEHRAN)
    db.add(FollowUp(
        customer_id=clinic.id, created_by_id=ids["پارسا یگانه"], created_by_name="پارسا یگانه",
        title="تماس", result="ارسال کاتالوگ", status="done", due_at=moment, created_date=moment,
    ))
    db.commit()
    db.close()
    login(client, "admin@shatouflow.ir")
    plan = _plan(client, "به من بگو که پارسایگانه دیروز و پریروز چه کارهایی انجام داد و آیا پیگیری‌هایی داشت؟")
    assert plan["intent"] == "daily_report"
    assert plan.get("card") is None
    assert "گزارش دیروز پارسا" in plan["response"]
    assert "گزارش پریروز پارسا" in plan["response"]
    assert "ارسال کاتالوگ" in plan["response"]
    assert "ساره شکاری" not in plan["response"]


def test_call_order_is_rewritten_as_task_title(client, monkeypatch):
    _no_llm(monkeypatch)
    _add_people("سارا احمدی")
    login(client, "admin@shatouflow.ir")
    plan = _plan(client, "به سارا بگو زنگ بزنه")
    assert plan["intent"] == "create_tasks"
    assert plan["items"][0]["title"] == "تماس بگیرد"
    assert plan["items"][0]["assigned_to_name"] == "سارا احمدی"


def test_read_questions_skip_planner(client, monkeypatch):
    from app.services import voice_commands

    def boom(messages):
        raise AssertionError("planner should not call the model")

    monkeypatch.setattr(voice_commands, "_complete_chat", boom)
    login(client, "admin@shatouflow.ir")
    assert _plan(client, "خلاصه وضعیت تیم و کارهای باز امروز را بده")["intent"] == "other"


def test_followups_by_person_are_short_and_export_excel(client, monkeypatch):
    import base64
    from datetime import datetime
    from io import BytesIO

    from openpyxl import load_workbook

    from app.models import Customer, FollowUp
    from app.timeutil import TEHRAN

    _no_llm(monkeypatch)
    ids = _add_people("پارسا یگانه", "مریم احمدی")
    day = datetime.fromisoformat(tehran_date_offset(1) + "T11:30:00").replace(tzinfo=TEHRAN)
    from app.db import SessionLocal
    db = SessionLocal()
    clinic = Customer(code="CL-1", name="کلینیک نور", kind="clinic", city="تهران")
    doctor = Customer(code="DR-1", name="دکتر رضایی", kind="doctor", city="اصفهان")
    db.add_all([clinic, doctor])
    db.flush()
    db.add_all([
        FollowUp(
            customer_id=clinic.id, created_by_id=ids["پارسا یگانه"], created_by_name="پارسا یگانه",
            title="تماس", channel="call", happened="با مسئول خرید صحبت شد", result="ارسال کاتالوگ",
            status="done", due_at=day, created_date=day,
        ),
        FollowUp(
            customer_id=doctor.id, created_by_id=ids["مریم احمدی"], created_by_name="مریم احمدی",
            title="پیگیری", channel="whatsapp", happened="پیام داده شد", result="قرار جلسه گذاشته شد",
            status="done", due_at=day, created_date=day,
        ),
    ])
    db.commit()
    db.close()
    login(client, "admin@shatouflow.ir")

    one = _plan(client, "پیگیری‌های دیروز پارسا یگانه رو نشون بده")
    assert one["intent"] == "followups"
    assert len(one["response"]) < 180
    assert one["card"]["lines"][0]["name"] == "پارسا یگانه"
    assert one["card"]["lines"][0]["count"] == 1
    assert "ارسال کاتالوگ" in one["card"]["preview"][0]["result"]
    assert "قرار جلسه" not in one["response"]

    each = _plan(client, "پیگیری‌های انجام‌شده دیروز توسط هر نفر")
    names = {line["name"] for line in each["card"]["lines"]}
    assert names == {"پارسا یگانه", "مریم احمدی"}
    assert "کلینیک نور" not in each["response"]

    exported = client.post("/api/functions/assistantCommand", json={"action": "export", "query": each["card"]["query"]})
    assert exported.status_code == 200, exported.text
    book = load_workbook(BytesIO(base64.b64decode(exported.json()["content_base64"])))
    assert book.sheetnames == ["به تفکیک نفر", "جزئیات"]
    assert book["جزئیات"].sheet_view.rightToLeft is True
    detail = [cell.value for row in book["جزئیات"].iter_rows(min_row=4, max_col=4, values_only=False) for cell in row]
    assert "کلینیک نور" in detail and "دکتر رضایی" in detail
    assert book["جزئیات"]["A3"].font.name == "Vazirmatn"


def test_yesterday_work_shows_report_and_done_tasks_as_excel_not_html(client, monkeypatch):
    import base64
    from datetime import datetime
    from io import BytesIO

    from openpyxl import load_workbook

    from app.models import DailyWorkReport, Task
    from app.timeutil import TEHRAN

    _no_llm(monkeypatch)
    ids = _add_people("پارسا یگانه")
    day = datetime.fromisoformat(tehran_date_offset(1) + "T15:00:00").replace(tzinfo=TEHRAN)
    from app.db import SessionLocal
    db = SessionLocal()
    db.add(DailyWorkReport(
        user_id=ids["پارسا یگانه"],
        user_name="پارسا یگانه",
        report_date=tehran_date_offset(1),
        work_report_text="تماس با سه کلینیک و ارسال پیش‌فاکتور",
    ))
    db.add(Task(
        title="تماس با کلینیک نور",
        status="Done",
        priority="Medium",
        assigned_to_id=ids["پارسا یگانه"],
        assigned_to_name="پارسا یگانه",
        finished_at=day.isoformat(),
    ))
    db.commit()
    db.close()
    login(client, "admin@shatouflow.ir")
    plan = _plan(client, "دیروز پارسا یگانه چه کاری انجام داد")
    assert plan["intent"] == "daily_report"
    assert plan.get("card") is None
    assert "تماس با سه کلینیک و ارسال پیش‌فاکتور" in plan["response"]
    assert "ساره شکاری" not in plan["response"]


def test_tell_people_creates_one_task_each(client, monkeypatch):
    _no_llm(monkeypatch)
    ids = _add_people("پارسا یگانه", "مریم احمدی", "سارا محمدی", "مصطفی گنجی‌زاده", "پیمان محمدی")
    login(client, "admin@shatouflow.ir")
    plan = _plan(client, "برو به پارسا یگانه و مریم احمدی بگو پیگیری دکتر رضایی را انجام بدهند")
    assert plan["intent"] == "create_tasks"
    pairs = sorted((item["assigned_to_id"], item["title"]) for item in plan["items"])
    assert pairs == sorted((ids[name], "پیگیری دکتر رضایی") for name in ("پارسا یگانه", "مریم احمدی"))

    split = _plan(client, "به پارسا یگانه بگو با دکتر تماس بگیرد و به مریم احمدی بگو کاتالوگ را بفرستد")
    got = {item["assigned_to_name"]: item["title"] for item in split["items"]}
    assert got == {"پارسا یگانه": "با دکتر تماس بگیرد", "مریم احمدی": "کاتالوگ را بفرستد"}

    three = _plan(client, "به پارسا یگانه بگو پیگیری دکتر رو انجام بده و به مریم احمدی بگو کاتالوگ را بفرست و به سارا محمدی بگو فاکتور مهر رو بررسی کن")
    three_got = {item["assigned_to_name"]: item["title"] for item in three["items"]}
    assert three_got == {
        "پارسا یگانه": "پیگیری دکتر",
        "مریم احمدی": "کاتالوگ را بفرست",
        "سارا محمدی": "فاکتور مهر را بررسی کن",
    }
    assert len(three["items"]) == 3

    spoken = _plan(
        client,
        "به مصطفی گنجی بگو که دکتر جهانگیر نیا چی شد و به پیمان بگو که بکاند توی چه مرحله‌ای هست؟ "
        "آیا تا سه ماه دیگه می‌رسه؟ و به پارساب بگو که استوری‌ها رو امروز حتماً بساز.",
    )
    by_name = {item["assigned_to_name"]: item["title"] for item in spoken["items"]}
    assert "ساره شکاری" not in by_name
    assert by_name["مصطفی گنجی‌زاده"] == "دکتر جهانگیر نیا چی شد"
    assert "بکاند" in by_name["پیمان محمدی"]
    assert by_name["پارسا یگانه"].startswith("استوری")
    assert len(spoken["items"]) == 3

    sent = client.post("/api/functions/assistantCommand", json={"action": "execute", "items": plan["items"]})
    assert sent.status_code == 200, sent.text
    assert set(sent.json()["notified"]) == {ids["پارسا یگانه"], ids["مریم احمدی"]}


def test_manager_phrases_assign_without_llm(client, monkeypatch):
    _no_llm(monkeypatch)
    ids = _add_people("پارسا یگانه", "مریم احمدی")
    login(client, "admin@shatouflow.ir")
    phrases = [
        "پارسا یگانه و مریم احمدی باید پیگیری دکتر رضایی را انجام بدهند",
        "از پارسا یگانه و مریم احمدی بخواه کاتالوگ را بفرستند",
        "پیگیری پرداخت را به پارسا یگانه و مریم احمدی بسپار",
        "تسک تماس با کلینیک را برای پارسا یگانه و مریم احمدی ثبت کن",
    ]
    expected_titles = [
        "پیگیری دکتر رضایی",
        "کاتالوگ را بفرستند",
        "پیگیری پرداخت",
        "تماس با کلینیک",
    ]
    for text, title in zip(phrases, expected_titles):
        plan = _plan(client, text)
        assert plan["intent"] == "create_tasks", text
        got = {item["assigned_to_id"]: item for item in plan["items"]}
        assert set(got) == {ids["پارسا یگانه"], ids["مریم احمدی"]}, text
        assert {item["title"] for item in plan["items"]} == {title}, text
        assert {item["priority"] for item in plan["items"]} == {"High"}
        assert {item["task_type"] for item in plan["items"]} == {"Management"}


def test_department_task_without_llm(client, monkeypatch):
    _no_llm(monkeypatch)
    _add_people("پارسا یگانه")
    login(client, "admin@shatouflow.ir")
    plan = _plan(client, "برای واحد فروش تسک تماس با کلینیک نور رو ثبت کن")
    names = {item["assigned_to_name"] for item in plan["items"]}
    assert names == {"پارسا یگانه"}
    assert plan["items"][0]["title"] == "تماس با کلینیک نور"


def test_parse_date_range_phrases():
    from app.services.voice_commands import parse_date_range

    today = date(2026, 10, 13)
    assert parse_date_range("گزارش سه روز گذشته", today) == (date(2026, 10, 10), date(2026, 10, 12))
    assert parse_date_range("گزارش ۲ روز قبل", today) == (date(2026, 10, 11), date(2026, 10, 11))
    assert parse_date_range("گزارش پریروز", today) == (date(2026, 10, 11), date(2026, 10, 11))
    assert parse_date_range("گزارش ثبت شده روز قبل", today) == (date(2026, 10, 12), date(2026, 10, 12))
    assert parse_date_range("گزارش ۱۹ مهر", today) == (date(2026, 10, 11), date(2026, 10, 11))
    assert parse_date_range("گزارش شنبه", today) == (date(2026, 10, 10), date(2026, 10, 10))
    assert parse_date_range("گزارش سه‌شنبه", today) == (today, today)
