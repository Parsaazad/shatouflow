from datetime import timedelta

from app.models import Task, TimeEntry
from app.timeutil import utcnow
from tests.conftest import login


def test_pause_keeps_work_time(client):
    login(client, "user@shatouflow.ir")
    created = client.post("/api/v1/entities/Task/create", json={"data": {"title": "کار تست زمان", "priority": "Medium"}})
    assert created.status_code == 200, created.text
    task = created.json()
    start = client.post("/api/functions/taskLifecycle", json={"action": "start", "task_id": task["id"]})
    assert start.status_code == 200, start.text
    pause = client.post("/api/functions/taskLifecycle", json={"action": "pause", "task_id": task["id"], "reason": "Other"})
    assert pause.status_code == 200, pause.text
    body = pause.json()
    assert body["task"]["status"] == "Paused"
    assert body["task"]["actual_work_time"] >= 0
    entries = client.post("/api/v1/entities/TimeEntry/filter", json={"args": {"query": {"task_id": task["id"]}}})
    assert entries.status_code == 200
    kinds = {e["kind"] for e in entries.json()}
    assert "work" in kinds


def test_invalid_transition_rejected(client):
    login(client, "user@shatouflow.ir")
    created = client.post("/api/v1/entities/Task/create", json={"data": {"title": "کار تمام‌شده", "priority": "Low"}})
    task_id = created.json()["id"]
    client.post("/api/functions/taskLifecycle", json={"action": "start", "task_id": task_id})
    client.post("/api/functions/taskLifecycle", json={"action": "finish", "task_id": task_id})
    # v6.5.1: Done can be reopened via start/pause/block/queue; unblock on Done stays invalid
    again = client.post("/api/functions/taskLifecycle", json={"action": "unblock", "task_id": task_id})
    assert again.status_code in {400, 409}


def test_task_discussion_persists_and_notifies_assignee(client):
    login(client, "user@shatouflow.ir")
    created = client.post("/api/v1/entities/Task/create", json={"data": {
        "title": "گفتگوی تست",
        "assigned_to_id": client.admin_id,
    }})
    assert created.status_code == 200, created.text
    task_id = created.json()["id"]
    updated = client.post("/api/v1/entities/Task/update", json={"args": {
        "id": task_id,
        "data": {"comments": [{
            "user_id": client.user_id,
            "user_name": "محدثه مرادی",
            "content": "وضعیت را بگو",
            "created_at": "2026-09-20T12:00:00+00:00",
            "is_question": True,
        }]},
    }})
    assert updated.status_code == 200, updated.text
    comments = updated.json().get("comments") or []
    assert len(comments) == 1
    assert comments[0]["content"] == "وضعیت را بگو"

    client.post("/api/v1/auth/logout")
    login(client, "admin@shatouflow.ir")
    notes = client.post("/api/v1/entities/Notification/filter", json={"args": {
        "query": {"user_id": client.admin_id},
        "limit": 50,
    }})
    assert notes.status_code == 200, notes.text
    messages = [(n.get("title") or "") + (n.get("message") or "") for n in notes.json()]
    assert any("وضعیت را بگو" in m or "گفتگوی تست" in m for m in messages)


def test_adding_collaborator_notifies_and_lists_task_for_them(client):
    from app.db import SessionLocal
    from app.models import Employee
    from app.security import hash_password

    db = SessionLocal()
    partner = Employee(
        full_name="همکار تست",
        email="collab@shatouflow.ir",
        password=hash_password("ShatouFlow@1405"),
        must_change_password=False,
        role="user",
        department="مارکتینگ",
        is_active=True,
        status="active",
    )
    db.add(partner)
    db.commit()
    partner_id = partner.id
    db.close()

    login(client, "user@shatouflow.ir")
    created = client.post("/api/v1/entities/Task/create", json={"data": {"title": "کار مشارکتی صف"}})
    assert created.status_code == 200, created.text
    task_id = created.json()["id"]
    collab = client.post("/api/v1/entities/TaskCollaborator/create", json={"data": {
        "task_id": task_id,
        "task_title": "کار مشارکتی صف",
        "user_id": partner_id,
        "user_name": "همکار تست",
        "role": "contributor",
        "status": "active",
    }})
    assert collab.status_code == 200, collab.text

    client.post("/api/v1/auth/logout")
    login(client, "collab@shatouflow.ir")
    notes = client.post("/api/v1/entities/Notification/filter", json={"args": {
        "query": {"user_id": partner_id},
        "limit": 50,
    }})
    assert notes.status_code == 200, notes.text
    blob = " ".join((n.get("title") or "") + (n.get("message") or "") for n in notes.json())
    assert "همکار" in blob and "کار مشارکتی صف" in blob

    listed = client.post("/api/v1/entities/Task/filter", json={"args": {
        "query": {"id": {"$in": [task_id]}},
        "limit": 20,
    }})
    assert listed.status_code == 200, listed.text
    assert any(t.get("id") == task_id for t in listed.json())


def test_user_can_update_own_department_and_job_title(client):
    login(client, "user@shatouflow.ir")
    res = client.post("/api/functions/employeeAuth", json={
        "action": "updateEmployee",
        "employee_id": client.user_id,
        "target_employee_id": client.user_id,
        "data": {"department": "مارکتینگ محتوا", "job_title": "کارشناس سئو"},
    })
    assert res.status_code == 200, res.text
    emp = (res.json().get("employee") or res.json())
    assert emp.get("department") == "مارکتینگ محتوا"
    assert emp.get("job_title") == "کارشناس سئو"

    login(client, "admin@shatouflow.ir")
    listed = client.post("/api/functions/employeeAuth", json={
        "action": "listAllEmployees",
        "employee_id": client.admin_id,
    })
    assert listed.status_code == 200, listed.text
    match = next(e for e in listed.json()["employees"] if e["id"] == client.user_id)
    assert match["department"] == "مارکتینگ محتوا"
    assert match["job_title"] == "کارشناس سئو"
