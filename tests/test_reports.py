from app.config import settings
from app.models import Employee
from app.security import hash_password
from tests.conftest import login


def _full_admin(client):
    from app.db import SessionLocal
    db = SessionLocal()
    db.add(Employee(
        full_name="مدیر کامل",
        email="fulladmin@shatouflow.ir",
        password=hash_password("ShatouFlow@1405"),
        must_change_password=False,
        role="admin",
        department="Management",
        is_active=True,
        status="active",
    ))
    db.commit()
    db.close()
    return login(client, "fulladmin@shatouflow.ir")


def test_full_admin_html_and_excel_keep_session(client):
    admin = _full_admin(client)
    assert admin["role"] == "admin"
    (settings.reports_dir / "task-report.html").write_text(
        "<!doctype html><html><body>گزارش وظایف</body></html>",
        encoding="utf-8",
    )

    html_res = client.get("/api/v1/reports/download/task-report.html")
    assert html_res.status_code == 200, html_res.text
    assert "attachment" in html_res.headers.get("content-disposition", "").lower()
    assert "no-store" in html_res.headers.get("cache-control", "").lower()
    assert html_res.headers.get("set-cookie") is None
    assert "گزارش وظایف" in html_res.text

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["employee"]["email"] == "fulladmin@shatouflow.ir"
    assert me.json()["employee"]["role"] == "admin"

    excel = client.get("/api/v1/reports/excel")
    assert excel.status_code == 200
    assert "attachment" in excel.headers.get("content-disposition", "").lower()
    assert "no-store" in excel.headers.get("cache-control", "").lower()
    assert excel.headers.get("set-cookie") is None
    assert excel.content[:2] == b"PK"

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["employee"]["id"] == admin["id"]


def test_user_can_generate_own_range_report_not_others(client):
    from datetime import datetime, timedelta, timezone

    login(client, "user@shatouflow.ir")
    end = datetime.now(timezone.utc)
    start = end - timedelta(days=7)
    payload = {
        "subject_id": client.user_id,
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
        "range_label": "بازه دلخواه",
        "kind": "provider",
    }
    own = client.post("/api/functions/generateHtmlReport", json=payload)
    assert own.status_code == 200, own.text
    body = own.json()
    assert body.get("html")
    assert body.get("report")
    assert "۱۴۰" in body["html"]
    assert "2026-" not in body["html"]
    assert "2025-" not in body["html"]

    other = client.post("/api/functions/generateHtmlReport", json={**payload, "subject_id": client.admin_id})
    assert other.status_code == 403


def test_pending_user_is_excluded_from_admin_reports(client):
    from datetime import datetime, timezone

    from app.db import SessionLocal
    from app.models import DailyWorkReport
    from app.timeutil import tehran_today

    db = SessionLocal()
    pending = Employee(
        full_name="تست تست",
        email="pending@shatouflow.ir",
        password=hash_password("ShatouFlow@1405"),
        must_change_password=False,
        role="user",
        department="سایر",
        is_active=False,
        status="pending_approval",
    )
    db.add(pending)
    db.flush()
    today = tehran_today()
    db.add(DailyWorkReport(
        user_id=pending.id,
        user_name="تست تست",
        department="سایر",
        report_date=today,
        work_report_text="گزارش کاربر تاییدنشده",
        status="active",
    ))
    pending_id = pending.id
    db.commit()
    db.close()

    start = datetime.fromisoformat(f"{today}T00:00:00+03:30").astimezone(timezone.utc)
    end = datetime.now(timezone.utc)
    login(client, "admin@shatouflow.ir")
    team = client.post("/api/functions/generateHtmlReport", json={
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
        "kind": "provider",
    })
    assert team.status_code == 200, team.text
    html = team.json().get("html") or ""
    assert "تست تست" not in html
    assert "گزارش کاربر تاییدنشده" not in html

    activity = client.post("/api/functions/getTeamActivityReport", json={
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
    })
    assert activity.status_code == 200, activity.text
    names = [m.get("full_name") or m.get("user_name") or "" for m in (activity.json().get("members") or [])]
    assert "تست تست" not in names

    banned = client.post("/api/functions/generateHtmlReport", json={
        "subject_id": pending_id,
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
        "kind": "provider",
    })
    assert banned.status_code == 404


def test_user_html_report_shows_only_own_work(client):
    from datetime import datetime, timedelta, timezone

    from app.db import SessionLocal
    from app.models import Customer, FollowUp

    now = datetime.now(timezone.utc)
    db = SessionLocal()
    mine = Customer(
        code="U-OWN-1",
        name="کلینیک خودم",
        kind="clinic",
        city="تهران",
        phone="02111111111",
        owner_employee_id=client.user_id,
        created_by_id=client.user_id,
    )
    others = Customer(
        code="A-OTH-1",
        name="کلینیک دیگران",
        kind="clinic",
        city="اصفهان",
        phone="03111111111",
        owner_employee_id=client.admin_id,
        created_by_id=client.admin_id,
    )
    db.add_all([mine, others])
    db.flush()
    db.add(FollowUp(
        customer_id=mine.id,
        assigned_to_id=client.user_id,
        created_by_id=client.user_id,
        title="پیگیری خودم",
        happened="ویزیت خودم",
        due_at=now,
        completed_at=now,
        status="done",
    ))
    db.add(FollowUp(
        customer_id=others.id,
        assigned_to_id=client.admin_id,
        created_by_id=client.admin_id,
        title="پیگیری فرد دیگر",
        happened="ویزیت دیگران",
        due_at=now,
        completed_at=now,
        status="done",
    ))
    db.commit()
    db.close()

    login(client, "user@shatouflow.ir")
    end = now + timedelta(hours=1)
    start = now - timedelta(days=1)
    res = client.post("/api/functions/generateHtmlReport", json={
        "subject_id": client.user_id,
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
        "range_label": "بازه دلخواه",
        "kind": "provider",
    })
    assert res.status_code == 200, res.text
    html = res.json().get("html") or ""
    assert "پیگیری خودم" in html
    assert "کلینیک خودم" in html
    assert "پیگیری فرد دیگر" not in html
    assert "کلینیک دیگران" not in html
    assert "گزارش کار" in html


def test_user_and_manager_report_include_referred_tasks_and_all_daily_work(client):
    from datetime import timedelta

    from app.db import SessionLocal
    from app.models import DailyWorkReport, Task
    from app.timeutil import fa_jalali_date, tehran_now, tehran_today

    today = tehran_today()
    yesterday = (tehran_now().date() - timedelta(days=1)).isoformat()
    db = SessionLocal()
    db.add(Task(
        title="ارجاع کاربر به مدیر",
        creator_id=client.user_id,
        creator_name="محدثه مرادی",
        assigned_to_id=client.admin_id,
        assigned_to_name="ساره شکاری",
        status="To Do",
        priority="Medium",
    ))
    db.add(Task(
        title="ارجاع مدیر به کاربر",
        creator_id=client.admin_id,
        creator_name="ساره شکاری",
        assigned_to_id=client.user_id,
        assigned_to_name="محدثه مرادی",
        status="To Do",
        priority="Medium",
    ))
    db.add(DailyWorkReport(
        user_id=client.user_id,
        user_name="محدثه مرادی",
        department="Marketing",
        report_date=today,
        work_report_text="کار روزانه امروز کاربر",
        status="active",
    ))
    db.add(DailyWorkReport(
        user_id=client.user_id,
        user_name="محدثه مرادی",
        department="Marketing",
        report_date=yesterday,
        work_report_text="کار روزانه دیروز کاربر",
        status="active",
    ))
    db.add(DailyWorkReport(
        user_id=client.admin_id,
        user_name="ساره شکاری",
        department="Management",
        report_date=today,
        work_report_text="کار روزانه امروز مدیر",
        status="active",
    ))
    db.commit()
    db.close()

    start = f"{yesterday}T00:00:00+03:30"
    end = f"{today}T23:59:59+03:30"
    payload = {
        "range_start": start,
        "range_end": end,
        "range_label": "بازه دلخواه",
        "kind": "provider",
    }

    login(client, "user@shatouflow.ir")
    user_res = client.post("/api/functions/generateHtmlReport", json={**payload, "subject_id": client.user_id})
    assert user_res.status_code == 200, user_res.text
    user_html = user_res.json().get("html") or ""
    assert "ارجاع کاربر به مدیر" in user_html
    assert "ارجاع به ساره شکاری" in user_html
    assert "ارجاع مدیر به کاربر" in user_html
    assert "کار روزانه امروز کاربر" in user_html
    assert "کار روزانه دیروز کاربر" in user_html
    assert fa_jalali_date(today) in user_html
    assert fa_jalali_date(yesterday) in user_html
    assert "کار روزانه امروز مدیر" not in user_html

    login(client, "admin@shatouflow.ir")
    mgr_res = client.post("/api/functions/generateHtmlReport", json={**payload, "subject_id": client.admin_id})
    assert mgr_res.status_code == 200, mgr_res.text
    mgr_html = mgr_res.json().get("html") or ""
    assert "ارجاع مدیر به کاربر" in mgr_html
    assert "ارجاع به محدثه مرادی" in mgr_html
    assert "کار روزانه امروز مدیر" in mgr_html
    assert fa_jalali_date(today) in mgr_html

    as_user = client.post("/api/functions/generateHtmlReport", json={**payload, "subject_id": client.user_id})
    assert as_user.status_code == 200, as_user.text
    as_user_html = as_user.json().get("html") or ""
    assert "ارجاع کاربر به مدیر" in as_user_html
    assert "کار روزانه امروز کاربر" in as_user_html
    assert "کار روزانه دیروز کاربر" in as_user_html


def test_daily_work_report_dates_follow_tehran_calendar(client):
    from datetime import datetime, timezone

    from app.db import SessionLocal
    from app.models import DailyWorkReport
    from app.timeutil import fa_jalali_date, tehran_today

    today = tehran_today()
    db = SessionLocal()
    db.add(DailyWorkReport(
        user_id=client.user_id,
        user_name="محدثه مرادی",
        department="Marketing",
        report_date=today,
        work_report_text="ثبت با تاریخ تهران",
        status="active",
    ))
    db.commit()
    db.close()

    start = datetime.fromisoformat(f"{today}T00:00:00+03:30").astimezone(timezone.utc)
    end = datetime.now(timezone.utc)
    login(client, "user@shatouflow.ir")
    res = client.post("/api/functions/getTeamActivityReport", json={
        "subject_id": client.user_id,
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
    })
    assert res.status_code == 200, res.text
    members = res.json().get("members") or []
    assert members
    dailies = members[0].get("daily_reports") or []
    assert any(row.get("work_report_text") == "ثبت با تاریخ تهران" for row in dailies)
    match = next(row for row in dailies if row.get("work_report_text") == "ثبت با تاریخ تهران")
    assert match.get("report_date") == today
    assert match.get("report_date_fa") == fa_jalali_date(today)
    assert match.get("created_at")
    assert match.get("created_at_fa") and match.get("created_at_fa") != "—"
    assert "ثبت با تاریخ تهران" in (client.post("/api/functions/generateHtmlReport", json={
        "subject_id": client.user_id,
        "range_start": start.isoformat(),
        "range_end": end.isoformat(),
        "kind": "provider",
    }).json().get("html") or "")


def test_html_report_shows_all_daily_work_in_selected_range_as_html(client):
    from datetime import timedelta

    from app.db import SessionLocal
    from app.models import DailyWorkReport
    from app.timeutil import fa_jalali_date, tehran_now, tehran_today

    today = tehran_today()
    now = tehran_now()
    three_days = (now.date() - timedelta(days=3)).isoformat()
    old = (now.date() - timedelta(days=40)).isoformat()
    week_start = (now.date() - timedelta(days=6)).isoformat()
    db = SessionLocal()
    db.add(DailyWorkReport(
        user_id=client.admin_id,
        user_name="ساره شکاری",
        department="Management",
        report_date=old,
        work_report_text="کار چهل روز پیش",
        status="historical_locked",
        created_date=now - timedelta(days=40),
        updated_date=now - timedelta(days=40),
    ))
    db.add(DailyWorkReport(
        user_id=client.admin_id,
        user_name="ساره شکاری",
        department="Management",
        report_date=three_days,
        work_report_text="&lt;p&gt;باگ‌های فرانت اند شاتوفلو برطرف شد&lt;/p&gt;&lt;p&gt;قابلیت html ادیتور اضافه شد به&amp;nbsp;&lt;/p&gt;",
        status="historical_locked",
    ))
    db.add(DailyWorkReport(
        user_id=client.admin_id,
        user_name="ساره شکاری",
        department="Management",
        report_date=today,
        work_report_text="<ul><li>درآوردن چارت CRM</li><li>شرح توسعه شاتو بیزنس</li></ul>",
        status="active",
    ))
    db.commit()
    db.close()

    login(client, "admin@shatouflow.ir")
    res = client.post("/api/functions/generateHtmlReport", json={
        "subject_id": client.admin_id,
        "range_start": f"{week_start}T00:00:00+03:30",
        "range_end": f"{today}T23:59:59+03:30",
        "range_label": "۷ روز اخیر",
        "kind": "provider",
    })
    assert res.status_code == 200, res.text
    html = res.json().get("html") or ""
    assert "باگ‌های فرانت اند شاتوفلو برطرف شد" in html
    assert "قابلیت html ادیتور اضافه شد" in html
    assert "درآوردن چارت CRM" in html
    assert "شرح توسعه شاتو بیزنس" in html
    assert fa_jalali_date(three_days) in html
    assert fa_jalali_date(today) in html
    assert "کار چهل روز پیش" not in html
    assert "&lt;p&gt;" not in html
    assert "&lt;ul&gt;" not in html
    assert "&amp;nbsp;" not in html and "&nbsp;" not in html
    assert "<li>" not in html.split("گزارش کار روزانه", 1)[1].split("وظایف این فرد", 1)[0]
    assert "• درآوردن چارت CRM\n• شرح توسعه شاتو بیزنس" in html
    assert "باگ‌های فرانت اند شاتوفلو برطرف شد\nقابلیت html ادیتور اضافه شد به" in html
    assert html.count('<details class="day">') == 2
    assert "مشاهده کامل" in html


def test_every_day_in_range_is_listed_for_user_and_manager(client):
    from datetime import timedelta

    from app.db import SessionLocal
    from app.models import DailyWorkReport
    from app.timeutil import fa_jalali_date, tehran_now, tehran_today

    now = tehran_now()
    today = tehran_today()
    days = [(now.date() - timedelta(days=n)).isoformat() for n in range(7)]
    db = SessionLocal()
    for n, day in enumerate(days):
        db.add(DailyWorkReport(
            user_id=client.user_id,
            user_name="محدثه مرادی",
            department="Marketing",
            report_date=day,
            work_report_text=f"<p>کار روز شماره {n}</p><script>alert(1)</script><p onclick=\"x()\">ادامه {n}</p>",
            status="active" if n == 0 else "historical_locked",
        ))
    db.add(DailyWorkReport(
        user_id=client.user_id,
        user_name="محدثه مرادی",
        department="Marketing",
        report_date=(now.date() - timedelta(days=9)).isoformat(),
        work_report_text="خارج از بازه",
        status="historical_locked",
        created_date=now - timedelta(days=9),
        updated_date=now - timedelta(days=9),
    ))
    db.commit()
    db.close()

    payload = {
        "subject_id": client.user_id,
        "range_start": f"{days[-1]}T00:00:00+03:30",
        "range_end": f"{today}T23:59:59+03:30",
        "range_label": "۷ روز اخیر",
        "kind": "provider",
    }
    for email in ("user@shatouflow.ir", "admin@shatouflow.ir"):
        login(client, email)
        res = client.post("/api/functions/generateHtmlReport", json=payload)
        assert res.status_code == 200, res.text
        html = res.json().get("html") or ""
        assert html.count('<details class="day">') == 7
        for n, day in enumerate(days):
            assert f"کار روز شماره {n}" in html
            assert f"ادامه {n}" in html
            assert fa_jalali_date(day) in html
        assert "خارج از بازه" not in html
        assert "alert(1)" not in html
        assert "onclick=\"x()\"" not in html

        activity = client.post("/api/functions/getTeamActivityReport", json=payload)
        assert activity.status_code == 200, activity.text
        member = activity.json()["members"][0]
        assert [r["report_date"] for r in member["daily_reports"]] == days
        assert all(r["summary"] for r in member["daily_reports"])
        assert all("<" not in r["work_report_text"] for r in member["daily_reports"])

    from datetime import datetime, timezone

    utc_start = datetime.fromisoformat(f"{days[-1]}T00:00:00+03:30").astimezone(timezone.utc)
    utc_payload = {
        **payload,
        "range_start": utc_start.isoformat().replace("+00:00", "Z"),
        "range_end": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    res = client.post("/api/functions/generateHtmlReport", json=utc_payload)
    assert res.status_code == 200, res.text
    assert res.json()["html"].count('<details class="day">') == 7


SCREENSHOT_TEXT = (
    "<p>استوری‌های پیج روژآوا جنریت شد <br>استند برای شاتو به صورت کامل ساخته شد "
    "<br>متن دعوتنامه و دعوتنامه در چند طرح مختلف به صورت کامل ساخته شد<br>برای خانم "
    "صادقی و خانم موسوی حساب شاتوفلو ساخته شد<br></p><p><br></p>"
)
SCREENSHOT_PLAIN = (
    "استوری‌های پیج روژآوا جنریت شد\n"
    "استند برای شاتو به صورت کامل ساخته شد\n"
    "متن دعوتنامه و دعوتنامه در چند طرح مختلف به صورت کامل ساخته شد\n"
    "برای خانم صادقی و خانم موسوی حساب شاتوفلو ساخته شد"
)


def test_plain_report_text_conversion():
    from html import escape

    from app.services.report_text import to_plain_report

    assert to_plain_report(SCREENSHOT_TEXT) == SCREENSHOT_PLAIN
    assert to_plain_report(escape(SCREENSHOT_TEXT)) == SCREENSHOT_PLAIN
    assert to_plain_report(escape(escape(SCREENSHOT_TEXT))) == SCREENSHOT_PLAIN
    assert to_plain_report("<ol><li>اول</li><li>دوم</li></ol>") == "۱. اول\n۲. دوم"
    assert to_plain_report("<p>الف&nbsp;ب</p><script>alert(1)</script>") == "الف ب"
    assert to_plain_report("خط اول\n\n\n\nخط دوم  ") == "خط اول\n\nخط دوم"
    assert to_plain_report("ساده بدون تگ") == "ساده بدون تگ"


def test_saving_daily_report_stores_plain_text(client):
    login(client, "user@shatouflow.ir")
    created = client.post("/api/functions/employeeAuth", json={
        "action": "createDailyWorkReport",
        "work_report_text": SCREENSHOT_TEXT,
        "client_request_id": "plain-1",
    })
    assert created.status_code == 200, created.text
    report = created.json()["report"]
    assert report["work_report_text"] == SCREENSHOT_PLAIN

    updated = client.post("/api/functions/employeeAuth", json={
        "action": "updateDailyWorkReport",
        "report_id": report["id"],
        "work_report_text": "<ul><li>کار یک</li><li>کار دو</li></ul>",
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["report"]["work_report_text"] == "• کار یک\n• کار دو"


def test_calendar_can_save_past_day_work_report(client):
    from datetime import date, timedelta

    from app.timeutil import tehran_today

    login(client, "user@shatouflow.ir")
    past = (date.fromisoformat(tehran_today()) - timedelta(days=2)).isoformat()
    created = client.post("/api/functions/employeeAuth", json={
        "action": "createDailyWorkReport",
        "work_report_text": "کار ثبت‌شده از تقویم برای روز گذشته",
        "report_date": past,
        "client_request_id": "calendar-past-1",
    })
    assert created.status_code == 200, created.text
    report = created.json()["report"]
    assert report["report_date"] == past
    assert "کار ثبت‌شده از تقویم" in report["work_report_text"]

    blocked = client.post("/api/functions/employeeAuth", json={
        "action": "updateDailyWorkReport",
        "report_id": report["id"],
        "work_report_text": "نباید از خانه ویرایش شود",
    })
    assert blocked.status_code == 403

    updated = client.post("/api/functions/employeeAuth", json={
        "action": "updateDailyWorkReport",
        "report_id": report["id"],
        "work_report_text": "ویرایش از تقویم",
        "allow_past": True,
    })
    assert updated.status_code == 200, updated.text
    assert updated.json()["report"]["work_report_text"] == "ویرایش از تقویم"

    future = (date.fromisoformat(tehran_today()) + timedelta(days=1)).isoformat()
    denied = client.post("/api/functions/employeeAuth", json={
        "action": "createDailyWorkReport",
        "work_report_text": "آینده",
        "report_date": future,
        "client_request_id": "calendar-future-1",
    })
    assert denied.status_code == 400


def test_existing_html_reports_are_converted_once_and_keep_dates(client):
    from datetime import timedelta

    from app.db import SessionLocal
    from app.models import DailyWorkReport
    from app.services.report_text import normalize_daily_report_texts
    from app.timeutil import tehran_now

    old = tehran_now() - timedelta(days=2)
    db = SessionLocal()
    db.add(DailyWorkReport(
        user_id=client.user_id, user_name="محدثه مرادی", department="Marketing",
        report_date=old.date().isoformat(), work_report_text=SCREENSHOT_TEXT,
        status="historical_locked", created_date=old, updated_date=old,
    ))
    db.add(DailyWorkReport(
        user_id=client.admin_id, user_name="ساره شکاری", department="Management",
        report_date=old.date().isoformat(), work_report_text="متن ساده",
        status="historical_locked", created_date=old, updated_date=old,
    ))
    db.commit()
    assert normalize_daily_report_texts(db) == 1
    db.commit()
    assert normalize_daily_report_texts(db) == 0
    db.close()

    db = SessionLocal()
    rows = {r.user_id: r for r in db.query(DailyWorkReport).all()}
    assert rows[client.user_id].work_report_text == SCREENSHOT_PLAIN
    assert rows[client.admin_id].work_report_text == "متن ساده"
    assert abs((rows[client.user_id].updated_date.replace(tzinfo=None) - old.replace(tzinfo=None)).total_seconds()) < 1
    db.close()


def test_same_day_daily_work_appears_once_for_user_and_manager(client):
    from datetime import timedelta

    from app.db import SessionLocal
    from app.models import DailyWorkReport
    from app.timeutil import tehran_now, tehran_today

    today = tehran_today()
    yesterday = (tehran_now().date() - timedelta(days=1)).isoformat()
    now = tehran_now()
    db = SessionLocal()
    db.add(DailyWorkReport(
        user_id=client.user_id,
        user_name="محدثه مرادی",
        department="Marketing",
        report_date=today,
        work_report_text="متن گزارش امروز",
        status="active",
        created_date=now,
        updated_date=now,
    ))
    db.add(DailyWorkReport(
        user_id=client.user_id,
        user_name="محدثه مرادی",
        department="Marketing",
        report_date=yesterday,
        work_report_text="متن گزارش امروز",
        status="historical_locked",
        created_date=now,
        updated_date=now,
    ))
    db.commit()
    db.close()

    payload = {
        "subject_id": client.user_id,
        "range_start": f"{today}T00:00:00+03:30",
        "range_end": f"{today}T23:59:59+03:30",
        "range_label": "امروز",
        "kind": "provider",
    }
    for email in ("user@shatouflow.ir", "admin@shatouflow.ir"):
        login(client, email)
        html = client.post("/api/functions/generateHtmlReport", json=payload)
        assert html.status_code == 200, html.text
        assert html.json()["html"].count('<details class="day">') == 1
        assert "متن گزارش امروز" in html.json()["html"]
        activity = client.post("/api/functions/getTeamActivityReport", json=payload)
        assert activity.status_code == 200, activity.text
        dailies = activity.json()["members"][0]["daily_reports"]
        assert len(dailies) == 1
        assert dailies[0]["report_date"] == today


def test_weekly_compose_writes_daily_work_once():
    from types import SimpleNamespace

    from app.services.weekly_report import _compose_html, _compose_text

    emp = SimpleNamespace(full_name="محدثه مرادی")
    days = [{
        "date": "2026-10-11",
        "heading": "شنبه ۱۹ مهر ۱۴۰۵",
        "report_text": "کارهای روزانه ثبت‌شده",
        "tasks": ["تسک یک"],
    }]
    paragraphs = {"2026-10-11": "کارهای روزانه ثبت‌شده"}
    text = _compose_text(emp, days, paragraphs, "شنبه تا چهارشنبه")
    html = _compose_html(emp, days, paragraphs, "شنبه تا چهارشنبه")
    assert text.count("کارهای روزانه ثبت‌شده") == 1
    assert html.count("کارهای روزانه ثبت‌شده") == 1
    assert "گزارش ثبت‌شده" not in text
    assert "گزارش ثبت‌شده" not in html
