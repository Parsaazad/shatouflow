from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets

ITERATIONS = 100_000
PERSIAN_NAME_REGEX = re.compile(r"^[\u0621-\u064A\u067E\u0686\u0698\u06A9\u06AF\u06CC\u0629\u06C0\u06D5\u200C\s]+$")
EMAIL_REGEX = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
COMMON_PASSWORDS = {
    "password", "12345678", "qwerty123", "abc12345", "password1",
    "123456789", "11111111", "00000000", "iloveyou1", "admin123",
}


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)
    return f"pbkdf2:{ITERATIONS}:{salt.hex()}:{digest.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    if not stored.startswith("pbkdf2:"):
        return hmac.compare_digest(stored, password)
    parts = stored.split(":")
    if len(parts) != 4:
        return False
    iterations = int(parts[1])
    salt = bytes.fromhex(parts[2])
    expected = parts[3]
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(digest.hex(), expected)


def normalize_persian(text: str) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", text.replace("\u064A", "\u06CC").replace("\u0643", "\u06A9").strip())


def normalize_email(email: str) -> str:
    return (email or "").lower().strip()


def normalize_mobile(mobile: str) -> str:
    if not mobile:
        return ""
    out = []
    for ch in mobile:
        code = ord(ch)
        if 0x06F0 <= code <= 0x06F9:
            out.append(str(code - 0x06F0))
        elif 0x0660 <= code <= 0x0669:
            out.append(str(code - 0x0660))
        elif ch not in " -()":
            out.append(ch)
    return "".join(out)


def validate_full_name(name: str) -> dict:
    normalized = normalize_persian(name)
    if not normalized:
        return {"valid": False, "error": "لطفاً نام و نام خانوادگی خود را وارد کنید."}
    if not PERSIAN_NAME_REGEX.match(normalized):
        return {"valid": False, "error": "نام و نام خانوادگی باید فقط با حروف فارسی نوشته شود."}
    if len([p for p in normalized.split() if p]) < 2:
        return {"valid": False, "error": "لطفاً نام و نام خانوادگی را کامل وارد کنید."}
    return {"valid": True, "value": normalized}


def validate_email(email: str) -> dict:
    normalized = normalize_email(email)
    if not normalized:
        return {"valid": False, "error": "لطفاً ایمیل خود را وارد کنید."}
    if not EMAIL_REGEX.match(normalized):
        return {"valid": False, "error": "فرمت ایمیل واردشده صحیح نیست."}
    return {"valid": True, "value": normalized}


def validate_mobile(mobile: str) -> dict:
    normalized = normalize_mobile(mobile)
    if not normalized:
        return {"valid": False, "error": "لطفاً شماره تلفن همراه خود را وارد کنید."}
    if not re.match(r"^09\d{9}$", normalized):
        return {"valid": False, "error": "شماره تلفن باید با 09 شروع شود و دقیقاً ۱۱ رقم داشته باشد."}
    return {"valid": True, "value": normalized}


def validate_password(password: str, personal: dict | None = None) -> dict:
    personal = personal or {}
    if not password or len(password) < 8:
        return {"valid": False, "error": "رمز عبور باید حداقل ۸ کاراکتر باشد."}
    if password.lower() in COMMON_PASSWORDS:
        return {"valid": False, "error": "این رمز عبور بسیار رایج است. رمز قوی‌تری انتخاب کنید."}
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        return {"valid": False, "error": "رمز عبور باید شامل حرف و عدد باشد."}
    for value in personal.values():
        if value and str(value).lower() in password.lower() and len(str(value)) > 3:
            return {"valid": False, "error": "رمز عبور نباید شامل نام یا ایمیل شما باشد."}
    return {"valid": True, "value": password}


def random_code() -> str:
    return f"{secrets.randbelow(900000) + 100000}"
