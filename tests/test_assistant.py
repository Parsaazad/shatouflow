from datetime import datetime, timedelta, timezone

from tests.conftest import login


def _llm(client, text):
    return client.post("/api/v1/llm", json={
        "include_work_context": True,
        "prompt": f'پیام کاربر: "{text}"',
        "response_json_schema": {
            "type": "object",
            "properties": {"response": {"type": "string"}, "action": {"type": "string"}},
            "required": ["response", "action"],
        },
    })


def test_assistant_team_and_followups_use_live_data(client):
    login(client, "admin@shatouflow.ir")
    empty_team = _llm(client, "خلاصه وضعیت تیم و کارهای باز امروز را بده")
    assert empty_team.status_code == 200, empty_team.text
    body = empty_team.json()
    assert body["action"] == "none"
    assert "ساره شکاری" in body["response"]
    assert "وظیفه" in body["response"] or "کار" in body["response"]
    assert "وظیفه جدید" not in body["response"]

    empty_follow = _llm(client, "پیگیری‌های فروش و کلینیک امروز را بگو")
    assert empty_follow.status_code == 200, empty_follow.text
    follow_text = empty_follow.json()["response"]
    assert empty_follow.json()["action"] == "none"
    assert "پیگیری" in follow_text
    assert "وظیفه جدید" not in follow_text
    assert "ایجاد وظیفه" not in follow_text

    howto = _llm(client, "چطور گزارش یک کلینیک را آماده کنم؟")
    assert howto.status_code == 200
    assert "گزارش‌گیر" in howto.json()["response"] or "پزشکان" in howto.json()["response"]
    assert howto.json()["action"] == "none"

    delayed = _llm(client, "وظایف با تأخیر سازمان را نشان بده")
    assert delayed.status_code == 200
    assert delayed.json()["action"] == "none"
    assert "تأخیر" in delayed.json()["response"]


def test_assistant_lists_real_followup_and_delayed_task(client):
    login(client, "admin@shatouflow.ir")
    created = client.post("/api/v1/customers", json={
        "name": "کلینیک نور",
        "kind": "clinic",
        "city": "تهران",
        "phone": "02188001111",
    })
    assert created.status_code == 200, created.text
    tehran = timezone(timedelta(hours=3, minutes=30))
    due = datetime.now(tehran).replace(hour=15, minute=0, second=0, microsecond=0).isoformat()
    follow = client.post("/api/v1/follow-ups", json={
        "customer_id": created.json()["id"],
        "title": "تماس معرفی شاتو",
        "channel": "call",
        "happened": "با مسئول خرید صحبت شد.",
        "remaining": "ارسال کاتالوگ آیسر",
        "due_at": due,
    })
    assert follow.status_code == 200, follow.text

    task = client.post("/api/v1/entities/Task/create", json={"args": {"data": {
        "title": "هماهنگی دمو معوق",
        "status": "To Do",
        "priority": "High",
        "deadline": "2020-01-01T00:00:00+00:00",
        "assigned_to_id": client.admin_id,
        "assigned_to_name": "ساره شکاری",
    }}})
    assert task.status_code == 200, task.text

    listed = _llm(client, "پیگیری‌های فروش و کلینیک امروز را بگو")
    assert listed.status_code == 200, listed.text
    assert "کلینیک نور" in listed.json()["response"] or "کاتالوگ" in listed.json()["response"]
    assert listed.json()["action"] == "none"
    assert "وظیفه جدید" not in listed.json()["response"]

    delayed = _llm(client, "وظایف با تأخیر سازمان را نشان بده")
    assert "هماهنگی دمو معوق" in delayed.json()["response"]

    team = _llm(client, "خلاصه وضعیت تیم و کارهای باز امروز را بده")
    assert "هماهنگی دمو معوق" in team.json()["response"]
    assert "کلینیک نور" in team.json()["response"] or "کاتالوگ" in team.json()["response"]


def test_assistant_create_task_intent_still_works(client):
    login(client, "admin@shatouflow.ir")
    res = _llm(client, "یک وظیفه فوری جدید برای من ایجاد کن")
    assert res.status_code == 200, res.text
    assert res.json()["action"] == "create_task"


def test_assistant_quoted_create_and_lifecycle_intents(client):
    from app.services.assistant_context import (
        classify_intent,
        extract_user_utterance,
        parse_create_params,
        parse_named_task,
    )

    uttered = 'یک تسک جدید ایجاد کن با عنوان "کد زدن برای آقا مصطفی عزیز"'
    wrapped = (
        'تو دستیار هستی.\n'
        f'پیام کاربر: "{uttered}"'
    )
    assert extract_user_utterance(wrapped) == uttered
    marked = f"<<<USER_MESSAGE>>>\n{uttered}\n<<<END_USER_MESSAGE>>>"
    assert extract_user_utterance(marked) == uttered
    assert classify_intent(uttered) == "create_task"
    created = parse_create_params(uttered)
    assert created["title"] == "کد زدن برای آقا مصطفی عزیز"
    assert parse_create_params("یک وظیفه فوری جدید برای من ایجاد کن")["title"] == "وظیفه فوری جدید برای من"
    assert parse_named_task('وظیفه "هماهنگی دمو معوق" را شروع کن') == "هماهنگی دمو معوق"
    assert classify_intent("وظیفه هماهنگی دمو معوق را شروع کن") == "start_task"
    assert classify_intent("وظیفه هماهنگی دمو معوق را متوقف کن") == "pause_task"
    assert classify_intent("وظیفه هماهنگی دمو معوق را تکمیل کن") == "finish_task"
    assert classify_intent("ادامه بده وظیفه هماهنگی دمو معوق") == "resume_task"
    assert classify_intent("یادداشت اضافه کن که با مشتری هماهنگ شد") == "add_note"
    assert classify_intent("این وظیفه را مسدود کن") == "report_blocker"

    login(client, "admin@shatouflow.ir")
    res = _llm(client, uttered)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["action"] == "create_task"
    assert body.get("action_params", {}).get("title") == "کد زدن برای آقا مصطفی عزیز"
    assert "کد زدن برای آقا مصطفی عزیز" in body["response"]

    start = _llm(client, 'شروع کن وظیفه "هماهنگی دمو معوق"')
    assert start.status_code == 200, start.text
    assert start.json()["action"] == "start_task"
    assert start.json().get("action_params", {}).get("title") == "هماهنگی دمو معوق"
