from tests.conftest import login


def test_targeted_cleanup_counts_match(client):
    login(client, "admin@shatouflow.ir")
    pre = client.post("/api/functions/employeeAuth", json={
        "action": "targetedCleanupPreflight",
        "keep_employee_ids": [client.admin_id],
    })
    assert pre.status_code == 200, pre.text
    counts = pre.json()["counts"]
    assert counts["employees"] >= 1
    wiped = client.post("/api/functions/employeeAuth", json={
        "action": "targetedCleanup",
        "keep_employee_ids": [client.admin_id],
        "current_password": "ShatouFlow@1405",
    })
    assert wiped.status_code == 200, wiped.text
    assert wiped.json()["deleted"]["employees"] == counts["employees"]
