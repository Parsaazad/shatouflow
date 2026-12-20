from datetime import datetime

from app.models import DailyWorkReport, Task
from app.timeutil import TEHRAN
from tests.conftest import login


def _db():
    from app.db import SessionLocal
    return SessionLocal()

WEDNESDAY = datetime(2026, 9, 23, 15, 0, tzinfo=TEHRAN)


def _freeze_wednesday(monkeypatch):
    monkeypatch.setattr("app.timeutil.tehran_now", lambda: WEDNESDAY)
    monkeypatch.setattr("app.config.settings.app_env", "staging")


def _user(client):
    return login(client, "user@shatouflow.ir")


def _seed(user_id, other_id):
    db = _db()
    db.add(DailyWorkReport(
        user_id=user_id,
        user_name="محدثه مرادی",
        report_date="2026-09-19",
        work_report_text="پیگیری پروندهٔ شنبه انجام شد.",
        status="active",
    ))
    db.add(DailyWorkReport(
        user_id=user_id,
        user_name="محدثه مرادی",
        report_date="2026-09-23",
        work_report_text="گزارش کارهای چهارشنبه ثبت شد.",
        status="active",
    ))
    db.add(Task(
        title="تماس با کلینیک نور",
        assigned_to_id=user_id,
        status="Done",
        finished_at="2026-09-21T09:00:00+03:30",
    ))
    db.add(Task(
        title="بستن پروندهٔ چهارشنبه",
        assigned_to_id=user_id,
        status="Done",
        finished_at="2026-09-23T11:00:00+03:30",
    ))
    db.add(Task(
        title="کار شخص دیگر",
        assigned_to_id=other_id,
        status="Done",
        finished_at="2026-09-23T11:00:00+03:30",
    ))
    db.add(Task(
        title="کار جمعه",
        assigned_to_id=user_id,
        status="Done",
        finished_at="2026-09-18T11:00:00+03:30",
    ))
    db.commit()
    db.close()


def test_staging_wednesday_weekly_report_uses_only_that_users_work(client, monkeypatch):
    _freeze_wednesday(monkeypatch)
    user = _user(client)
    _seed(user["id"], client.admin_id)

    today = client.post("/api/functions/employeeAuth", json={"action": "getMyTodayReport"})
    assert today.status_code == 200, today.text
    assert today.json()["weekly"]["enabled"] is True

    built = client.post("/api/functions/employeeAuth", json={"action": "buildMyWeeklyReport"})
    assert built.status_code == 200, built.text
    body = built.json()
    assert "تماس با کلینیک نور" in body["text"]
    assert "بستن پروندهٔ چهارشنبه" in body["text"]
    assert "گزارش کارهای چهارشنبه ثبت شد." in body["text"]
    assert "پیگیری پروندهٔ شنبه انجام شد." in body["text"]
    assert "کار شخص دیگر" not in body["text"]
    assert "کار جمعه" not in body["text"]
    assert "۲۸ شهریور" in body["text"]
    assert "۱ مهر" in body["text"]
    assert body["html"].startswith("<!doctype html>")
    assert 'dir="rtl"' in body["html"]
    assert "تماس با کلینیک نور" in body["html"]
    assert "کار شخص دیگر" not in body["html"]
    assert len(body["days"]) == 5


def test_user_weekly_report_works_on_production_wednesday(client, monkeypatch):
    monkeypatch.setattr("app.timeutil.tehran_now", lambda: WEDNESDAY)
    monkeypatch.setattr("app.config.settings.app_env", "production")
    user = _user(client)
    _seed(user["id"], client.admin_id)

    today = client.post("/api/functions/employeeAuth", json={"action": "getMyTodayReport"})
    assert today.status_code == 200, today.text
    assert today.json()["weekly"]["enabled"] is True
    built = client.post("/api/functions/employeeAuth", json={"action": "buildMyWeeklyReport"})
    assert built.status_code == 200, built.text
    assert "تماس با کلینیک نور" in built.json()["text"]


def test_weekly_report_is_absent_outside_wednesday(client, monkeypatch):
    user = _user(client)
    _seed(user["id"], client.admin_id)
    monkeypatch.setattr("app.config.settings.app_env", "production")
    monkeypatch.setattr("app.timeutil.tehran_now", lambda: datetime(2026, 9, 26, 12, 0, tzinfo=TEHRAN))
    saturday = client.post("/api/functions/employeeAuth", json={"action": "getMyTodayReport"})
    assert saturday.json()["weekly"]["enabled"] is False
    too_early = client.post("/api/functions/employeeAuth", json={"action": "buildMyWeeklyReport"})
    assert too_early.status_code == 400


def test_wednesday_tasks_alone_unlock_the_weekly_report(client, monkeypatch):
    _freeze_wednesday(monkeypatch)
    user = _user(client)
    db = _db()
    db.add(Task(
        title="فقط وظیفهٔ چهارشنبه",
        assigned_to_id=user["id"],
        status="Done",
        finished_at="2026-09-23T16:00:00+03:30",
    ))
    db.commit()
    db.close()

    today = client.post("/api/functions/employeeAuth", json={"action": "getMyTodayReport"})
    assert today.json()["weekly"]["enabled"] is True
    built = client.post("/api/functions/employeeAuth", json={"action": "buildMyWeeklyReport"})
    assert built.status_code == 200, built.text
    assert "فقط وظیفهٔ چهارشنبه" in built.json()["text"]


def test_manager_weekly_report_stays_staging_only(client, monkeypatch):
    monkeypatch.setattr("app.timeutil.tehran_now", lambda: WEDNESDAY)
    monkeypatch.setattr("app.config.settings.app_env", "production")
    login(client, "admin@shatouflow.ir")
    hidden = client.post("/api/functions/employeeAuth", json={"action": "getMyTodayReport"})
    assert hidden.status_code == 200
    assert hidden.json()["weekly"]["enabled"] is False
    denied = client.post("/api/functions/employeeAuth", json={"action": "buildMyWeeklyReport"})
    assert denied.status_code == 404

