from tests.conftest import login


def test_login_sets_httponly_cookie(client):
    res = client.post("/api/v1/auth/login", json={"email": "admin@shatouflow.ir", "password": "ShatouFlow@1405"})
    assert res.status_code == 200
    assert "shatouflow_session" in res.cookies
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["employee"]["email"] == "admin@shatouflow.ir"
    assert "password" not in me.json()["employee"]


def test_forged_employee_id_is_ignored(client):
    login(client, "user@shatouflow.ir")
    res = client.post("/api/functions/employeeAuth", json={"action": "getEmployee", "employee_id": client.admin_id})
    assert res.status_code == 200
    assert res.json()["employee"]["email"] == "user@shatouflow.ir"


def test_user_cannot_list_all_employees(client):
    login(client, "user@shatouflow.ir")
    rows = client.post("/api/v1/entities/Employee/list", json={"args": {"limit": 50}})
    assert rows.status_code == 200
    emails = {r["email"] for r in rows.json()}
    assert "user@shatouflow.ir" in emails
    assert "admin@shatouflow.ir" not in emails


def test_user_can_list_assignable_employees_and_create_task_for_them(client):
    login(client, "user@shatouflow.ir")
    listed = client.post("/api/functions/employeeAuth", json={"action": "listAllEmployees"})
    assert listed.status_code == 200, listed.text
    emails = {e["email"] for e in listed.json()["employees"]}
    assert "user@shatouflow.ir" in emails
    assert "admin@shatouflow.ir" in emails

    created = client.post("/api/v1/entities/Task/create", json={"args": {"data": {
        "title": "ارجاع تست به ساره",
        "assigned_to_id": client.admin_id,
        "assigned_to_name": "نام اشتباه",
    }}})
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["assigned_to_id"] == client.admin_id
    assert body["assigned_to_name"] == "ساره شکاری"
    assert body["creator_id"] == client.user_id

    own = client.post("/api/v1/entities/Task/create", json={"args": {"data": {"title": "کار خودم"}}})
    assert own.status_code == 200
    assert own.json()["assigned_to_id"] == client.user_id

    client.post("/api/v1/auth/logout")
    login(client, "admin@shatouflow.ir")
    notes = client.post("/api/v1/entities/Notification/filter", json={"args": {"query": {"user_id": client.admin_id}, "limit": 50}})
    assert notes.status_code == 200, notes.text
    messages = [n.get("message") or "" for n in notes.json()]
    assert any("ارجاع تست به ساره" in m for m in messages)


def test_user_cannot_read_other_conversation(client):
    login(client, "admin@shatouflow.ir")
    conv = client.post("/api/agents/conversations", json={"agent_name": "report_agent", "metadata": {"name": "محرمانه"}})
    conv_id = conv.json()["id"]
    client.post("/api/v1/auth/logout")
    login(client, "user@shatouflow.ir")
    stolen = client.get(f"/api/agents/conversations/{conv_id}")
    assert stolen.status_code == 403


def test_public_register_disabled(client):
    res = client.post("/api/functions/employeeAuth", json={
        "action": "register",
        "full_name": "علی رضایی",
        "email": "ali@example.com",
        "mobile": "09121234567",
        "department": "شاتو",
        "password": "StrongPass1",
        "confirm_password": "StrongPass1",
    })
    assert res.status_code == 403


def test_register_waits_for_full_access_approval(client, monkeypatch):
    from app import config as cfg
    monkeypatch.setattr(cfg.settings, "allow_public_register", True)
    res = client.post("/api/functions/employeeAuth", json={
        "action": "register",
        "full_name": "علی رضایی",
        "email": "ali.new@example.com",
        "mobile": "09121234568",
        "department": "شاتو",
        "password": "StrongPass1!",
        "confirm_password": "StrongPass1!",
    })
    assert res.status_code == 200
    assert res.json()["status"] == "pending_approval"
    watch = res.json()["watch_token"]
    again = client.post("/api/functions/employeeAuth", json={
        "action": "register",
        "full_name": "علی رضایی",
        "email": "ali.new@example.com",
        "mobile": "09121234568",
        "department": "شاتو",
        "password": "StrongPass1!",
        "confirm_password": "StrongPass1!",
    })
    assert again.status_code == 200
    assert again.json()["status"] == "pending_approval"
    waiting = client.post("/api/functions/employeeAuth", json={"action": "claimApproval", "watch_token": watch})
    assert waiting.status_code == 200
    assert waiting.json()["status"] == "pending_approval"
    denied = client.post("/api/v1/auth/login", json={"email": "ali.new@example.com", "password": "StrongPass1!"})
    assert denied.status_code == 403
    login(client, "admin@shatouflow.ir")
    listed = client.post("/api/functions/employeeAuth", json={"action": "listEmployees"})
    pending = next(e for e in listed.json()["employees"] if e["email"] == "ali.new@example.com")
    approved = client.post("/api/functions/employeeAuth", json={
        "action": "approveEmployee",
        "target_employee_id": pending["id"],
    })
    assert approved.status_code == 200
    client.post("/api/v1/auth/logout")
    claimed = client.post("/api/functions/employeeAuth", json={"action": "claimApproval", "watch_token": watch})
    assert claimed.status_code == 200
    assert claimed.json()["status"] == "active"
    assert claimed.json()["employee"]["email"] == "ali.new@example.com"
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["employee"]["email"] == "ali.new@example.com"


def test_proxy_gone(client):
    login(client, "admin@shatouflow.ir")
    res = client.post("/api/proxy", json={"type": "entity", "entity": "Task", "operation": "list"})
    assert res.status_code == 410


def test_jobs_require_admin(client):
    login(client, "user@shatouflow.ir")
    res = client.post("/api/functions/autoMarkDelayed", json={})
    assert res.status_code == 403


def _image_bytes(fmt, size=(80, 60), color=(30, 90, 180)):
    from io import BytesIO
    from PIL import Image
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format=fmt)
    return buf.getvalue()


def _webp_ok(raw: bytes):
    from io import BytesIO
    from PIL import Image
    assert raw[:4] == b"RIFF" and raw[8:12] == b"WEBP"
    img = Image.open(BytesIO(raw))
    assert img.format == "WEBP"
    return img


def test_avatar_upload_converts_any_image_to_webp(client, tmp_path):
    login(client, "user@shatouflow.ir")
    denied = client.post("/api/v1/auth/avatar", files={"file": ("clip.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 40, "video/mp4")})
    assert denied.status_code == 400
    assert "فقط عکس" in denied.json()["error"]

    pdf = client.post("/api/v1/auth/avatar", files={"file": ("doc.pdf", b"%PDF-1.4\n%", "application/pdf")})
    assert pdf.status_code == 400

    first = None
    for name, fmt, mime in (("me.png", "PNG", "image/png"), ("me.jpg", "JPEG", "image/jpeg"), ("me.gif", "GIF", "image/gif"), ("me.bmp", "BMP", "image/bmp")):
        res = client.post("/api/v1/auth/avatar", files={"file": (name, _image_bytes(fmt, size=(900, 400)), mime)})
        assert res.status_code == 200, res.text
        url = res.json()["employee"]["avatar_url"]
        assert url.endswith(".webp")
        stored = url.rsplit("/", 1)[-1]
        raw = (tmp_path / "uploads" / stored).read_bytes()
        img = _webp_ok(raw)
        assert max(img.size) <= 512
        got = client.get(url)
        assert got.status_code == 200
        assert got.headers["content-type"].startswith("image/webp")
        _webp_ok(got.content)
        if first is None:
            first = stored
        else:
            assert not (tmp_path / "uploads" / first).exists()
            first = stored

    from io import BytesIO
    from PIL import Image
    heic_ok = False
    try:
        from pillow_heif import from_pillow, register_heif_opener
        register_heif_opener()
        heif_buf = BytesIO()
        from_pillow(Image.new("RGB", (64, 64), (30, 90, 180))).save(heif_buf)
        heic_ok = True
    except Exception:
        heic_ok = False
    if heic_ok:
        heif = client.post("/api/v1/auth/avatar", files={"file": ("me.heic", heif_buf.getvalue(), "image/heic")})
        assert heif.status_code == 200, heif.text
        url = heif.json()["employee"]["avatar_url"]
        assert url.endswith(".webp")
        raw = (tmp_path / "uploads" / url.rsplit("/", 1)[-1]).read_bytes()
        _webp_ok(raw)

    me = client.get("/api/v1/auth/me")
    assert me.json()["employee"]["avatar_url"].endswith(".webp")


def test_avatar_upload_requires_login(client):
    res = client.post("/api/v1/auth/avatar", files={"file": ("me.png", _image_bytes("PNG"), "image/png")})
    assert res.status_code == 401


def test_avatar_can_be_deleted(client, tmp_path):
    denied = client.delete("/api/v1/auth/avatar")
    assert denied.status_code == 401
    login(client, "user@shatouflow.ir")
    empty = client.delete("/api/v1/auth/avatar")
    assert empty.status_code == 200
    assert empty.json()["employee"]["avatar_url"] == ""
    uploaded = client.post("/api/v1/auth/avatar", files={"file": ("me.png", _image_bytes("PNG"), "image/png")})
    assert uploaded.status_code == 200, uploaded.text
    url = uploaded.json()["employee"]["avatar_url"]
    stored = url.rsplit("/", 1)[-1]
    assert (tmp_path / "uploads" / stored).exists()
    removed = client.delete("/api/v1/auth/avatar")
    assert removed.status_code == 200, removed.text
    assert removed.json()["employee"]["avatar_url"] == ""
    assert not (tmp_path / "uploads" / stored).exists()
    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["employee"]["avatar_url"] == ""
    missing = client.get(url)
    assert missing.status_code == 404


def test_avatar_change_is_broadcast(client):
    login(client, "user@shatouflow.ir")
    with client.websocket_connect("/ws") as ws:
        uploaded = client.post("/api/v1/auth/avatar", files={"file": ("me.png", _image_bytes("PNG", size=(320, 180)), "image/png")})
        assert uploaded.status_code == 200, uploaded.text
        url = uploaded.json()["employee"]["avatar_url"]
        seen = None
        for _ in range(8):
            msg = ws.receive_json()
            if msg.get("type") == "avatar.changed":
                seen = msg
                break
        assert seen is not None, "avatar event missing"
        assert seen["user_id"] == client.user_id
        assert seen["avatar_url"] == url
        assert seen["avatar_url"].endswith(".webp")


def test_user_can_delete_own_notifications_only(client):
    login(client, "user@shatouflow.ir")
    created = client.post("/api/v1/entities/Task/create", json={"args": {"data": {"title": "اعلان قابل پاک شدن"}}})
    assert created.status_code == 200, created.text
    notes = client.post("/api/v1/entities/Notification/filter", json={"args": {"query": {"user_id": client.user_id}, "limit": 20}})
    assert notes.status_code == 200, notes.text
    own = next(n for n in notes.json() if "اعلان قابل پاک شدن" in (n.get("message") or ""))
    removed = client.post("/api/v1/entities/Notification/delete", json={"args": {"id": own["id"]}})
    assert removed.status_code == 200, removed.text
    again = client.post("/api/v1/entities/Notification/filter", json={"args": {"query": {"user_id": client.user_id}, "limit": 20}})
    assert all(n["id"] != own["id"] for n in again.json())
    client.post("/api/v1/auth/logout")
    login(client, "admin@shatouflow.ir")
    admin_task = client.post("/api/v1/entities/Task/create", json={"args": {"data": {"title": "اعلان مدیرعامل"}}})
    assert admin_task.status_code == 200, admin_task.text
    admin_notes = client.post("/api/v1/entities/Notification/filter", json={"args": {"query": {"user_id": client.admin_id}, "limit": 20}})
    admin_note = next(n for n in admin_notes.json() if "اعلان مدیرعامل" in (n.get("message") or ""))
    client.post("/api/v1/auth/logout")
    login(client, "user@shatouflow.ir")
    stolen = client.post("/api/v1/entities/Notification/delete", json={"args": {"id": admin_note["id"]}})
    assert stolen.status_code == 403
    client.post("/api/v1/auth/logout")
    login(client, "admin@shatouflow.ir")
    cleared = client.post("/api/v1/entities/Notification/deleteMany", json={"args": {"query": {"user_id": client.admin_id}}})
    assert cleared.status_code == 200, cleared.text
    left = client.post("/api/v1/entities/Notification/filter", json={"args": {"query": {"user_id": client.admin_id}, "limit": 20}})
    assert left.json() == []
