"""v6.5.1: any board column -> any other column, incl. reopening Done tasks."""
import pytest

from app.models import AuditLog, Task, TimeEntry
from tests.conftest import login

LC = "/api/functions/taskLifecycle"
STATUSES = ["To Do", "In Progress", "Paused", "Blocked", "Done"]


def _act(client, action, task_id, **extra):
    return client.post(LC, json={"action": action, "task_id": task_id, **extra})


def _board_move(client, task_id, prev, dest):
    """Mirror of Tasks.jsx moveTask()."""
    if dest == "To Do":
        return _act(client, "queue", task_id)
    if dest == "In Progress":
        return _act(client, "resume" if prev == "Paused" else "start", task_id)
    if dest == "Paused":
        return _act(client, "pause", task_id, reason="Other")
    if dest == "Blocked":
        return _act(client, "block", task_id, notes="انتقال از برد")
    return _act(client, "finish", task_id)


def _make(client, status):
    r = client.post("/api/v1/entities/Task/create", json={"data": {"title": f"t-{status}", "priority": "Medium"}})
    tid = r.json()["id"]
    if status != "To Do":
        _act(client, "start", tid)
        if status != "In Progress":
            _board_move(client, tid, "In Progress", status)
    return tid


def _db():
    from app import db as dbmod
    return dbmod.SessionLocal()


@pytest.mark.parametrize("src", STATUSES)
@pytest.mark.parametrize("dest", STATUSES)
def test_any_column_to_any_column(client, src, dest):
    if src == dest:
        return
    login(client, "user@shatouflow.ir")
    tid = _make(client, src)
    r = _board_move(client, tid, src, dest)
    assert r.status_code == 200 and not r.json().get("error"), f"{src}->{dest}: {r.text}"
    assert r.json()["task"]["status"] == dest
    db = _db()
    try:
        t = db.get(Task, tid)
        running = db.query(TimeEntry).filter(TimeEntry.task_id == tid, TimeEntry.kind == "work", TimeEntry.ended_at.is_(None)).count()
        assert running == (1 if dest == "In Progress" else 0)
        assert bool(t.timer_started_at) == (dest == "In Progress")
        if dest != "Done":
            assert not t.finished_at
    finally:
        db.close()


def test_reopen_done_keeps_history_and_audits(client):
    login(client, "user@shatouflow.ir")
    tid = _make(client, "In Progress")
    _act(client, "finish", tid)
    db = _db()
    try:
        before_entries = db.query(TimeEntry).filter(TimeEntry.task_id == tid).count()
        work_before = db.get(Task, tid).actual_work_time
        hist_before = len(db.get(Task, tid).status_history or [])
    finally:
        db.close()
    r = _board_move(client, tid, "Done", "Paused")
    assert r.json()["task"]["status"] == "Paused"
    db = _db()
    try:
        t = db.get(Task, tid)
        assert t.finished_at == "" and (t.progress or 0) < 100
        assert t.actual_work_time == work_before
        assert db.query(TimeEntry).filter(TimeEntry.task_id == tid).count() == before_entries
        assert len(t.status_history) > hist_before
        a = db.query(AuditLog).filter(AuditLog.entity_id == tid, AuditLog.action == "task_reopened").one()
        assert a.before_state["status"] == "Done" and a.after_state["status"] == "Paused"
    finally:
        db.close()
