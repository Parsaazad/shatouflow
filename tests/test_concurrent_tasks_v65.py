"""v6.5: several tasks in progress at once + editing in-progress / done tasks."""
from datetime import datetime, timedelta, timezone

from app.domains.time_ledger import union_seconds, work_seconds_for
from app.models import AuditLog, Task, TimeEntry, UserPresence
from tests.conftest import login

LC = "/api/functions/taskLifecycle"


def _new(client, title, **extra):
    r = client.post("/api/v1/entities/Task/create", json={"data": {"title": title, "priority": "Medium", **extra}})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _act(client, action, task_id, **extra):
    r = client.post(LC, json={"action": action, "task_id": task_id, **extra})
    assert r.status_code == 200, r.text
    assert not r.json().get("error"), r.text
    return r.json()["task"]


def _db():
    from app import db as dbmod
    return dbmod.SessionLocal()


def test_two_tasks_run_at_the_same_time(client):
    login(client, "user@shatouflow.ir")
    a, b, c = _new(client, "تماس با مشتری"), _new(client, "نوشتن گزارش"), _new(client, "ویزیت")
    _act(client, "start", a)
    _act(client, "start", b)
    _act(client, "start", c)
    db = _db()
    try:
        rows = {t.id: t for t in db.query(Task).filter(Task.id.in_([a, b, c])).all()}
        assert all(rows[x].status == "In Progress" and rows[x].timer_started_at for x in (a, b, c))
        open_work = db.query(TimeEntry).filter(TimeEntry.kind == "work", TimeEntry.ended_at.is_(None)).all()
        assert sorted(e.task_id for e in open_work) == sorted([a, b, c])
        assert not db.query(TimeEntry).filter(TimeEntry.kind == "pause").count()
    finally:
        db.close()


def test_pause_one_keeps_others_running(client):
    login(client, "user@shatouflow.ir")
    a, b = _new(client, "الف"), _new(client, "ب")
    _act(client, "start", a)
    _act(client, "start", b)
    pa = _act(client, "pause", a, reason="Other")
    assert pa["status"] == "Paused"
    db = _db()
    try:
        tb = db.get(Task, b)
        assert tb.status == "In Progress" and tb.timer_started_at
        open_work = db.query(TimeEntry).filter(TimeEntry.kind == "work", TimeEntry.ended_at.is_(None)).all()
        assert [e.task_id for e in open_work] == [b]
        pres = db.query(UserPresence).filter(UserPresence.user_id == client.user_id).first()
        if pres:
            assert pres.current_task_id == b
    finally:
        db.close()
    rb = _act(client, "resume", a)
    assert rb["status"] == "In Progress"
    fb = _act(client, "finish", b)
    assert fb["status"] == "Done"
    db = _db()
    try:
        assert db.get(Task, a).status == "In Progress"
    finally:
        db.close()


def test_restart_same_task_is_idempotent(client):
    login(client, "user@shatouflow.ir")
    a = _new(client, "تکراری")
    _act(client, "start", a)
    r = client.post(LC, json={"action": "start", "task_id": a}).json()
    assert r.get("noop") is True
    db = _db()
    try:
        assert db.query(TimeEntry).filter(TimeEntry.task_id == a, TimeEntry.ended_at.is_(None)).count() == 1
    finally:
        db.close()


def test_union_seconds_counts_overlap_once():
    t0 = datetime(2026, 10, 1, 8, 0, tzinfo=timezone.utc)
    h = timedelta(hours=1)
    assert union_seconds([(t0, t0 + h), (t0 + h / 2, t0 + 2 * h)]) == 2 * 3600  # 8:00-10:00
    assert union_seconds([(t0, t0 + h), (t0 + 2 * h, t0 + 3 * h)]) == 2 * 3600
    assert union_seconds([(t0, t0 + 3 * h), (t0 + h, t0 + 2 * h)]) == 3 * 3600
    assert union_seconds([]) == 0


def test_employee_work_seconds_not_double_counted(client):
    login(client, "user@shatouflow.ir")
    a, b = _new(client, "هم‌زمان ۱"), _new(client, "هم‌زمان ۲")
    t0 = datetime(2026, 10, 1, 8, 0, tzinfo=timezone.utc)
    db = _db()
    try:
        db.add_all([
            TimeEntry(task_id=a, employee_id=client.user_id, kind="work", started_at=t0, ended_at=t0 + timedelta(hours=2), duration_seconds=7200),
            TimeEntry(task_id=b, employee_id=client.user_id, kind="work", started_at=t0 + timedelta(hours=1), ended_at=t0 + timedelta(hours=3), duration_seconds=7200),
        ])
        db.commit()
        per = work_seconds_for(db, [client.user_id], t0 - timedelta(days=1), t0 + timedelta(days=1))
        assert per[client.user_id] == 3 * 3600  # not 4h
        from app.domains.time_ledger import work_seconds_by_task
        by_task = work_seconds_by_task(db, [a, b])
        assert by_task[a] == 7200 and by_task[b] == 7200  # each task keeps its full time
    finally:
        db.close()


def test_edit_in_progress_task_keeps_status_and_timer(client):
    login(client, "user@shatouflow.ir")
    a = _new(client, "عنوان قدیمی")
    started = _act(client, "start", a)
    r = client.post("/api/v1/entities/Task/update", json={"args": {"id": a, "data": {
        "title": "عنوان جدید", "description": "توضیح", "priority": "High",
        "deadline": "2026-10-30T10:00:00.000Z", "status": "To Do", "actual_work_time": 0, "timer_started_at": "",
    }}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["title"] == "عنوان جدید" and body["priority"] == "High"
    assert body["status"] == "In Progress"
    assert body["timer_started_at"] == started["timer_started_at"]
    db = _db()
    try:
        assert db.query(TimeEntry).filter(TimeEntry.task_id == a, TimeEntry.kind == "work", TimeEntry.ended_at.is_(None)).count() == 1
        audit = db.query(AuditLog).filter(AuditLog.entity_id == a, AuditLog.action == "task_updated").all()
        assert len(audit) == 1 and audit[0].before_state["title"] == "عنوان قدیمی" and audit[0].after_state["title"] == "عنوان جدید"
    finally:
        db.close()


def test_edit_done_task_keeps_completion_and_time(client):
    login(client, "user@shatouflow.ir")
    a = _new(client, "انجام‌شده")
    _act(client, "start", a)
    done = _act(client, "finish", a)
    r = client.post("/api/v1/entities/Task/update", json={"args": {"id": a, "data": {"title": "انجام‌شده (اصلاح)", "description": "نتیجه"}}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "Done"
    assert body["finished_at"] == done["finished_at"]
    assert body["actual_work_time"] == done["actual_work_time"]
    assert body["progress"] == 100
    assert body["status_history"] == done["status_history"]
    db = _db()
    try:
        assert db.query(TimeEntry).filter(TimeEntry.task_id == a, TimeEntry.kind == "work").count() == 1
    finally:
        db.close()


def test_noop_edit_writes_no_audit(client):
    login(client, "user@shatouflow.ir")
    a = _new(client, "بدون تغییر")
    client.post("/api/v1/entities/Task/update", json={"args": {"id": a, "data": {"seen_at": "2026-10-01T00:00:00Z"}}})
    db = _db()
    try:
        assert db.query(AuditLog).filter(AuditLog.entity_id == a, AuditLog.action == "task_updated").count() == 0
    finally:
        db.close()


def test_manager_reassigning_running_task_hands_over_timer(client):
    login(client, "admin@shatouflow.ir")
    a = _new(client, "ارجاع حین کار", assigned_to_id=client.admin_id)
    _act(client, "start", a)
    r = client.post("/api/v1/entities/Task/update", json={"args": {"id": a, "data": {
        "assigned_to_id": client.user_id, "assigned_to_name": "محدثه مرادی"}}})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "In Progress"
    db = _db()
    try:
        open_rows = db.query(TimeEntry).filter(TimeEntry.task_id == a, TimeEntry.ended_at.is_(None)).all()
        assert [(e.employee_id, e.kind) for e in open_rows] == [(client.user_id, "work")]
        closed = db.query(TimeEntry).filter(TimeEntry.task_id == a, TimeEntry.ended_at.is_not(None)).all()
        assert [e.employee_id for e in closed] == [client.admin_id]
    finally:
        db.close()


def test_edit_task_without_deadline_from_form_payload(client):
    """The edit form sends deadline=null when there is no deadline; this used to 500."""
    login(client, "user@shatouflow.ir")
    a = _new(client, "بدون مهلت")
    _act(client, "start", a)
    r = client.post("/api/v1/entities/Task/update", json={"args": {"id": a, "data": {
        "title": "بدون مهلت (ویرایش)", "description": "", "deadline": None, "estimated_time": 0,
        "folder_id": None, "task_type": "", "department": "", "voice_notes": [],
    }}})
    assert r.status_code == 200, r.text
    assert r.json()["deadline"] == "" and r.json()["status"] == "In Progress"
    _act(client, "finish", a)
    r = client.post("/api/v1/entities/Task/update", json={"args": {"id": a, "data": {"title": "تمام (ویرایش)", "deadline": None}}})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "Done"
