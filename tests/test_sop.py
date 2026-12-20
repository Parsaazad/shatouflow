from tests.conftest import login


def test_full_admin_writes_sop_and_user_only_reads_own(client):
    admin = login(client, "admin@shatouflow.ir")
    user = login(client, "user@shatouflow.ir")

    forbidden = client.put(f"/api/v1/sop/{admin['id']}", json={"overview": "نه"})
    assert forbidden.status_code == 403

    login(client, "admin@shatouflow.ir")
    saved = client.put(f"/api/v1/sop/{user['id']}", json={
        "overview": "پاسخ‌گویی دقیق به پزشک و کلینیک.",
        "items": [
            {"title": "تماس اول", "detail": "معرفی محصول و شنیدن نیاز.", "score": 18},
            {"title": "پیگیری", "detail": "ثبت نتیجه در پرونده.", "score": 16},
        ],
    })
    assert saved.status_code == 200, saved.text
    body = saved.json()["sop"]
    assert body["average_score"] == 17
    assert body["items"][0]["title"] == "تماس اول"

    login(client, "user@shatouflow.ir")
    mine = client.get("/api/v1/sop")
    assert mine.status_code == 200
    assert mine.json()["can_edit"] is False
    assert mine.json()["sop"]["items"][1]["score"] == 16
    others = client.get(f"/api/v1/sop/{admin['id']}")
    assert others.status_code == 403
