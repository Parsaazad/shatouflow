"""Local split of one manager sentence into separate tasks. No model calls."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta

from ..timeutil import TEHRAN, fa_jalali_date, fa_num, gregorian_to_jalali
from .voice_commands import norm, resolve_person

BATCH_MAX = 20
PRI_FA = {"Low": "کم", "Medium": "متوسط", "High": "بالا", "Urgent": "فوری", "Critical": "بحرانی"}
WEEKDAYS = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه"]
# Python weekday(): Monday 0 … Sunday 6. شنبه is Saturday.
PY_WEEKDAY = {"دوشنبه": 0, "سهشنبه": 1, "چهارشنبه": 2, "پنجشنبه": 3, "جمعه": 4, "شنبه": 5, "یکشنبه": 6}
JALALI_MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]
BRANDS = (
    ("shatou", "شاتو", r"shatou|شاتو|شتو|شاتوو"),
    ("aiser", "آیزر", r"aiser|آیسر|ایسر|آیزر|ایزر"),
    ("ossteo", "استئو بایونیکس", r"ossteo|osteo|bionic|استئو|استیو|بایونیکس|بایونیک"),
    ("flotecno", "فلوتکنو", r"flotecno|فلوتکنو|فلو\s*تکنو"),
)
YES = {"بله", "آره", "آری", "باشه", "تایید", "تأیید", "اوکی", "ثبت کن", "بله ثبت کن"}
NO = {"نه", "خیر", "لغو", "بیخیال", "بی خیال", "ولش کن", "نکن", "ثبت نکن"}
ORDINALS = {
    "اول": 0, "اولی": 0, "یکم": 0, "۱": 0, "1": 0,
    "دوم": 1, "دومی": 1, "۲": 1, "2": 1,
    "سوم": 2, "سومی": 2, "۳": 2, "3": 2,
    "چهارم": 3, "چهارمی": 3, "۴": 3, "4": 3,
    "پنجم": 4, "پنجمی": 4, "۵": 4, "5": 4,
    "ششم": 5, "ششمی": 5, "۷": 6, "هفتم": 6, "هفتمی": 6,
    "هشتم": 7, "هشتمی": 7, "نهم": 8, "نهمی": 8, "دهم": 9, "دهمی": 9,
}
ORDINALS["ششم"] = 5
ORDINALS["ششمی"] = 5
SKIP_NAME = {
    "گزارش", "پیگیری", "آپدیت", "اپدیت", "ارسال", "تماس", "بروزرسانی", "بهروزرسانی",
    "یه", "یک", "کار", "وظیفه", "تسک", "که", "رو", "را", "این", "اون", "همین",
}


def people_index(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows:
        name = row.get("name") or row.get("full_name") or ""
        n = norm(name)
        out.append({
            "id": row.get("id") or "",
            "name": name,
            "department": row.get("department") or "",
            "active": row.get("active", True),
            "manager_id": row.get("manager_id") or "",
            "_n": n,
            "_tokens": n.split(),
        })
    return out


def _light(text: str) -> str:
    value = str(text or "").replace("ي", "ی").replace("ك", "ک")
    value = value.translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    return re.sub(r"\s+", " ", value).strip()


def jalali_to_gregorian(jy: int, jm: int, jd: int) -> date:
    jy += 1595
    days = -355668 + (365 * jy) + ((jy // 33) * 8) + (((jy % 33) + 3) // 4) + jd + (186 if jm > 7 else (jm - 1) * 31)
    if jm > 7:
        days += (jm - 7) * 30
    gy = 400 * (days // 146097)
    days %= 146097
    if days > 36524:
        days -= 1
        gy += 100 * (days // 36524)
        days %= 36524
        if days >= 365:
            days += 1
    gy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        gy += (days - 1) // 365
        days = (days - 1) % 365
    gd = days + 1
    leap = gy % 4 == 0 and (gy % 100 != 0 or gy % 400 == 0)
    months = [0, 31, 29 if leap else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
    gm = 1
    while gm < 13 and gd > months[gm]:
        gd -= months[gm]
        gm += 1
    return date(gy, gm, gd)


def _next_weekday(today: date, target: int) -> date:
    delta = (target - today.weekday()) % 7
    return today + timedelta(days=delta)


def _due_from_phrase(phrase: str, today: date) -> date | None:
    n = norm(phrase)
    if "پس فردا" in n or "پسفردا" in n:
        return today + timedelta(days=2)
    if "فردا" in n:
        return today + timedelta(days=1)
    if "آخر هفته" in n or "اخر هفته" in n or "آخرهفته" in n:
        return _next_weekday(today, PY_WEEKDAY["جمعه"])
    for name, idx in sorted(PY_WEEKDAY.items(), key=lambda item: -len(item[0])):
        if name in n.replace(" ", "").replace("‌", "") or name in n:
            return _next_weekday(today, idx)
    months = "|".join(norm(m) for m in JALALI_MONTHS)
    found = re.search(rf"(\d{{1,2}})\s*(?:ام)?\s*({months})", n)
    if not found:
        return None
    month = [norm(m) for m in JALALI_MONTHS].index(found.group(2)) + 1
    jy = gregorian_to_jalali(today.year, today.month, today.day)[0]
    try:
        day = jalali_to_gregorian(jy, month, int(found.group(1)))
    except ValueError:
        return None
    if day < today:
        try:
            day = jalali_to_gregorian(jy + 1, month, int(found.group(1)))
        except ValueError:
            return None
    return day


def _strip_meta(title: str, today: date) -> tuple[str, str, date | None]:
    priority = "Medium"
    due = None
    text = title
    pri = re.search(r"(?:با\s+)?اولویت(?:ش|ش را| را)?\s*(بالا|فوری|کم|بحرانی|متوسط)", norm(text))
    if pri:
        priority = {"بالا": "High", "فوری": "Urgent", "کم": "Low", "بحرانی": "Critical", "متوسط": "Medium"}[pri.group(1)]
        text = re.sub(r"(?:با\s+)?اولویت(?:ش|ش را| را)?\s*(?:بالا|فوری|کم|بحرانی|متوسط)", " ", text)
    if re.search(r"(?<!\S)فوری(?!\S)", norm(text)) and priority == "Medium":
        priority = "Urgent"
        text = re.sub(r"(?<!\S)فوری(?!\S)", " ", text)
    loose = re.search(r"(?:^|\s)(?:تا\s+)?(پس\s*فردا|پس‌فردا|فردا|امروز|آخر\s*هفته|اخر\s*هفته|(?:روز\s+)?(?:شنبه|یکشنبه|دوشنبه|سه\s*‌?\s*شنبه|چهارشنبه|پنج\s*‌?\s*شنبه|جمعه)(?:\s+(?:بعد|آینده))?|\d{1,2}\s*(?:ام\s*)?(?:فروردین|اردیبهشت|خرداد|تیر|مرداد|شهریور|مهر|آبان|آذر|دی|بهمن|اسفند))(?=\s|$)", text)
    if loose and not re.search(r"\s+تا\s+.+$", text[loose.end():]):
        phrase = loose.group(1)
        if norm(phrase) == "امروز":
            due = today
        else:
            due = _due_from_phrase(phrase, today)
        if due:
            text = (text[:loose.start()] + " " + text[loose.end():]).strip()
    due_match = None if due else re.search(r"\s+تا\s+(.+)$", text)
    if due_match:
        due = _due_from_phrase(due_match.group(1), today)
        if due:
            text = text[:due_match.start()]
    text = re.sub(r"\s+(?:رو|را)\s+بده(?:ید|ن)?$", "", text.strip())
    text = re.sub(r"\s+بده(?:ید)?$", "", text.strip())
    text = re.sub(r"^(?:با\s+)?عنوان\s+", "", text.strip())
    text = re.sub(r"\s+", " ", text).strip(" :،.-")
    from .voice_commands import _polish_order
    return _polish_order(text), priority, due


def _brand(text: str) -> tuple[str, str]:
    n = norm(text)
    for ident, label, pattern in BRANDS:
        if re.search(pattern, n):
            return ident, label
    return "", ""


def _customer(title: str, customers: list[dict]) -> str:
    n = norm(title)
    best = ""
    for row in customers:
        name = norm(row.get("name") or "")
        if name and name in n and len(name) > len(best):
            best = row.get("name") or ""
        elif name:
            tokens = [tok for tok in name.split() if tok not in {"دکتر", "کلینیک"} and len(tok) >= 3]
            if tokens and all(tok in n.split() for tok in tokens):
                best = row.get("name") or best
    return best


def _clauses(text: str) -> list[str]:
    light = _light(text)
    matches = list(re.finditer(
        r"(?:به|برای)\s+.+?(?=(?:\s*[،,؛]\s*|\s+و\s+|\s+همچنین\s+|\s+هم\s+)(?:به|برای)\s+|$)",
        light,
    ))
    return [match.group(0).strip(" ،,؛") for match in matches]


def _peel(rest: str, roster: list[dict]) -> tuple[list[dict], str]:
    tokens = rest.split()
    people = []
    i = 0
    while i < len(tokens):
        if tokens[i] in {"و", "هم", "،"}:
            i += 1
            continue
        matched = []
        step = 1
        if i + 1 < len(tokens) and tokens[i + 1] not in SKIP_NAME | {"و", "هم", "رو", "را"}:
            pair = resolve_person(f"{tokens[i]} {tokens[i + 1]}", roster)
            if pair:
                matched = pair
                step = 2
        if not matched and tokens[i] not in SKIP_NAME:
            matched = resolve_person(tokens[i], roster)
        if not matched:
            break
        people.append({"spoken": " ".join(tokens[i:i + step]), "matches": matched})
        i += step
        if i < len(tokens) and tokens[i] not in {"و", "هم", "،"}:
            break
    return people, " ".join(tokens[i:]).strip()


def _is_question(text: str) -> bool:
    from .voice_commands import _is_work_question
    return _is_work_question(text)


def _labeled_for_people(text: str, roster: list[dict], customers: list[dict], today: date) -> dict | None:
    light = _light(text)
    match = re.search(
        r"با\s+عنوان\s+(.+?)\s+برای\s+(.+?)\s*(?:را\s+)?(?:ایجاد|ثبت|بساز|درست|تعریف)\s*کن",
        light,
    )
    if not match:
        return None
    title, priority, due = _strip_meta(match.group(1), today)
    who = re.sub(r"^(?:این\s+)?(?:آدم\s*ها|افراد|نفرات|کاربران)\s*", "", match.group(2).strip())
    found, _rest = _peel(who, roster)
    if not found or len(title) < 2:
        return None
    brand_id, brand_label = _brand(light)
    customer = _customer(title, customers)
    tasks = []
    for person in found:
        tasks.append({
            "spoken_name": person["spoken"],
            "matches": person["matches"],
            "title": title[:200],
            "priority": priority,
            "due": due.isoformat() if due else "",
            "shared": len(found) > 1,
            "brand_id": brand_id,
            "brand_label": brand_label,
            "customer_name": customer,
        })
    return {"tasks": tasks[:BATCH_MAX], "warnings": [], "kind": "batch"}


# ---- v5 splitter: finds every person mention, cuts the sentence into one segment per person group ----
TITLE_PREFIX = re.compile(
    r"^(?:(?:لطفا|لطفاً|خواهشا)\s+)?(?:(?:بهش|بهشون|بهشان|به\s*او)\s+)?(?:بگو(?:ید|ین)?(?:\s+که)?\s+)?(?:(?:هر\s*کدوم|هر\s*کدام|هرکدوم|هر\s*دو|هر\s*سه|هر\s*کی|همه\s*شون)\s+)?"
    r"(?:(?:(?:یک|یه|یکی|دو|سه|چند)\s+)?(?:وظیفه|تسک)(?:\s*ی|‌ی)?\s+|(?:یک|یه|یکی|دو|سه|چند)\s+کار(?:\s*ی|‌ی)?\s+)?(?:(?:با\s+)?(?:عنوان|موضوع)\s+)?(?:(?:برای|به)\s+)?"
)
TITLE_SUFFIX = re.compile(
    r"\s*(?:(?:رو|را)\s+)?(?:(?:براش|براشون|بهش|بهشون|برای\s*او)\s+)?(?:(?:ایجاد|ثبت|درست|تعریف|اضافه)\s*(?:کن|کنید|بکن|بشه|شود)|بساز(?:ید)?|بده(?:ید|ن)?|بسپار|بفرست|بذار|بزن|محول\s*کن|واگذار\s*کن)\s*[.!،]*$"
)
PERSON_BLOCK = {"دکتر", "دکترِ", "مهندس", "کلینیک", "بیمارستان", "مطب", "شرکت", "آقای دکتر", "خانم دکتر", "برند"}
STOP_TOKENS = SKIP_NAME | {
    "و", "هم", "با", "از", "تا", "در", "بر", "به", "برای", "بگو", "بگه", "بره", "برو", "بکن", "کن", "بده", "بساز",
    "ایجاد", "ثبت", "فردا", "امروز", "پسفردا", "اولویت", "بالا", "فوری", "مهلت", "ویزیت", "جلسه", "سفارش", "هر", "کدوم",
    "کدام", "همه", "من", "خودم", "او", "اون", "اینا", "شاتو", "آیزر", "ایزر", "فلوتکنو", "استئو", "بایونیکس", "دکتر",
    "گزارش", "قیمت", "لیست", "نمونه", "پرداخت", "فروش", "مشتری", "هفته", "آخر", "شنبه", "یکشنبه", "دوشنبه", "سهشنبه",
    "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه",
}
BOUNDARY = {"،", ",", "؛", ";", "و", "هم", "همچنین", "بعد", "سپس", "ضمنا", "ضمناً", "بعدشم", "بعدش", "."}


def _exact_person(spoken: str, roster: list[dict]) -> list[dict]:
    """Strict match used while scanning a sentence: whole name, first name, last name, or a near STT spelling."""
    n = norm(spoken)
    if not n or n in STOP_TOKENS or len(n) < 2:
        return []
    hits = [p for p in roster if p["_n"] == n or p["_n"].replace(" ", "") == n.replace(" ", "")]
    if hits:
        return hits
    toks = n.split()
    hits = [p for p in roster if all(t in p["_tokens"] for t in toks)]
    if hits:
        return hits
    if " " in n or len(n) < 3:
        return []
    fuzzy = resolve_person(n, roster)
    import difflib
    good = [p for p in fuzzy if any(difflib.SequenceMatcher(None, n, t).ratio() >= 0.8 for t in p["_tokens"])]
    return good


def _tokens(text: str) -> list[str]:
    light = _light(text)
    light = re.sub(r"([،,؛;.!؟?])", r" \1 ", light)
    return [t for t in light.split() if t]


def _strip_attached(tok: str) -> tuple[str, str]:
    """'پارسا،' -> ('پارسا','') ; 'بهش' untouched ; 'پارسارو' -> ('پارسا','رو')."""
    m = re.fullmatch(r"(.+?)(رو|و)$", tok)
    return (tok, "") if not m else (m.group(1), m.group(2))


def find_mentions(tokens: list[str], roster: list[dict]) -> list[dict]:
    out = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        prev = tokens[i - 1] if i else ""
        prev2 = " ".join(tokens[max(0, i - 2):i])
        if prev in PERSON_BLOCK or prev2 in PERSON_BLOCK or norm(prev) in {"دکتر", "مهندس", "کلینیک"}:
            i += 1
            continue
        matched, step = [], 1
        if i + 1 < len(tokens) and norm(tokens[i + 1]) not in STOP_TOKENS:
            pair = _exact_person(f"{tok} {tokens[i + 1]}", roster)
            if pair and len(pair) <= len(_exact_person(tok, roster) or pair):
                matched, step = pair, 2
        if not matched:
            matched = _exact_person(tok, roster)
            if not matched:
                base, _suffix = _strip_attached(tok)
                if base != tok:
                    matched = _exact_person(base, roster)
        if (not matched and norm(prev) in {"به", "برای"} and (i < 2 or tokens[i - 2] in BOUNDARY or norm(tokens[i - 2]) in BOUNDARY)
                and norm(tok) not in STOP_TOKENS and norm(tok) not in {norm(w) for w in PERSON_BLOCK} and len(norm(tok)) >= 2
                and not re.fullmatch(r"[\d۰-۹]+", tok)):
            out.append({"start": i, "end": i + 1, "spoken": tok, "matches": []})
            i += 1
            continue
        if matched:
            out.append({"start": i, "end": i + step, "spoken": " ".join(tokens[i:i + step]), "matches": matched})
            i += step
        else:
            i += 1
    return out


def split_segments(text: str, roster: list[dict]) -> list[dict]:
    tokens = _tokens(text)
    mentions = find_mentions(tokens, roster)
    if not mentions:
        return []
    # group mentions that are joined only by و / ، / هم / prepositions
    groups = []
    for m in mentions:
        if groups:
            last = groups[-1]
            gap = tokens[last["end"]:m["start"]]
            if all(norm(g) in {"و", "،", ",", "هم", "به", "برای"} or g in {"،", ","} for g in gap):
                last["people"].append(m)
                last["end"] = m["end"]
                continue
        groups.append({"start": m["start"], "end": m["end"], "people": [m]})
    # segment boundaries: the cut between group k and k+1 lies at the last BOUNDARY token before group k+1
    # (including a preceding به/برای), and not before group k's end.
    cuts = [0]
    for k in range(1, len(groups)):
        lo, hi = groups[k - 1]["end"], groups[k]["start"]
        cut = hi
        while cut - 1 >= lo and norm(tokens[cut - 1]) in {"به", "برای", "پیش", "سراغ"}:
            cut -= 1
        j = cut
        while j - 1 >= lo and (tokens[j - 1] in BOUNDARY or norm(tokens[j - 1]) in BOUNDARY):
            j -= 1
        if j == cut:
            # no explicit separator: e.g. "...ایجاد کن برای ارشیا ..." -> split after a command verb if present
            for v in range(cut - 1, lo - 1, -1):
                if norm(tokens[v]) in {"کن", "بکن", "بساز", "بده", "بفرست", "بشه", "کنید", "بسپار"}:
                    j = v + 1
                    break
            else:
                j = cut
        cuts.append(j)
    cuts.append(len(tokens))
    segments = []
    for k, group in enumerate(groups):
        seg_tokens = tokens[cuts[k]:cuts[k + 1]]
        rel = [(p["start"] - cuts[k], p["end"] - cuts[k]) for p in group["people"]]
        drop = set()
        for a, b in rel:
            drop.update(range(a, b))
            # drop prepositions / joiners immediately around names
            x = a - 1
            while x >= 0 and (norm(seg_tokens[x]) in {"به", "برای", "و", "هم", "پیش", "سراغ"} or seg_tokens[x] in {"،", ","}):
                drop.add(x)
                x -= 1
            y = b
            while y < len(seg_tokens) and (norm(seg_tokens[y]) in {"و", "هم", "رو", "را"} or seg_tokens[y] in {"،", ","}) and y not in drop:
                if norm(seg_tokens[y]) in {"رو", "را"} and y + 1 < len(seg_tokens):
                    drop.add(y)
                    break
                drop.add(y)
                y += 1
        body = [t for idx, t in enumerate(seg_tokens) if idx not in drop]
        while body and (body[0] in BOUNDARY or norm(body[0]) in BOUNDARY):
            body.pop(0)
        while body and (body[-1] in BOUNDARY or norm(body[-1]) in BOUNDARY):
            body.pop()
        title_raw = " ".join(body)
        people = [{"spoken": p["spoken"], "matches": p["matches"]} for p in group["people"]]
        # "برای پارسا و ارشیا ..." with no task words before the next group: inherit next segment's title later
        segments.append({"people": people, "title_raw": title_raw, "text": " ".join(seg_tokens)})
    for k in range(len(segments) - 2, -1, -1):
        if len(clean_task_title(segments[k]["title_raw"])) < 2 and segments[k + 1]["title_raw"]:
            segments[k]["title_raw"] = segments[k + 1]["title_raw"]
    return segments


def clean_task_title(title: str) -> str:
    t = _light(title).strip(" ،,.؛")
    for _ in range(3):
        before = t
        t = TITLE_PREFIX.sub("", t).strip(" ،,.؛")
        t = TITLE_SUFFIX.sub("", t).strip(" ،,.؛")
        t = re.sub(r"^(?:رو|را|که)\s+", "", t)
        t = re.sub(r"\s+(?:رو|را)$", "", t)
        if t == before:
            break
    # "وظیفه تماس" -> "تماس"; "ویزیت دکتر X رو" -> "ویزیت دکتر X"
    t = re.sub(r"(?<!\S)(?:وظیفه|تسک)(?:\s*ی)?(?!\S)\s*", "", t).strip()
    t = re.sub(r"\s+", " ", t)
    return _verb_to_noun(t)


_VERB_NOUN = (
    (r"^با\s+(.+?)\s+تماس\s+بگیر(?:د|ه|ن|ند|ید)?$", r"تماس با \1"),
    (r"^به\s+(.+?)\s+زنگ\s+بزن(?:د|ه|ن|ند|ید)?$", r"تماس با \1"),
    (r"^(.+?)\s+(?:رو|را)?\s*ویزیت\s+کن(?:د|ه|ن|ند|ید)?$", r"ویزیت \1"),
    (r"^(.+?)\s+(?:رو|را)?\s*(?:بفرست|ارسال\s*کن)(?:د|ه|ن|ند|ید)?$", r"ارسال \1"),
    (r"^(.+?)\s+(?:رو|را)?\s*پیگیری\s+کن(?:د|ه|ن|ند|ید)?$", r"پیگیری \1"),
    (r"^(.+?)\s+(?:رو|را)?\s*بررسی\s+کن(?:د|ه|ن|ند|ید)?$", r"بررسی \1"),
    (r"^(.+?)\s+(?:رو|را)?\s*هماهنگ\s+کن(?:د|ه|ن|ند|ید)?$", r"هماهنگی \1"),
    (r"^(.+?)\s+(?:رو|را)?\s*آماده\s+کن(?:د|ه|ن|ند|ید)?$", r"آماده‌سازی \1"),
    (r"^(.+?)\s+(?:رو|را)?\s*تهیه\s+کن(?:د|ه|ن|ند|ید)?$", r"تهیه \1"),
    (r"^(.+?)\s+(?:رو|را)?\s*آپدیت\s+کن(?:د|ه|ن|ند|ید)?$", r"آپدیت \1"),
)


def _verb_to_noun(t: str) -> str:
    t = re.sub(r"^(?:بره|برود|برو|بیاد|بیاید)\s+", "", t)
    t = re.sub(r"\s+(?:بره|برود|بکنه|بکند|انجام\s+بده|انجام\s+بدهد)$", "", t)
    for pat, rep in _VERB_NOUN:
        new = re.sub(pat, rep, t)
        if new != t:
            return re.sub(r"\s+", " ", new).strip()
    return t


def parse_assignments(text: str, roster: list[dict], customers: list[dict] | None = None, today: date | None = None) -> dict:
    today = today or date.today()
    if _is_question(text):
        return {"tasks": [], "summary": "", "warnings": [], "kind": "not_batch"}
    labeled = _labeled_for_people(text, roster, customers or [], today)
    if labeled:
        return labeled
    segments = split_segments(text, roster)
    if not segments:
        return {"tasks": [], "warnings": [], "kind": "not_batch"}
    tasks = []
    warnings = []
    for seg in segments:
        title, priority, due = _strip_meta(seg["title_raw"], today)
        title = clean_task_title(title)
        if len(title) < 2:
            title = ""
        brand_id, brand_label = _brand(seg["text"])
        customer = _customer(title or seg["title_raw"], customers or [])
        shared = len(seg["people"]) > 1
        for person in seg["people"]:
            if len(tasks) >= BATCH_MAX:
                break
            tasks.append({
                "spoken_name": person["spoken"],
                "matches": person["matches"],
                "title": title[:200],
                "priority": priority,
                "due": due.isoformat() if due else "",
                "shared": shared,
                "brand_id": brand_id,
                "brand_label": brand_label,
                "customer_name": customer,
            })
    total = sum(len(seg["people"]) for seg in segments)
    if total > BATCH_MAX:
        warnings.append(f"حداکثر {fa_num(BATCH_MAX)} وظیفه در هر دستور ساخته می‌شود؛ {fa_num(total - BATCH_MAX)} مورد ساخته نشد.")
    return {"tasks": tasks, "warnings": warnings, "kind": "batch" if tasks else "not_batch"}


def _due_labels(iso: str, today: date) -> tuple[str, str]:
    if not iso:
        return "بدون مهلت", "بدون مهلت"
    day = date.fromisoformat(iso)
    label = f"{WEEKDAYS[day.weekday()]} {fa_jalali_date(day.isoformat())}"
    delta = (day - today).days
    relative = {0: "امروز", 1: "فردا", 2: "پس‌فردا"}.get(delta, WEEKDAYS[day.weekday()])
    return label, relative


def present_tasks(parsed: dict, roster: list[dict], today: date) -> list[dict]:
    rows = []
    for index, item in enumerate(parsed.get("tasks") or []):
        matches = item.get("matches") or []
        active = [p for p in matches if p.get("active", True)]
        inactive = [p for p in matches if not p.get("active", True)]
        status = "ok"
        message = ""
        assignee_id = ""
        assignee_name = ""
        candidates = []
        if not item.get("title"):
            status, message = "invalid", "عنوان وظیفه خالی است."
        elif inactive and not active:
            status, message = "inactive", f"«{item['spoken_name']}» فعال نیست."
        elif len(active) > 1:
            status = "ambiguous"
            message = "چند نفر با این نام هستند؛ یکی را انتخاب کنید."
            candidates = [{"id": p["id"], "name": p["name"]} for p in active[:6]]
        elif len(active) == 1:
            assignee_id = active[0]["id"]
            assignee_name = active[0]["name"]
        else:
            status = "missing"
            near = resolve_person(item.get("spoken_name") or "", roster)[:3]
            names = "، ".join(p["name"] for p in near) or "نام نزدیکی پیدا نشد"
            message = f"«{item['spoken_name']}» پیدا نشد. نزدیک‌ترین: {names}"
            candidates = [{"id": p["id"], "name": p["name"]} for p in near]
        due_label, due_relative = _due_labels(item.get("due") or "", today)
        blocked = status != "ok"
        if item.get("due") and date.fromisoformat(item["due"]) < today:
            status, message, blocked = "invalid", "مهلت در گذشته است.", True
        department = ""
        if assignee_id:
            department = next((p.get("department") or "" for p in roster if p["id"] == assignee_id), "")
        rows.append({
            "index": index,
            "title": item.get("title") or "",
            "spoken_name": item.get("spoken_name") or "",
            "assignee_id": assignee_id,
            "assignee_name": assignee_name,
            "candidates": candidates,
            "status": status,
            "message": message,
            "warnings": [],
            "blocked": blocked,
            "due_iso": item.get("due") or "",
            "due_label": due_label,
            "due_relative": due_relative,
            "priority": item.get("priority") or "Medium",
            "priority_label": PRI_FA.get(item.get("priority") or "Medium", "متوسط"),
            "department": department,
            "task_type": "Follow Up" if "پیگیری" in (item.get("title") or "") else "Unplanned Work",
            "customer_name": item.get("customer_name") or "",
            "brand_id": item.get("brand_id") or "",
            "brand_label": item.get("brand_label") or "",
            "kind_label": "وظیفه",
        })
    return rows


def speech_summary(rows: list[dict]) -> str:
    ready = [row for row in rows if not row.get("blocked")]
    if not ready:
        return "وظیفه‌ای آمادهٔ ثبت نیست. موردهای ناروشن را مشخص کنید."
    bits = [f"{row['title']} برای {row['assignee_name'] or row['spoken_name']}" for row in ready[:3]]
    extra = f" و {fa_num(len(ready) - 3)} مورد دیگر" if len(ready) > 3 else ""
    return f"{fa_num(len(ready))} وظیفه آماده است: " + "، ".join(bits) + extra + ". تأیید می‌کنی؟"


def parse_confirm(text: str, count: int) -> list[int] | None:
    n = norm(text)
    if n in YES or n in {"بله تایید میکنم", "آره ثبت کن"}:
        return list(range(count))
    if n in NO:
        return []
    if not re.search(r"فقط|همین|اول|دوم|سوم|چهارم|پنجم", n):
        return None
    found = []
    for word, idx in ORDINALS.items():
        if re.search(rf"(?<!\S){re.escape(word)}(?!\S)", n) and idx < count and idx not in found:
            found.append(idx)
    return found or None


def apply_revision(rows: list[dict], text: str, roster: list[dict], today: date) -> list[dict]:
    n = norm(text)
    items = [dict(row) for row in rows]
    drop = re.search(r"(?:حذف کن|پاک کن|بردار)\s+(\S+)|(\S+)\s+رو\s+حذف", n)
    if drop:
        word = drop.group(1) or drop.group(2)
        idx = ORDINALS.get(word)
        if idx is not None and idx < len(items):
            del items[idx]
        return items
    who = re.search(r"(?:مال|برای|مهلت|اولویت)\s+(\S+)", n)
    target = None
    if who:
        name = who.group(1)
        hits = [i for i, row in enumerate(items) if name in norm(row.get("assignee_name") or "") or name in norm(row.get("spoken_name") or "")]
        if len(hits) == 1:
            target = hits[0]
    if "اضافه کن" in n or "اضافه کن" in text:
        spoken = re.search(r"برای\s+(\S+)", _light(text))
        if spoken:
            matches = resolve_person(spoken.group(1), roster)
            title = re.sub(r"^.*اضافه کن\s*", "", _light(text)).strip() or (items[-1]["title"] if items else "")
            items.append({
                "index": len(items),
                "title": title,
                "spoken_name": spoken.group(1),
                "assignee_id": matches[0]["id"] if len(matches) == 1 else "",
                "assignee_name": matches[0]["name"] if len(matches) == 1 else "",
                "candidates": [{"id": p["id"], "name": p["name"]} for p in matches[:6]],
                "status": "ok" if len(matches) == 1 and title else "missing",
                "message": "" if len(matches) == 1 else "مسئول را انتخاب کنید.",
                "warnings": [],
                "blocked": not (len(matches) == 1 and title),
                "due_iso": "",
                "due_label": "بدون مهلت",
                "due_relative": "بدون مهلت",
                "priority": "Medium",
                "priority_label": "متوسط",
                "department": matches[0].get("department", "") if len(matches) == 1 else "",
                "task_type": "Unplanned Work",
                "customer_name": "",
                "brand_id": "",
                "brand_label": "",
                "kind_label": "وظیفه",
            })
        return items
    if target is None:
        return items
    due = _due_from_phrase(text, today)
    if due and re.search(r"بکن|بذار|کن|مهلت", n):
        iso = due.isoformat()
        label, relative = _due_labels(iso, today)
        items[target]["due_iso"] = iso
        items[target]["due_label"] = label
        items[target]["due_relative"] = relative
    if "بالا" in n and "اولویت" in n:
        items[target]["priority"] = "High"
        items[target]["priority_label"] = "بالا"
    elif "فوری" in n:
        items[target]["priority"] = "Urgent"
        items[target]["priority_label"] = "فوری"
    elif "کم" in n and "اولویت" in n:
        items[target]["priority"] = "Low"
        items[target]["priority_label"] = "کم"
    return items


def duplicate_warnings(rows: list[dict], existing: list[tuple[str, str]]) -> None:
    known = {(assignee, norm(title)) for assignee, title in existing}
    for row in rows:
        if row.get("assignee_id") and (row["assignee_id"], norm(row.get("title") or "")) in known:
            row.setdefault("warnings", []).append("وظیفهٔ مشابهی در ۲۴ ساعت گذشته برای این مسئول ثبت شده است.")


def _can_assign(actor, person: dict) -> bool:
    from ..core.rbac import ADMINS
    if actor.role in ADMINS:
        return True
    if actor.role == "manager":
        return person.get("id") == actor.id or person.get("manager_id") == actor.id
    return False


def build_preview(db, actor, text: str, today: date | None = None, confirmation_id: str = "") -> dict:
    from ..models import Conversation, Customer, Employee, Message, Task
    from ..timeutil import utcnow
    from .auth import FnError

    if actor.role not in {"admin", "super_admin", "manager"}:
        raise FnError("این قابلیت فقط برای مدیر است.", 403)
    today = today or datetime.now(TEHRAN).date()
    emps = db.query(Employee).all()
    roster = people_index([{
        "id": emp.id,
        "name": emp.full_name,
        "department": emp.department,
        "active": bool(emp.is_active and emp.status == "active"),
        "manager_id": emp.manager_id or "",
    } for emp in emps])
    customers = [{"id": row.id, "name": row.name} for row in db.query(Customer).all()]
    if confirmation_id:
        msg = db.get(Message, confirmation_id)
        if not msg or msg.user_id != actor.id or msg.msg_type != "task_batch":
            raise FnError("پیش‌نمایش پیدا نشد.", 404)
        rows = apply_revision(list((msg.task_data or {}).get("tasks") or []), text, roster, today)
    else:
        parsed = parse_assignments(text, roster, customers, today)
        if parsed["kind"] != "batch":
            return {"kind": "not_batch", "tasks": [], "summary": ""}
        rows = present_tasks(parsed, roster, today)
        batch_warnings = list(parsed.get("warnings") or [])
        for row in rows:
            person = next((p for p in roster if p["id"] == row.get("assignee_id")), None)
            if person and not _can_assign(actor, person):
                row["status"] = "forbidden"
                row["blocked"] = True
                row["message"] = "اجازهٔ تخصیص به این فرد را ندارید."
        since = utcnow() - timedelta(hours=24)
        existing = [
            (task.assigned_to_id, task.title)
            for task in db.query(Task).filter(Task.created_date >= since).all()
        ]
        duplicate_warnings(rows, existing)
        conv = Conversation(user_id=actor.id, agent_name="assistant_batch", title="تخصیص وظیفه")
        db.add(conv)
        db.flush()
        msg = Message(
            conversation_id=conv.id,
            user_id=actor.id,
            role="assistant",
            content=text,
            msg_type="task_batch",
            card_status="pending",
            task_data={},
        )
        db.add(msg)
        db.flush()
        confirmation_id = msg.id
    payload = {"utterance": text, "tasks": rows, "committed": (msg.task_data or {}).get("committed") or {}}
    msg.task_data = payload
    db.flush()
    return {
        "kind": "batch",
        "confirmation_id": confirmation_id,
        "summary": speech_summary(rows),
        "tasks": rows,
        "warnings": locals().get("batch_warnings") or [],
    }


def commit_batch(db, actor, confirmation_id: str, selected, updates=None) -> dict:
    from ..engine import entity_create
    from ..models import Message
    from .auth import FnError

    msg = db.get(Message, confirmation_id)
    if not msg or msg.user_id != actor.id or msg.msg_type != "task_batch":
        raise FnError("پیش‌نمایش پیدا نشد.", 404)
    data = dict(msg.task_data or {})
    rows = [dict(row) for row in (data.get("tasks") or [])]
    if updates:
        from ..models import Employee
        roster = people_index([{
            "id": emp.id, "name": emp.full_name, "department": emp.department,
            "active": bool(emp.is_active and emp.status == "active"),
            "manager_id": emp.manager_id or "",
        } for emp in db.query(Employee).all()])
        by_id = {person["id"]: person for person in roster}
        incoming = {int(item.get("index")): item for item in updates if isinstance(item, dict)}
        for row in rows:
            patch = incoming.get(row.get("index"))
            if not patch:
                continue
            if patch.get("title") is not None:
                row["title"] = str(patch.get("title") or "").strip()[:200]
            if patch.get("assignee_id"):
                person = by_id.get(patch["assignee_id"])
                if person and person.get("active") and _can_assign(actor, person):
                    row["assignee_id"] = person["id"]
                    row["assignee_name"] = person["name"]
                    row["department"] = person.get("department") or ""
                    row["status"] = "ok"
                    row["blocked"] = False
                    row["message"] = ""
            if patch.get("priority") in PRI_FA:
                row["priority"] = patch["priority"]
                row["priority_label"] = PRI_FA[patch["priority"]]
            if not row.get("title") or not row.get("assignee_id"):
                row["blocked"] = True
                row["status"] = "invalid"
    data["tasks"] = rows
    committed = dict(data.get("committed") or {})
    if selected is None:
        chosen = [row for row in rows if not row.get("blocked")]
    elif selected == []:
        msg.card_status = "dismissed"
        msg.task_data = data
        return {"ok": True, "cancelled": True, "results": []}
    else:
        wanted = {int(i) for i in selected}
        chosen = [row for row in rows if row.get("index") in wanted]
    results = []
    notified = []
    for row in chosen:
        key = str(row.get("index"))
        if key in committed:
            results.append(committed[key])
            continue
        if row.get("blocked") or not row.get("assignee_id") or not row.get("title"):
            item = {"index": row.get("index"), "ok": False, "error": row.get("message") or "این مورد قابل ثبت نیست."}
            results.append(item)
            continue
        from ..models import AuditLog
        created = entity_create(db, "Task", actor, {
            "title": row["title"],
            "description": _description(row),
            "assigned_to_id": row["assignee_id"],
            "assigned_to_name": row["assignee_name"],
            "department": row.get("department") or "",
            "priority": row.get("priority") or "Medium",
            "deadline": (row.get("due_iso") + "T" + (row.get("due_time") or "17:00") + ":00+03:30") if row.get("due_iso") else "",
            "task_type": row.get("task_type") or "Unplanned Work",
            "tags": [f"brand:{row['brand_id']}"] if row.get("brand_id") else [],
            "status": "To Do",
        })
        db.add(AuditLog(
            actor_id=actor.id,
            actor_name=actor.full_name,
            actor_role=actor.role,
            action="assistant_task_created",
            entity_type="Task",
            entity_id=created.get("id") or "",
            entity_name=created.get("title") or "",
            details=f"دستیار صوتی: {msg.content[:500]}",
        ))
        item = {
            "index": row.get("index"),
            "ok": True,
            "id": created.get("id"),
            "title": created.get("title"),
            "assignee_name": row.get("assignee_name"),
            "link": f"/tasks/{created.get('id')}",
        }
        committed[key] = item
        results.append(item)
        if row.get("assignee_id") and row["assignee_id"] != actor.id:
            notified.append(row["assignee_id"])
    data["committed"] = committed
    data["tasks"] = rows
    msg.task_data = data
    msg.card_status = "confirmed" if len(committed) >= len([r for r in rows if not r.get("blocked")]) else "partial"
    db.flush()
    return {"ok": True, "cancelled": False, "results": results, "notified": notified}


def _description(row: dict) -> str:
    bits = ["ثبت‌شده با دستیار صوتی"]
    if row.get("customer_name"):
        bits.append(f"پرونده: {row['customer_name']}")
    if row.get("brand_label"):
        bits.append(f"برند: {row['brand_label']}")
    return " — ".join(bits)
