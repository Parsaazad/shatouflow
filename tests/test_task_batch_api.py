from app.models import AuditLog, Customer, Employee, Notification, Task
from app.security import hash_password
from tests.conftest import login

SAMPLE = "به سارا گزارش فروش هفتگی رو بده تا پنجشنبه، به رضا پیگیری دکتر احمدی با اولویت بالا، و به مریم آپدیت لیست قیمت آیزر تا آخر هفته"


def _people():
    from app.db import SessionLocal
    db = SessionLocal()
    rows = []
    for name, email in (("سارا احمدی", "sara-b@shatouflow.ir"), ("رضا محمدی", "reza1-b@shatouflow.ir"), ("رضا کریمی", "reza2-b@shatouflow.ir"), ("مریم نوری", "maryam-b@shatouflow.ir")):
        emp = Employee(
            full_name=name, email=email, password=hash_password("ShatouFlow@1405"),
            must_change_password=False, role="user", department="Sales", is_active=True, status="active",
        )
        db.add(emp)
        rows.append(emp)
    db.add(Customer(code="DR-A", name="دکتر احمدی", kind="doctor", city="تهران"))
    db.commit()
    db.close()


def test_preview_does_not_save_and_commit_is_idempotent(client):
    _people()
    login(client, "admin@shatouflow.ir")
    preview = client.post("/api/v1/assistant/tasks/batch/preview", json={"text": SAMPLE})
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["kind"] == "batch"
    assert len(body["tasks"]) == 3
    assert "ثبت کردم" not in body["summary"]
    assert body["tasks"][1]["status"] == "ambiguous"
    from app.db import SessionLocal
    db = SessionLocal()
    assert db.query(Task).count() == 0
    db.close()

    ready = [row["index"] for row in body["tasks"] if not row["blocked"]]
    first = client.post("/api/v1/assistant/tasks/batch/commit", json={"confirmation_id": body["confirmation_id"], "selected": ready})
    assert first.status_code == 200, first.text
    assert all(item["ok"] for item in first.json()["results"])
    again = client.post("/api/v1/assistant/tasks/batch/commit", json={"confirmation_id": body["confirmation_id"], "selected": ready})
    assert [item["id"] for item in again.json()["results"]] == [item["id"] for item in first.json()["results"]]
    db = SessionLocal()
    assert db.query(Task).count() == len(ready)
    assert db.query(Notification).count() == len(ready)
    assert db.query(AuditLog).filter(AuditLog.action == "assistant_task_created").count() == len(ready)
    db.close()


def test_employee_cannot_batch_assign(client):
    login(client, "user@shatouflow.ir")
    res = client.post("/api/v1/assistant/tasks/batch/preview", json={"text": "به سارا گزارش را بده"})
    assert res.status_code == 403
