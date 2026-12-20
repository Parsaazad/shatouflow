import json

from tests.conftest import login


TOKEN = "grok-test-token"


def _enable(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "grok_bot_token", TOKEN)
    monkeypatch.setattr(settings, "grok_bot_email", "admin@shatouflow.ir")


def _mcp(client, body, token=TOKEN):
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    return client.post("/api/mcp", json=body, headers=headers)


def _call(client, name, arguments=None):
    res = _mcp(client, {
        "jsonrpc": "2.0",
        "id": 3,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    })
    assert res.status_code == 200, res.text
    payload = res.json()
    assert payload.get("result"), payload
    text = payload["result"]["content"][0]["text"]
    return payload["result"].get("isError"), json.loads(text)


def test_grok_mcp_requires_token(client, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "grok_bot_token", "")
    res = client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert res.status_code == 503

    _enable(monkeypatch)
    denied = client.post("/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert denied.status_code == 401


def test_grok_mcp_project_bot_creates_and_lists_task(client, monkeypatch):
    _enable(monkeypatch)
    login(client, "admin@shatouflow.ir")

    init = _mcp(client, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init.status_code == 200, init.text
    info = init.json()["result"]
    assert info["serverInfo"]["name"] == "shatouflow"
    assert "مدیر پروژه" in (info.get("instructions") or "")

    listed = _mcp(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    names = {t["name"] for t in listed.json()["result"]["tools"]}
    assert {"team_overview", "create_task", "task_action", "list_tasks", "list_daily_reports"} <= names

    err, created = _call(client, "create_task", {
        "title": "هماهنگی دمو گراک",
        "assignee": "محدثه مرادی",
        "priority": "فوری",
    })
    assert not err, created
    assert created["ok"] is True
    task_id = created["task"]["id"]
    assert created["task"]["title"] == "هماهنگی دمو گراک"
    assert created["task"]["assigned_to_name"] == "محدثه مرادی"

    err, listed_tasks = _call(client, "list_tasks", {"query": "گراک"})
    assert not err
    assert any(t["id"] == task_id for t in listed_tasks["tasks"])

    err, started = _call(client, "task_action", {"action": "start", "task_id": task_id})
    assert not err, started
    assert started["task"]["status"] == "In Progress"

    err, overview = _call(client, "team_overview")
    assert not err
    assert overview["viewer"] == "ساره شکاری"
    assert any(t["title"] == "هماهنگی دمو گراک" for t in overview["open_tasks"])

    people_err, people = _call(client, "list_people", {"query": "محدثه"})
    assert not people_err
    assert people["people"][0]["name"] == "محدثه مرادی"


def test_mcp_alias_path(client, monkeypatch):
    _enable(monkeypatch)
    res = client.get("/mcp", headers={"Authorization": f"Bearer {TOKEN}"})
    assert res.status_code == 200
    assert res.json()["ok"] is True
