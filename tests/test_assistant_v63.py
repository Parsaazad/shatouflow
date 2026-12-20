from app.services import assistant_nlu as nlu


def test_structure_parses_sections():
    txt = "**پیگیری‌ها و تماس‌ها — همهٔ تیم — ۱۴۰۵/۰۷/۲۲**\nجمع: ۳ مورد از ۲ نفر\n\n**الف** (۲)\n- یک\n- دو\n\n**ب** (۱)\n- سه"
    r = nlu.structure(txt)
    assert r["title"] == "پیگیری‌ها و تماس‌ها — همهٔ تیم"
    assert r["period"] == "۱۴۰۵/۰۷/۲۲"
    assert r["summary"].startswith("جمع")
    assert [s["count"] for s in r["sections"]] == [2, 1]


def test_report_to_text_roundtrip():
    rep = {"title": "رتبه", "period": "x", "summary": "خلاصه", "notes": [],
           "sections": [{"title": "جدول", "count": 1, "columns": ["رتبه", "نام"], "rows": [["۱", "الف"]]}]}
    t = nlu.report_to_text(rep)
    assert "**رتبه**" in t and "نام: الف" in t


def test_schema_has_ranking():
    props = nlu.TOOL["function"]["parameters"]["properties"]["intents"]["items"]
    assert "team_ranking" in props["properties"]["type"]["enum"]
    assert set(props["required"]) == set(props["properties"])
    assert nlu.VERSION.startswith("assistant-v6.")


def test_persian_sort():
    names = ["دلارام", "پارسا", "گلناز", "کاوه", "آنا", "بهرام"]
    assert sorted(names, key=nlu._fa_key) == ["آنا", "بهرام", "پارسا", "دلارام", "کاوه", "گلناز"]
