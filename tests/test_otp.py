from tests.conftest import login


def _session():
    from app import main as mainmod
    return mainmod.SessionLocal()


def _employee(employee_id):
    from app.models import Employee
    db = _session()
    try:
        return db.get(Employee, employee_id)
    finally:
        db.close()


def _set_mobile(employee_id, mobile="09212583448"):
    from app.models import Employee
    db = _session()
    emp = db.get(Employee, employee_id)
    emp.mobile = mobile
    db.commit()
    db.close()


def _set_otp(employee_id, code, expires_at):
    from app.models import Employee
    db = _session()
    emp = db.get(Employee, employee_id)
    emp.reset_code = code
    emp.reset_code_expires_at = expires_at
    db.commit()
    db.close()


def test_reset_unknown_mobile_does_not_send_sms(client, monkeypatch):
    sent = []
    monkeypatch.setattr("app.services.auth.send_verify_code", lambda phone, code: sent.append((phone, code)) or {"ok": True})
    res = client.post("/api/functions/employeeAuth", json={
        "action": "requestPasswordReset",
        "mobile": "09120000000",
    })
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "sent"
    assert sent == []


def test_reset_unregistered_mobile_does_not_send_sms(client, monkeypatch):
    sent = []
    monkeypatch.setattr("app.services.auth.send_verify_code", lambda phone, code: sent.append((phone, code)) or {"ok": True})
    res = client.post("/api/functions/employeeAuth", json={
        "action": "requestPasswordReset",
        "mobile": "09212583448",
    })
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "sent"
    assert sent == []
    emp = _employee(client.user_id)
    assert not emp.reset_code


def test_reset_sends_otp_sms_and_accepts_code(client, monkeypatch):
    sent = []
    monkeypatch.setattr("app.services.auth.send_verify_code", lambda phone, code: sent.append((phone, code)) or {"ok": True})
    _set_mobile(client.user_id, "09212583448")
    res = client.post("/api/functions/employeeAuth", json={
        "action": "requestPasswordReset",
        "mobile": "09212583448",
    })
    assert res.status_code == 200, res.text
    assert res.json()["status"] == "sent"
    assert len(sent) == 1
    phone, code = sent[0]
    assert phone == "09212583448"
    assert code.isdigit() and len(code) == 6
    emp = _employee(client.user_id)
    assert emp.reset_code == code

    bad = client.post("/api/functions/employeeAuth", json={
        "action": "resetPasswordWithCode",
        "mobile": "09212583448",
        "code": "000000",
        "new_password": "NewPass1405",
        "confirm_password": "NewPass1405",
    })
    assert bad.status_code == 400

    persian = code.translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))
    ok = client.post("/api/functions/employeeAuth", json={
        "action": "resetPasswordWithCode",
        "mobile": "09212583448",
        "code": persian,
        "new_password": "NewPass1405",
        "confirm_password": "NewPass1405",
    })
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "success"
    emp = _employee(client.user_id)
    assert emp.reset_code == ""
    from app.security import verify_password
    assert verify_password("NewPass1405", emp.password)


def test_reset_expired_otp_is_rejected(client, monkeypatch):
    monkeypatch.setattr("app.services.auth.send_verify_code", lambda phone, code: {"ok": True})
    _set_mobile(client.user_id)
    _set_otp(client.user_id, "654321", "2000-01-01T00:00:00+00:00")
    res = client.post("/api/functions/employeeAuth", json={
        "action": "resetPasswordWithCode",
        "mobile": "09212583448",
        "code": "654321",
        "new_password": "NewPass1405",
        "confirm_password": "NewPass1405",
    })
    assert res.status_code == 400
    assert "منقضی" in res.json()["error"]


def test_reset_cooldown_does_not_resend(client, monkeypatch):
    sent = []
    monkeypatch.setattr("app.services.auth.send_verify_code", lambda phone, code: sent.append((phone, code)) or {"ok": True})
    _set_mobile(client.user_id)
    first = client.post("/api/functions/employeeAuth", json={
        "action": "requestPasswordReset",
        "mobile": "09212583448",
    })
    assert first.status_code == 200
    second = client.post("/api/functions/employeeAuth", json={
        "action": "requestPasswordReset",
        "mobile": "09212583448",
    })
    assert second.status_code == 200
    assert len(sent) == 1


def test_change_password_without_mobile_still_works(client, monkeypatch):
    sent = []
    monkeypatch.setattr("app.services.auth.send_verify_code", lambda phone, code: sent.append((phone, code)) or {"ok": True})
    login(client, "user@shatouflow.ir")
    otp = client.post("/api/functions/employeeAuth", json={
        "action": "requestChangePasswordOtp",
        "current_password": "ShatouFlow@1405",
    })
    assert otp.status_code == 200, otp.text
    assert otp.json()["status"] == "skipped"
    assert sent == []
    changed = client.post("/api/functions/employeeAuth", json={
        "action": "changePassword",
        "current_password": "ShatouFlow@1405",
        "new_password": "NewPass1405",
    })
    assert changed.status_code == 200, changed.text
    assert changed.json()["success"] is True


def test_change_password_requires_otp_when_mobile_exists(client, monkeypatch):
    sent = []
    monkeypatch.setattr("app.services.auth.send_verify_code", lambda phone, code: sent.append((phone, code)) or {"ok": True})
    _set_mobile(client.user_id, "09212583448")
    login(client, "user@shatouflow.ir")
    missing = client.post("/api/functions/employeeAuth", json={
        "action": "changePassword",
        "current_password": "ShatouFlow@1405",
        "new_password": "NewPass1405",
    })
    assert missing.status_code == 400
    assert "کد تأیید" in missing.json()["error"]

    wrong_pw = client.post("/api/functions/employeeAuth", json={
        "action": "requestChangePasswordOtp",
        "current_password": "wrong-password",
    })
    assert wrong_pw.status_code == 401

    otp = client.post("/api/functions/employeeAuth", json={
        "action": "requestChangePasswordOtp",
        "current_password": "ShatouFlow@1405",
    })
    assert otp.status_code == 200, otp.text
    assert otp.json()["status"] == "sent"
    assert otp.json()["mobile_hint"].startswith("0921")
    assert len(sent) == 1
    _phone, code = sent[0]
    assert _phone == "09212583448"

    bad = client.post("/api/functions/employeeAuth", json={
        "action": "changePassword",
        "current_password": "ShatouFlow@1405",
        "new_password": "NewPass1405",
        "otp_code": "000000",
    })
    assert bad.status_code == 400

    ok = client.post("/api/functions/employeeAuth", json={
        "action": "changePassword",
        "current_password": "ShatouFlow@1405",
        "new_password": "NewPass1405",
        "otp_code": code,
    })
    assert ok.status_code == 200, ok.text
    assert ok.json()["success"] is True
    emp = _employee(client.user_id)
    assert emp.reset_code == ""
    from app.security import verify_password
    assert verify_password("NewPass1405", emp.password)


def test_sms_helper_skips_http_in_test_env():
    from app.services.sms import send_verify_code
    result = send_verify_code("09212583448", "123456")
    assert result["skipped"] is True


def test_sms_payload_matches_melipayamak_zip(monkeypatch):
    from app import config as cfg
    from app.services import sms as smsmod

    monkeypatch.setattr(cfg.settings, "app_env", "production")
    captured = {}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"RetStatus": 1, "StrRetStatus": "Ok"}

    def fake_post(url, data=None, timeout=None):
        captured["url"] = url
        captured["data"] = data
        captured["timeout"] = timeout
        return FakeResp()

    monkeypatch.setattr(smsmod.httpx, "post", fake_post)
    raw = smsmod.send_verify_code("09212583448", "553210")
    assert raw["RetStatus"] == 1
    assert captured["url"] == smsmod.OTP_API_URL
    assert captured["data"]["to"] == "09212583448"
    assert captured["data"]["text"] == "553210"
    assert captured["data"]["bodyId"] == "553213"
    assert captured["data"]["username"] == "09386308609"


def test_reset_sms_failure_returns_error(client, monkeypatch):
    from app.services.sms import SmsError

    monkeypatch.setattr(
        "app.services.auth.send_verify_code",
        lambda phone, code: (_ for _ in ()).throw(SmsError("ارسال پیامک با خطا مواجه شد. دوباره تلاش کنید.")),
    )
    _set_mobile(client.user_id)
    res = client.post("/api/functions/employeeAuth", json={
        "action": "requestPasswordReset",
        "mobile": "09212583448",
    })
    assert res.status_code == 502
    assert "پیامک" in res.json()["error"]
