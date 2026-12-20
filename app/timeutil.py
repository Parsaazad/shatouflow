from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    TEHRAN = ZoneInfo("Asia/Tehran")
except Exception:
    TEHRAN = timezone(timedelta(hours=3, minutes=30))


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def now_iso() -> str:
    return utcnow().isoformat()


def tehran_now() -> datetime:
    return datetime.now(TEHRAN)


def tehran_today() -> str:
    return tehran_now().date().isoformat()


def tehran_date_offset(days: int) -> str:
    return (tehran_now().date() - timedelta(days=days)).isoformat()


def parse_dt(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    text = str(value).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def is_tehran_today(value) -> bool:
    dt = parse_dt(value)
    if not dt:
        return False
    return dt.astimezone(TEHRAN).date().isoformat() == tehran_today()


def seconds_since(iso: str | None) -> int:
    dt = parse_dt(iso)
    if not dt:
        return 0
    return max(0, int((utcnow() - dt).total_seconds()))


def fa_num(n) -> str:
    return str(int(n or 0)).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def fa_duration(seconds) -> str:
    s = int(seconds or 0)
    if s <= 0:
        return "—"
    h, m = divmod(s, 3600)
    m = m // 60
    if h and m:
        return f"{fa_num(h)} ساعت و {fa_num(m)} دقیقه"
    if h:
        return f"{fa_num(h)} ساعت"
    return f"{fa_num(m)} دقیقه"


def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    if gy > 1600:
        jy = 979
        gy -= 1600
    else:
        jy = 0
        gy -= 621
    gy2 = gy + 1 if gm > 2 else gy
    days = (365 * gy) + ((gy2 + 3) // 4) - ((gy2 + 99) // 100) + ((gy2 + 399) // 400) - 80 + gd + g_d_m[gm - 1]
    jy += 33 * (days // 12053)
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + days // 31
        jd = 1 + days % 31
    else:
        jm = 7 + (days - 186) // 30
        jd = 1 + (days - 186) % 30
    return jy, jm, jd


def _fa_pad(n: int, width: int = 2) -> str:
    return str(int(n)).zfill(width).translate(str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹"))


def _as_tehran(value) -> datetime | None:
    dt = parse_dt(value)
    if dt:
        return dt.astimezone(TEHRAN)
    text = str(value or "").strip()[:10]
    if len(text) == 10 and text[4] == "-" and text[7] == "-":
        try:
            year, month, day = (int(part) for part in text.split("-"))
            return datetime(year, month, day, tzinfo=TEHRAN)
        except Exception:
            return None
    return None


def fa_jalali_date(value) -> str:
    local = _as_tehran(value)
    if not local:
        return "—"
    jy, jm, jd = gregorian_to_jalali(local.year, local.month, local.day)
    return f"{fa_num(jy)}/{_fa_pad(jm)}/{_fa_pad(jd)}"


def fa_jalali_datetime(value) -> str:
    local = _as_tehran(value)
    if not local:
        return "—"
    jy, jm, jd = gregorian_to_jalali(local.year, local.month, local.day)
    return f"{fa_num(jy)}/{_fa_pad(jm)}/{_fa_pad(jd)} ساعت {_fa_pad(local.hour)}:{_fa_pad(local.minute)}"


def fa_datetime(value) -> str:
    return fa_jalali_datetime(value)
