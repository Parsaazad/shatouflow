"""Product interest catalog for clinic/doctor CRM. SHATOU first."""

from __future__ import annotations

BRANDS = [
    {
        "id": "shatou",
        "name": "SHATOU",
        "name_fa": "شاتو",
        "groups": [
            {
                "id": "shatou_services",
                "title": "دستیار و خدمات",
                "items": [
                    {"id": "shatou_clinic", "label": "Shatou Clinic — دستیار هوشمند مدیریت کلینیک", "featured": True},
                    {"id": "shatou_demo", "label": "درخواست دمو Shatou"},
                    {"id": "shatou_intro_meeting", "label": "درخواست جلسه معرفی"},
                    {"id": "shatou_pricing", "label": "درخواست قیمت / پلن"},
                    {"id": "shatou_setup", "label": "درخواست راه‌اندازی برای کلینیک"},
                    {"id": "shatou_other", "label": "سایر", "other": True},
                ],
            }
        ],
    },
    {
        "id": "aiser",
        "name": "AISER",
        "name_fa": "آیسر",
        "groups": [
            {
                "id": "aiser_implants",
                "title": "ایمپلنت‌ها",
                "items": [
                    {"id": "aiser_tytan", "label": "AISER Tytan Implant"},
                    {"id": "aiser_themys", "label": "AISER Themys Implant"},
                    {"id": "aiser_ceos_zygomatic", "label": "AISER CEOS Zygomatic Implant"},
                ],
            },
            {
                "id": "aiser_abutment",
                "title": "اباتمنت و پروتزی",
                "items": [
                    {"id": "aiser_healing_abutment", "label": "AISER Healing Abutment"},
                    {"id": "aiser_mua", "label": "AISER Multi-Unit Abutment (MUA)"},
                    {"id": "aiser_ti_base", "label": "AISER Ti Base"},
                    {"id": "aiser_mua_ti_base", "label": "AISER MUA Ti Base"},
                    {"id": "aiser_mua_healing_cap", "label": "AISER MUA Healing Cap"},
                    {"id": "aiser_esthetic_incisive", "label": "AISER Esthetic Abutment – Incisive"},
                    {"id": "aiser_esthetic_molar", "label": "AISER Esthetic Abutment – Molar"},
                    {"id": "aiser_pre_milled", "label": "AISER Pre-Milled Abutment"},
                    {"id": "aiser_ball_attachment", "label": "AISER Ball Attachment"},
                    {"id": "aiser_flat_attachment", "label": "AISER Flat Attachment"},
                ],
            },
            {
                "id": "aiser_lab",
                "title": "قالب‌گیری، اسکن و لابراتوار",
                "items": [
                    {"id": "aiser_implant_analog", "label": "AISER Implant Analog"},
                    {"id": "aiser_mua_analog", "label": "AISER MUA Analog"},
                    {"id": "aiser_scan_body_implant", "label": "AISER Scan Body Implant"},
                    {"id": "aiser_scan_body_mua", "label": "AISER Scan Body MUA"},
                    {"id": "aiser_transfer_open_tray", "label": "AISER Transfer Open Tray"},
                    {"id": "aiser_dental_lab", "label": "AISER Dental Lab Components"},
                    {"id": "aiser_conical_screws", "label": "AISER Conical Link System Screws"},
                ],
            },
            {
                "id": "aiser_kits",
                "title": "کیت و ابزار جراحی",
                "items": [
                    {"id": "aiser_surgical_kit", "label": "AISER Surgical Kit"},
                    {"id": "aiser_prosthetic_kit", "label": "AISER Prosthetic Kit"},
                    {"id": "aiser_zygomatic_kit", "label": "AISER Zygomatic Surgical Kit"},
                    {"id": "aiser_long_drills", "label": "AISER Long Drills 18/25"},
                ],
            },
            {
                "id": "aiser_sales",
                "title": "پیگیری فروش AISER",
                "items": [
                    {"id": "aiser_catalog", "label": "درخواست کاتالوگ"},
                    {"id": "aiser_price_list", "label": "درخواست لیست قیمت"},
                    {"id": "aiser_demo", "label": "درخواست دمو / معرفی محصول"},
                    {"id": "aiser_tech_consult", "label": "درخواست مشاوره فنی"},
                    {"id": "aiser_meeting", "label": "درخواست جلسه"},
                    {"id": "aiser_other", "label": "سایر", "other": True},
                ],
            },
        ],
    },
    {
        "id": "ossteo",
        "name": "OSSTEO BIONICS",
        "name_fa": "اوستیو بایونیکس",
        "groups": [
            {
                "id": "ossteo_implants",
                "title": "ایمپلنت‌ها",
                "items": [
                    {"id": "ossteo_mini_21", "label": "SB Fixture Mini 2.1 Hex"},
                    {"id": "ossteo_regular_25", "label": "SB Fixture Regular 2.5 Hex"},
                    {"id": "ossteo_wide_25", "label": "SB Fixture Wide 2.5 Hex"},
                ],
            },
            {
                "id": "ossteo_abutment",
                "title": "اباتمنت و پروتزی",
                "items": [
                    {"id": "ossteo_healing_mini", "label": "SB Healing Abutment – Mini"},
                    {"id": "ossteo_healing_regular", "label": "SB Healing Abutment – Regular"},
                    {"id": "ossteo_gbr_healing", "label": "GBR Healing Abutment"},
                    {"id": "ossteo_locator", "label": "Locator Abutment SB/ST"},
                    {"id": "ossteo_pre_milled", "label": "Pre-Milled Abutment"},
                    {"id": "ossteo_transfer_abutment", "label": "SB Transfer Abutment"},
                ],
            },
            {
                "id": "ossteo_lab",
                "title": "قالب‌گیری و لابراتوار",
                "items": [
                    {"id": "ossteo_transfer_impression", "label": "SB Transfer Impression Coping"},
                    {"id": "ossteo_pickup_impression", "label": "SB Pick-Up Impression Coping"},
                    {"id": "ossteo_lab_analog", "label": "Fixture Lab Analog"},
                ],
            },
            {
                "id": "ossteo_kits",
                "title": "کیت‌های جراحی",
                "items": [
                    {"id": "ossteo_standard_kit", "label": "Standard Surgical Kit – OSSK100"},
                    {"id": "ossteo_stopper_kit", "label": "Stopper Surgical Kit – OSTFSK100"},
                    {"id": "ossteo_simple_stopper", "label": "Simple Stopper Kit – OSSSK100"},
                    {"id": "ossteo_drilling_guide", "label": "Drilling Guide Kit – OSDGK100"},
                ],
            },
            {
                "id": "ossteo_sales",
                "title": "پیگیری فروش OSSTEO BIONICS",
                "items": [
                    {"id": "ossteo_catalog", "label": "درخواست کاتالوگ"},
                    {"id": "ossteo_price_list", "label": "درخواست لیست قیمت"},
                    {"id": "ossteo_demo", "label": "درخواست دمو / معرفی محصول"},
                    {"id": "ossteo_tech_consult", "label": "درخواست مشاوره فنی"},
                    {"id": "ossteo_meeting", "label": "درخواست جلسه"},
                    {"id": "ossteo_other", "label": "سایر", "other": True},
                ],
            },
        ],
    },
    {
        "id": "flotecno",
        "name": "FLOTECNO",
        "name_fa": "فلوتکنو",
        "groups": [
            {
                "id": "flotecno_digital",
                "title": "تجهیزات دیجیتال",
                "items": [
                    {"id": "flotecno_rapid3", "label": "FLOTECNO Rapid3 Intraoral Scanner", "featured": True},
                ],
            },
            {
                "id": "flotecno_sales",
                "title": "پیگیری فروش FLOTECNO",
                "items": [
                    {"id": "flotecno_scanner_demo", "label": "درخواست دمو اسکنر"},
                    {"id": "flotecno_onsite_test", "label": "درخواست تست حضوری"},
                    {"id": "flotecno_catalog", "label": "درخواست کاتالوگ"},
                    {"id": "flotecno_specs", "label": "درخواست مشخصات فنی"},
                    {"id": "flotecno_price_list", "label": "درخواست لیست قیمت"},
                    {"id": "flotecno_purchase_terms", "label": "درخواست شرایط خرید"},
                    {"id": "flotecno_meeting", "label": "درخواست جلسه"},
                    {"id": "flotecno_other", "label": "سایر", "other": True},
                ],
            },
        ],
    },
]

GENERAL_INTERESTS = [
    {"id": "interest_shatou", "label": "Shatou"},
    {"id": "interest_aiser", "label": "AISER"},
    {"id": "interest_ossteo", "label": "OSSTEO BIONICS"},
    {"id": "interest_flotecno", "label": "FLOTECNO"},
    {"id": "multi_brand", "label": "علاقه‌مند به چند برند"},
    {"id": "needs_sales_followup", "label": "نیاز به پیگیری فروش"},
    {"id": "ready_quote", "label": "آماده دریافت پیشنهاد قیمت"},
    {"id": "ready_meeting", "label": "آماده جلسه / دمو"},
    {"id": "reviewing", "label": "فعلاً در مرحله بررسی"},
    {"id": "follow_later", "label": "پیگیری در آینده"},
]

KIND_LABELS = {"clinic": "کلینیک", "doctor": "پزشک"}
STATUS_LABELS = {"active": "در حال پیگیری", "lead": "سرنخ", "inactive": "آرشیو"}
CHANNEL_LABELS = {
    "call": "تماس تلفنی",
    "visit": "بازدید حضوری",
    "whatsapp": "پیام‌رسان",
    "meeting": "جلسه",
    "other": "سایر",
}

_PRODUCT_INDEX: dict[str, dict] = {}
_BRAND_INDEX: dict[str, dict] = {b["id"]: b for b in BRANDS}
for _brand in BRANDS:
    for _group in _brand["groups"]:
        for _item in _group["items"]:
            _PRODUCT_INDEX[_item["id"]] = {**_item, "brand_id": _brand["id"], "group_id": _group["id"]}


def catalog_payload() -> dict:
    return {"brands": BRANDS, "general_interests": GENERAL_INTERESTS}


def product_meta(pid: str) -> dict | None:
    return _PRODUCT_INDEX.get(pid)


def product_label(pid: str) -> str:
    item = _PRODUCT_INDEX.get(pid)
    return item["label"] if item else pid


def brand_label(bid: str) -> str:
    brand = _BRAND_INDEX.get(bid)
    if not brand:
        return bid
    return f"{brand['name']} — {brand['name_fa']}"


def valid_product_ids() -> set[str]:
    return set(_PRODUCT_INDEX)


def valid_brand_ids() -> set[str]:
    return set(_BRAND_INDEX)


def valid_interest_ids() -> set[str]:
    return {item["id"] for item in GENERAL_INTERESTS}


def sanitize_interests(body: dict) -> tuple[list[str], list[str], dict, list[str]]:
    brands = [b for b in (body.get("brands") or []) if b in valid_brand_ids()]
    products = [p for p in (body.get("products") or []) if p in valid_product_ids()]
    others_in = body.get("brand_other") or {}
    brand_other = {}
    if isinstance(others_in, dict):
        for brand_id, text in others_in.items():
            if brand_id in valid_brand_ids() and str(text).strip():
                brand_other[brand_id] = str(text).strip()[:400]
    interests = [i for i in (body.get("general_interests") or []) if i in valid_interest_ids()]
    implied = {(_PRODUCT_INDEX[p]["brand_id"]) for p in products}
    for bid in implied:
        if bid not in brands:
            brands.append(bid)
    return brands, products, brand_other, interests


def describe_interests(brands: list, products: list, brand_other: dict, interests: list) -> list[str]:
    labels = [brand_label(b) for b in brands or []]
    labels.extend(product_label(p) for p in products or [])
    for bid, text in (brand_other or {}).items():
        labels.append(f"سایر {brand_label(bid)}: {text}")
    interest_map = {i["id"]: i["label"] for i in GENERAL_INTERESTS}
    labels.extend(interest_map[i] for i in interests or [] if i in interest_map)
    return labels
