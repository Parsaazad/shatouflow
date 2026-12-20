from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from time import monotonic

from fastapi import Depends, Request, Response
from sqlalchemy.orm import Session

from ..config import settings
from ..db import get_db
from ..models import Employee
from ..services.auth import FnError
from .sessions import COOKIE_NAME, get_employee_by_token


_login_attempts: dict[str, list[float]] = defaultdict(list)


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        max_age=settings.session_days * 24 * 3600,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


def _prune_login_attempts(ip: str) -> list[float]:
    now = monotonic()
    window = 15 * 60
    bucket = [t for t in _login_attempts[ip] if now - t < window]
    _login_attempts[ip] = bucket
    return bucket


def check_login_rate(ip: str) -> None:
    if settings.app_env == "test" or settings.login_rate_limit <= 0:
        return
    if len(_prune_login_attempts(ip)) >= settings.login_rate_limit:
        raise FnError("تعداد تلاش ورود بیش از حد مجاز است. چند دقیقه دیگر تلاش کنید.", 429)


def record_failed_login(ip: str) -> None:
    if settings.app_env == "test" or settings.login_rate_limit <= 0:
        return
    bucket = _prune_login_attempts(ip)
    bucket.append(monotonic())


def current_employee(request: Request, db: Session = Depends(get_db)) -> Employee:
    emp = get_employee_by_token(db, request.cookies.get(COOKIE_NAME))
    if not emp:
        raise FnError("Unauthorized", 401)
    return emp


def optional_employee(request: Request, db: Session = Depends(get_db)) -> Employee | None:
    return get_employee_by_token(db, request.cookies.get(COOKIE_NAME))
