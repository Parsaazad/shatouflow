from tests.conftest import login


def test_crm_customer_order_followup(client):
    login(client, "admin@shatouflow.ir")
    created = client.post("/api/v1/customers", json={
        "name": "کلینیک دندانپزشکی نور",
        "kind": "clinic",
        "city": "تهران",
        "neighborhood": "ونک",
        "phone": "02188000000",
        "brands": ["shatou", "aiser"],
        "products": ["shatou_clinic", "shatou_demo", "aiser_tytan"],
        "general_interests": ["ready_meeting", "needs_sales_followup"],
        "brand_other": {"shatou": "نیاز به اتصال به نرم‌افزار نوبت‌دهی"},
    })
    assert created.status_code == 200, created.text
    customer = created.json()
    assert customer["name"] == "کلینیک دندانپزشکی نور"
    assert customer["kind"] == "clinic"
    assert customer["neighborhood"] == "ونک"
    assert "shatou_clinic" in customer["products"]
    assert customer["brand_other"]["shatou"]

    order = client.post("/api/v1/orders", json={
        "customer_id": customer["id"],
        "title": "درخواست دمو شاتو کلینیک",
        "lines": [{"title": "دمو", "quantity": 1, "unit_price": 0}],
        "create_task": True,
    })
    assert order.status_code == 200, order.text
    assert order.json()["linked_task_id"]
    assert order.json()["amount"] == 0

    priced = client.post("/api/v1/orders", json={
        "customer_id": customer["id"],
        "status": "confirmed",
        "lines": [
            {"product_id": "aiser_tytan", "quantity": 2, "unit_price": 15000000},
            {"product_id": "shatou_clinic", "quantity": 1, "unit_price": 0},
        ],
    })
    assert priced.status_code == 200, priced.text
    assert priced.json()["amount"] == 30000000
    assert len(priced.json()["lines"]) == 2
    assert {line["product_id"] for line in priced.json()["lines"]} == {"aiser_tytan", "shatou_clinic"}
    empty = client.post("/api/v1/orders", json={"customer_id": customer["id"], "lines": []})
    assert empty.status_code == 400

    follow = client.post("/api/v1/follow-ups", json={
        "customer_id": customer["id"],
        "order_id": order.json()["id"],
        "title": "تماس معرفی ایمپلنت",
        "channel": "call",
        "happened": "با مسئول خرید صحبت شد؛ به ایمپلنت تایتان علاقه‌مند هستند.",
        "remaining": "ارسال کاتالوگ AISER و هماهنگی دمو شاتو.",
        "due_at": "2030-01-01T09:00:00+03:30",
    })
    assert follow.status_code == 200, follow.text
    assert "کاتالوگ" in follow.json()["remaining"]
    listed = client.get("/api/v1/customers")
    assert any(c["id"] == customer["id"] for c in listed.json())
    report = client.get(f"/api/v1/customers/{customer['id']}/report")
    assert report.status_code == 200, report.text
    assert "کلینیک دندانپزشکی نور" in report.json()["summary"]


def test_doctor_stays_visible_with_author_and_followup(client):
    login(client, "user@shatouflow.ir")
    created = client.post("/api/v1/customers", json={
        "name": "دکتر ماندگار",
        "kind": "doctor",
        "phone": "09120000000",
        "city": "اصفهان",
    })
    assert created.status_code == 200, created.text
    doctor = created.json()
    assert doctor["created_by_name"] == "محدثه مرادی"
    assert doctor["created_by_id"] == client.user_id
    assert doctor["created_date"]
    follow = client.post("/api/v1/follow-ups", json={
        "customer_id": doctor["id"],
        "happened": "ویزیت انجام شد.",
        "remaining": "ارسال کاتالوگ.",
        "due_at": "2031-05-01T10:30:00+03:30",
    })
    assert follow.status_code == 200, follow.text
    assert follow.json()["created_by_name"] == "محدثه مرادی"
    client.post("/api/v1/auth/logout")
    login(client, "admin@shatouflow.ir")
    listed = client.get("/api/v1/customers")
    assert listed.status_code == 200
    row = next(item for item in listed.json() if item["id"] == doctor["id"])
    assert row["created_by_name"] == "محدثه مرادی"
    detail = client.get(f"/api/v1/customers/{doctor['id']}")
    assert detail.status_code == 200
    assert any(item["created_by_name"] == "محدثه مرادی" and "ویزیت" in (item.get("happened") or "") for item in detail.json()["follow_ups"])
    fid = follow.json()["id"]
    edited = client.patch(f"/api/v1/follow-ups/{fid}", json={
        "happened": "ویزیت اصلاح شد.",
        "remaining": "تماس هفته بعد.",
        "due_at": "2031-06-02T11:15:00+03:30",
        "channel": "visit",
    })
    assert edited.status_code == 200, edited.text
    assert edited.json()["happened"] == "ویزیت اصلاح شد."
    assert edited.json()["channel"] == "visit"
    assert "2031-06-02" in edited.json()["due_at"]
    removed = client.delete(f"/api/v1/follow-ups/{fid}")
    assert removed.status_code == 200, removed.text
    again = client.get(f"/api/v1/customers/{doctor['id']}")
    assert again.status_code == 200
    assert all(item["id"] != fid for item in again.json()["follow_ups"])
    missing = client.delete(f"/api/v1/follow-ups/{fid}")
    assert missing.status_code == 404


def test_customer_requires_city_and_rejects_duplicates(client):
    login(client, "admin@shatouflow.ir")
    missing_city = client.post("/api/v1/customers", json={
        "name": "دکتر بدون شهر",
        "kind": "doctor",
        "phone": "09121110000",
    })
    assert missing_city.status_code == 400
    short_phone = client.post("/api/v1/customers", json={
        "name": "دکتر شماره کوتاه",
        "kind": "doctor",
        "phone": "123",
        "city": "تهران",
    })
    assert short_phone.status_code == 400
    first = client.post("/api/v1/customers", json={
        "name": "دکتر یکتا",
        "kind": "doctor",
        "phone": "09123334455",
        "city": "شیراز",
        "neighborhood": "ستارخان",
    })
    assert first.status_code == 200, first.text
    same_name = client.post("/api/v1/customers", json={
        "name": "دکتر یکتا",
        "kind": "clinic",
        "phone": "02188001234",
        "city": "اصفهان",
    })
    assert same_name.status_code == 400
    same_phone = client.post("/api/v1/customers", json={
        "name": "کلینیک دیگر",
        "kind": "clinic",
        "phone": "۰۹۱۲۳۳۳۴۴۵۵",
        "city": "رشت",
    })
    assert same_phone.status_code == 400
    bad_city = client.post("/api/v1/customers", json={
        "name": "دکتر شهر غلط",
        "kind": "doctor",
        "phone": "09124445566",
        "city": "Tehran",
    })
    assert bad_city.status_code == 400
    partial = client.post("/api/v1/customers", json={
        "name": "دکتر شهر ناقص",
        "kind": "doctor",
        "phone": "09124445567",
        "city": "ته",
    })
    assert partial.status_code == 400


def test_follow_edit_is_limited_to_author_and_ceo(client):
    login(client, "user@shatouflow.ir")
    created = client.post("/api/v1/customers", json={
        "name": "دکتر محدود",
        "kind": "doctor",
        "phone": "09125556677",
        "city": "یزد",
    })
    assert created.status_code == 200, created.text
    doctor_id = created.json()["id"]
    follow = client.post("/api/v1/follow-ups", json={
        "customer_id": doctor_id,
        "happened": "تماس اول.",
        "remaining": "تماس دوباره.",
        "due_at": "2032-01-01T10:00:00+03:30",
        "create_task": False,
    })
    assert follow.status_code == 200, follow.text
    fid = follow.json()["id"]
    assert follow.json()["last_follower_name"] == "محدثه مرادی"
    own = client.patch(f"/api/v1/follow-ups/{fid}", json={"remaining": "تماس خودم."})
    assert own.status_code == 200, own.text
    client.post("/api/v1/auth/logout")
    login(client, "admin@shatouflow.ir")
    ceo = client.patch(f"/api/v1/follow-ups/{fid}", json={"remaining": "تماس مدیرعامل."})
    assert ceo.status_code == 200, ceo.text
    ceo_follow = client.post("/api/v1/follow-ups", json={
        "customer_id": doctor_id,
        "happened": "بازدید مدیرعامل.",
        "remaining": "گزارش.",
        "due_at": "2032-02-01T10:00:00+03:30",
        "create_task": False,
    })
    assert ceo_follow.status_code == 200, ceo_follow.text
    listed = client.get("/api/v1/follow-ups?scope=all")
    row = next(item for item in listed.json() if item["customer_id"] == doctor_id)
    assert row["last_follower_name"] == "ساره شکاری"
    client.post("/api/v1/auth/logout")
    login(client, "user@shatouflow.ir")
    denied = client.patch(f"/api/v1/follow-ups/{ceo_follow.json()['id']}", json={"remaining": "دستکاری"})
    assert denied.status_code == 403
    denied_delete = client.delete(f"/api/v1/follow-ups/{ceo_follow.json()['id']}")
    assert denied_delete.status_code == 403


def test_same_day_task_and_followup_reminders_are_sent_once(client):
    from app.db import SessionLocal
    from app.services.jobs import same_day_reminders
    from app.timeutil import tehran_now

    login(client, "user@shatouflow.ir")
    task = client.post("/api/v1/entities/Task/create", json={"args": {"data": {"title": "کار امروز خودم"}}})
    assert task.status_code == 200, task.text
    created = client.post("/api/v1/customers", json={
        "name": "دکتر موعد امروز",
        "kind": "doctor",
        "phone": "09126667788",
        "city": "قم",
    })
    assert created.status_code == 200, created.text
    due = tehran_now().replace(minute=0, second=0, microsecond=0).isoformat()
    follow = client.post("/api/v1/follow-ups", json={
        "customer_id": created.json()["id"],
        "happened": "یادآوری امروز.",
        "remaining": "تماس عصر.",
        "due_at": due,
        "create_task": False,
    })
    assert follow.status_code == 200, follow.text
    notes = client.post("/api/v1/entities/Notification/filter", json={"args": {"query": {"user_id": client.user_id}, "limit": 50}})
    assert notes.status_code == 200, notes.text
    titles = [n.get("title") for n in notes.json()]
    assert "وظیفه امروز" in titles
    assert "موعد پیگیری امروز" in titles
    messages = [n.get("message") or "" for n in notes.json()]
    assert any("کار امروز خودم" in m for m in messages)
    assert any("دکتر موعد امروز" in m for m in messages)
    db = SessionLocal()
    try:
        assert same_day_reminders(db) == 0
        db.commit()
    finally:
        db.close()


def test_deadline_and_delay_notifications_are_sent_once(client):
    from datetime import timedelta
    from app.db import SessionLocal
    from app.services.jobs import auto_mark_delayed, deadline_notifications
    from app.timeutil import utcnow

    login(client, "user@shatouflow.ir")
    soon = (utcnow() + timedelta(hours=3)).isoformat()
    past = (utcnow() - timedelta(hours=5)).isoformat()
    near = client.post("/api/v1/entities/Task/create", json={"args": {"data": {"title": "مهلت نزدیک", "deadline": soon}}})
    late = client.post("/api/v1/entities/Task/create", json={"args": {"data": {"title": "مهلت گذشته", "deadline": past}}})
    assert near.status_code == 200, near.text
    assert late.status_code == 200, late.text
    db = SessionLocal()
    try:
        deadline_notifications(db)
        auto_mark_delayed(db)
        db.commit()
        assert deadline_notifications(db) == 0
        assert auto_mark_delayed(db) == 0
        db.commit()
    finally:
        db.close()
    notes = client.post("/api/v1/entities/Notification/filter", json={"args": {"query": {"user_id": client.user_id}, "limit": 50}})
    assert notes.status_code == 200, notes.text
    titles = [n.get("title") for n in notes.json()]
    assert titles.count("نزدیک شدن مهلت") == 1
    assert titles.count("وظیفه با تأخیر") == 1


def test_crm_catalog_and_validation(client):
    login(client, "admin@shatouflow.ir")
    catalog = client.get("/api/v1/crm/catalog")
    assert catalog.status_code == 200
    brands = catalog.json()["brands"]
    assert brands[0]["id"] == "shatou"
    missing = client.post("/api/v1/customers", json={"name": "دکتر بدون شماره", "kind": "doctor"})
    assert missing.status_code == 400


def test_any_user_can_save_complete_order_lines(client):
    login(client, "admin@shatouflow.ir")
    clinic = client.post("/api/v1/customers", json={
        "name": "کلینیک ثبت دقیق",
        "kind": "clinic",
        "phone": "02188001122",
        "city": "تهران",
    })
    assert clinic.status_code == 200, clinic.text
    client.post("/api/v1/auth/logout")
    login(client, "user@shatouflow.ir")
    order = client.post("/api/v1/orders", json={
        "customer_id": clinic.json()["id"],
        "status": "confirmed",
        "notes": "تحویل با فاکتور رسمی\nپیگیری موجودی اباتمنت",
        "lines": [
            {"product_id": "aiser_tytan", "quantity": "۲", "unit_price": "۱۵۰۰۰۰۰۰"},
            {"product_id": "shatou_demo", "title": "دمو شاتو", "quantity": 1, "unit_price": 0},
            {"title": "قطعه خارج از کاتالوگ", "brand_id": "aiser", "quantity": "3", "unit_price": "1000"},
        ],
    })
    assert order.status_code == 200, order.text
    body = order.json()
    assert body["notes"] == "تحویل با فاکتور رسمی\nپیگیری موجودی اباتمنت"
    assert body["amount"] == 30003000
    assert len(body["lines"]) == 3
    assert body["lines"][0]["product_id"] == "aiser_tytan"
    assert body["lines"][0]["quantity"] == 2
    assert body["lines"][0]["unit_price"] == 15000000
    assert body["lines"][1]["product_id"] == "shatou_demo"
    assert body["lines"][2]["title"] == "قطعه خارج از کاتالوگ"
    listed = client.get("/api/v1/orders")
    assert listed.status_code == 200
    assert any(row["id"] == body["id"] and len(row["lines"]) == 3 for row in listed.json())


def test_daily_follow_report_and_excel_for_user_and_manager(client):
    from io import BytesIO

    from openpyxl import load_workbook

    from app.timeutil import tehran_today

    login(client, "user@shatouflow.ir")
    created = client.post("/api/v1/customers", json={
        "name": "دکتر گزارش روزانه",
        "kind": "doctor",
        "phone": "09127778899",
        "city": "کرج",
    })
    assert created.status_code == 200, created.text
    follow = client.post("/api/v1/follow-ups", json={
        "customer_id": created.json()["id"],
        "channel": "call",
        "happened": "با منشی صحبت شد و کاتالوگ درخواست کردند.",
        "remaining": "ارسال کاتالوگ AISER تا فردا.",
        "due_at": "2032-01-01T09:00:00+03:30",
    })
    assert follow.status_code == 200, follow.text
    today = tehran_today()
    mine = client.get(f"/api/v1/follow-ups/daily-report?date={today}")
    assert mine.status_code == 200, mine.text
    payload = mine.json()
    assert payload["date"] == today
    assert "۱۴" in payload["date_fa"]
    names = [item.get("customer_name") for item in payload["items"]]
    assert "دکتر گزارش روزانه" in names
    assert payload["day_board"] == []
    assert payload["items"][0]["owner_name"] == "محدثه مرادی"

    other = client.get(f"/api/v1/follow-ups/daily-report?date={today}&subject_id={client.admin_id}")
    assert other.status_code == 200, other.text
    assert other.json()["subject_id"] == client.user_id

    xlsx = client.get(f"/api/v1/follow-ups/export.xlsx?date={today}")
    assert xlsx.status_code == 200, xlsx.text
    assert xlsx.content[:2] == b"PK"
    assert "attachment" in xlsx.headers.get("content-disposition", "").lower()
    book = load_workbook(BytesIO(xlsx.content))
    assert "پیگیری‌های روزانه" in book.sheetnames
    sheet = book["پیگیری‌های روزانه"]
    assert sheet.sheet_view.rightToLeft is True
    assert sheet["A3"].value == "ردیف"
    assert sheet["A3"].font.name == "Vazirmatn"
    values = [cell.value for row in sheet.iter_rows(min_row=4, max_row=sheet.max_row) for cell in row]
    assert any(value == "دکتر گزارش روزانه" for value in values)
    assert any(isinstance(value, str) and "کاتالوگ" in value for value in values)

    client.post("/api/v1/auth/logout")
    login(client, "admin@shatouflow.ir")
    team = client.get(f"/api/v1/follow-ups/daily-report?date={today}")
    assert team.status_code == 200, team.text
    board = team.json()["day_board"]
    assert board
    match = next(row for row in board if row["customer_name"] == "دکتر گزارش روزانه")
    assert match["owner_name"] == "محدثه مرادی"
    assert match["last_follower_name"] == "محدثه مرادی"
    assert "کاتالوگ" in (match["last_result"] or "")

    admin_xlsx = client.get(f"/api/v1/follow-ups/export.xlsx?date={today}")
    assert admin_xlsx.status_code == 200
    admin_book = load_workbook(BytesIO(admin_xlsx.content))
    assert "نمای روز مدیر" in admin_book.sheetnames
    board_sheet = admin_book["نمای روز مدیر"]
    assert board_sheet.sheet_view.rightToLeft is True
    assert board_sheet["E3"].value == "مسئول پرونده"
    assert board_sheet["F3"].value == "آخرین پیگیر"
    assert board_sheet["H3"].value == "نتیجه آخرین پیگیر"
