from __future__ import annotations

import logging

import httpx

from ..config import settings

logger = logging.getLogger(__name__)

OTP_API_URL = "https://rest.payamak-panel.com/api/SendSMS/BaseServiceNumber"


class SmsError(Exception):
    pass


def send_verify_code(phone: str, code: str) -> dict:
    """Send a Melipayamak pattern OTP SMS (bodyId + code), matching melipayamak_code.zip."""
    if (settings.app_env or "").lower() == "test":
        return {"skipped": True, "reason": "test"}
    if not settings.melipayamak_username or not settings.melipayamak_password:
        raise SmsError("تنظیمات پیامک کامل نیست.")
    if not phone or not code:
        raise SmsError("شماره موبایل یا کد تأیید نامعتبر است.")
    payload = {
        "username": settings.melipayamak_username,
        "password": settings.melipayamak_password,
        "text": str(code),
        "to": phone,
        "bodyId": str(settings.melipayamak_otp_body_id),
    }
    try:
        response = httpx.post(OTP_API_URL, data=payload, timeout=12.0)
        response.raise_for_status()
        raw = response.json()
    except Exception as exc:
        logger.exception("Melipayamak OTP send failed")
        raise SmsError("ارسال پیامک با خطا مواجه شد. دوباره تلاش کنید.") from exc
    status = raw.get("RetStatus")
    if status not in (1, "1"):
        logger.error("Melipayamak OTP rejected: %s", raw)
        raise SmsError("ارسال پیامک با خطا مواجه شد. دوباره تلاش کنید.")
    return raw
