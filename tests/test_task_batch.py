"""Batch task splitting. Clock is 19 Mehr 1405 (11 Oct 2026). No OpenAI calls."""

from datetime import date

from app.services.task_batch import (
    apply_revision,
    jalali_to_gregorian,
    parse_assignments,
    parse_confirm,
    people_index,
    present_tasks,
    speech_summary,
)
from app.timeutil import gregorian_to_jalali

TODAY = date(2026, 10, 11)
ROSTER = people_index([
    {"id": "sara", "name": "سارا احمدی", "department": "Sales"},
    {"id": "reza1", "name": "رضا محمدی", "department": "Sales"},
    {"id": "reza2", "name": "رضا کریمی", "department": "Support"},
    {"id": "maryam", "name": "مریم نوری", "department": "Commerce"},
    {"id": "ali", "name": "علی رضایی", "department": "Marketing"},
])
CUSTOMERS = [{"id": "c1", "name": "دکتر احمدی"}]


def _rows(text, roster=None):
    parsed = parse_assignments(text, roster or ROSTER, CUSTOMERS, TODAY)
    return present_tasks(parsed, roster or ROSTER, TODAY)


def test_title_phrase_is_the_task_not_the_word_title():
    rows = _rows("یک وظیفه با عنوان گزارش فروش و پیگیری پرداخت برای سارا و مریم ایجاد کن")
    assert len(rows) == 2
    assert {row["title"] for row in rows} == {"گزارش فروش و پیگیری پرداخت"}
    assert all(not row["title"].startswith("عنوان") for row in rows)
    assert {row["assignee_name"] for row in rows} == {"سارا احمدی", "مریم نوری"}


def test_three_people_get_three_different_tasks():
    rows = _rows("به سارا گزارش فروش را بده و به رضا محمدی پیگیری پرداخت را بده و به مریم آپدیت قیمت را بده")
    assert [(row["assignee_name"], row["title"]) for row in rows] == [
        ("سارا احمدی", "گزارش فروش"),
        ("رضا محمدی", "پیگیری پرداخت"),
        ("مریم نوری", "آپدیت قیمت"),
    ]


def test_fixed_clock_is_19_mehr():
    assert gregorian_to_jalali(2026, 10, 11) == (1405, 7, 19)
    assert jalali_to_gregorian(1405, 7, 19) == TODAY
    assert TODAY.weekday() == 6  # Sunday


def test_sample_sentence_is_three_tasks():
    rows = _rows("به سارا گزارش فروش هفتگی رو بده تا پنجشنبه، به رضا پیگیری دکتر احمدی با اولویت بالا، و به مریم آپدیت لیست قیمت آیزر تا آخر هفته")
    assert [row["title"] for row in rows] == [
        "گزارش فروش هفتگی",
        "پیگیری دکتر احمدی",
        "آپدیت لیست قیمت آیزر",
    ]
    assert rows[0]["due_iso"] == "2026-10-15"
    assert "پنجشنبه" in rows[0]["due_label"]
    assert rows[0]["priority"] == "Medium"
    assert rows[1]["priority"] == "High"
    assert rows[1]["customer_name"] == "دکتر احمدی"
    assert rows[1]["status"] == "ambiguous"
    assert rows[2]["brand_id"] == "aiser"
    assert rows[2]["due_iso"] == "2026-10-16"
    assert "ثبت کردم" not in speech_summary(rows)


def test_one_task_for_several_people():
    rows = _rows("به سارا و مریم و علی گزارش فروش را بده")
    assert len(rows) == 3
    assert {row["title"] for row in rows} == {"گزارش فروش"}
    assert {row["assignee_name"] for row in rows} == {"سارا احمدی", "مریم نوری", "علی رضایی"}


SENTENCES = [
    ("به سارا تماس با کلینیک رو بده و به مریم کاتالوگ آیزر را بفرست", 2),
    ("برای رضا پیگیری پرداخت تا فردا، برای علی جلسه معرفی شاتو", 2),
    ("به سارا بگو گزارش رو بده همچنین به مریم بگو قیمت را بفرست", 2),
    ("به سارا یه کار بده: ارسال کاتالوگ و به رضا پیگیری فوری", 2),
    ("به علی آپدیت سایت تا پس‌فردا و به سارا تماس با مشتری", 2),
    ("به مریم و سارا یک کار بده دعوت به جلسه", 2),
    ("به سارا گزارش بده، به رضا پیگیری بده، به مریم قیمت بده", 3),
    ("به سارا الف را بده و به رضا ب را بده و به علی پ را بده و به مریم ت را بده", 4),
    ("به سارا ۱ را بده، به رضا ۲ را بده، به مریم ۳ را بده، به علی ۴ را بده، به سارا ۵ را بده", 5),
    ("به رضا کریمی فقط پیگیری دکتر احمدی تا ۲۵ مهر", 1),
    ("به سارا بگو استوری را امروز حتما بساز", 1),
    ("یه کار برای سارا: تماس فردا", 1),
    ("به مریم لیست قیمت فلوتکنو را بده تا جمعه", 1),
    ("به علی و سارا کاتالوگ استئو را بده", 2),
    ("به سارا گزارش هفتگی هم به رضا پیگیری پزشک", 2),
    ("به پارساب چیزی بده", 1),
    ("به سارا گزارش بده و به رضا هم پیگیری بده", 2),
    ("برای مریم آپدیت قیمت آیزر تا پنجشنبه و برای علی دمو شاتو", 2),
    ("به سارا بگو الف، به رضا بگو ب، به مریم بگو پ", 3),
    ("به علی تماس فوری تا شنبه و به سارا گزارش تا یکشنبه", 2),
    ("به مریم بررسی انبار را بده تا ۱۲ مهر", 1),
    ("به سارا و رضا و مریم و علی چهار کار یکسان: حضور در جلسه", 4),
    ("به رضا محمدی پیگیری را بده با اولویت کم", 1),
    ("به سارا چیزی بده تا ۱۴۰۵/۰۷/۲۵", 1),
    ("به مریم بگو قیمت، همچنین به علی بگو جلسه، و به سارا بگو گزارش", 3),
    ("به سارا ارسال کاتالوگ به کلینیک تا پنجشنبه", 1),
    ("برای علی وظیفه جدید: تماس با دکتر احمدی", 1),
    ("به مریم بگو لیست را بفرست و به سارا بگو گزارش را بفرست", 2),
    ("به رضا کریمی و سارا پیگیری مشترک را بده", 2),
    ("به علی معرفی فلوتکنو را بده تا آخر هفته", 1),
]


def test_thirty_sentences_split_without_model():
    assert len(SENTENCES) >= 30
    for text, count in SENTENCES:
        parsed = parse_assignments(text, ROSTER, CUSTOMERS, TODAY)
        assert len(parsed["tasks"]) == count, text
        assert len(parsed["tasks"]) <= 20


def test_unknown_and_revision_and_partial_confirm():
    rows = _rows("به بهرام گزارش را بده و به سارا تماس را بده", people_index([
        {"id": "sara", "name": "سارا احمدی"},
    ]))
    assert rows[0]["status"] == "missing"
    assert rows[1]["assignee_name"] == "سارا احمدی"
    edited = apply_revision(rows, "اولویت سارا رو بالا کن", ROSTER, TODAY)
    assert edited[1]["priority"] == "High"
    edited = apply_revision(edited, "دومی رو حذف کن", ROSTER, TODAY)
    assert len(edited) == 1
    added = apply_revision(edited, "یکی هم برای علی اضافه کن تماس", ROSTER, TODAY)
    assert added[-1]["assignee_name"] == "علی رضایی"
    assert parse_confirm("بله", 3) == [0, 1, 2]
    assert parse_confirm("نه", 3) == []
    assert parse_confirm("فقط اولی و سومی", 3) == [0, 2]
    assert parse_confirm("شاید", 3) is None


def test_cap_is_twenty():
    text = " و ".join(f"به سارا کار شماره {i} را بده" for i in range(24))
    parsed = parse_assignments(text, ROSTER, CUSTOMERS, TODAY)
    assert len(parsed["tasks"]) == 20
    assert parsed["warnings"]
