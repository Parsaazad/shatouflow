from __future__ import annotations

import hmac
from datetime import datetime, timedelta

from sqlalchemy.orm import Session
from sqlalchemy import or_

from ..config import settings
from ..core.sessions import create_session
from ..models import (
    ActivityInterval,
    ActivityLog,
    AuditLog,
    AuthSession,
    Conversation,
    Customer,
    DailyActivitySummary,
    DailyWorkReport,
    Employee,
    Folder,
    FollowUp,
    GeneratedReport,
    Message,
    Notification,
    Order,
    PauseLog,
    QuickWork,
    Task,
    TaskCollaborator,
    TaskComment,
    TaskFile,
    TaskReadState,
    TaskStage,
    TaskTemplate,
    TimeEntry,
    UserPresence,
    WeeklySummary,
)
from ..security import (
    hash_password,
    normalize_email,
    normalize_mobile,
    random_code,
    validate_email,
    validate_full_name,
    validate_mobile,
    validate_password,
    verify_password,
)
from ..serialize import sanitize_employee, to_dict
from ..timeutil import now_iso, parse_dt, tehran_today, utcnow
from .report_text import to_plain_report
from .sms import SmsError, send_verify_code

OTP_TTL_MINUTES = 10
OTP_RESEND_SECONDS = 60

VALID_REG_DEPTS = ["مدیریت", "مالی", "مارکتینگ", "شاتو", "سایر"]
MANAGERS = {"manager", "admin", "super_admin"}
ADMINS = {"admin", "super_admin"}


class FnError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def require_employee(db: Session, employee_id: str | None) -> Employee:
    if not employee_id:
        raise FnError("Unauthorized", 401)
    emp = db.get(Employee, employee_id)
    if not emp or not emp.is_active:
        raise FnError("Unauthorized", 401)
    return emp


def _slug(name: str) -> str:
    import re
    s = re.sub(r"\s+", "-", (name or "").strip().lower())
    s = re.sub(r"[^\u0600-\u06FFa-z0-9-]", "", s)
    return s[:30]


def handle_employee_auth(db: Session, body: dict, actor: Employee | None = None) -> dict:
    payload = dict(body or {})
    if actor:
        payload["employee_id"] = actor.id
        payload.setdefault("admin_employee_id", actor.id)
    action = payload.get("action")
    handler = ACTIONS.get(action)
    if not handler:
        raise FnError(f"Unknown action: {action}", 400)
    return handler(db, payload)


def _login(db: Session, body: dict) -> dict:
    email = normalize_email(body.get("email"))
    password = body.get("password") or ""
    if not email or not password:
        raise FnError("ایمیل یا رمز عبور واردشده صحیح نیست.", 401)
    emp = db.query(Employee).filter(Employee.email == email).first()
    if not emp or not verify_password(password, emp.password):
        raise FnError("ایمیل یا رمز عبور واردشده صحیح نیست.", 401)
    if emp.status == "pending_approval":
        raise FnError("ثبت‌نام شما دریافت شد و پس از تأیید مدیر سامانه، امکان ورود فعال خواهد شد.", 403)
    if emp.status == "suspended" or emp.is_active is False:
        raise FnError("حساب کاربری شما غیرفعال است. با مدیر سامانه تماس بگیرید.", 403)
    if not emp.password.startswith("pbkdf2:"):
        emp.password = hash_password(password)
    emp.last_login_at = now_iso()
    emp.failed_login_count = 0
    db.flush()
    token = create_session(db, emp, body.get("_ua") or "", body.get("_ip") or "")
    return {"employee": sanitize_employee(emp), "_session_token": token}


def _check_email(db: Session, body: dict) -> dict:
    email_val = validate_email(body.get("email"))
    if not email_val["valid"]:
        raise FnError(email_val["error"], 400)
    exists = db.query(Employee).filter(Employee.email == email_val["value"]).first()
    if exists:
        return {"status": "exists"}
    return {"status": "eligible", "accountStatus": "active"}


def _register(db: Session, body: dict) -> dict:
    if not settings.allow_public_register:
        raise FnError("ثبت‌نام آزاد غیرفعال است. از مدیر سامانه دعوت بگیرید.", 403)
    name_val = validate_full_name(body.get("full_name"))
    if not name_val["valid"]:
        raise FnError(name_val["error"], 400)
    email_val = validate_email(body.get("email"))
    if not email_val["valid"]:
        raise FnError(email_val["error"], 400)
    mobile_val = validate_mobile(body.get("mobile"))
    if not mobile_val["valid"]:
        raise FnError(mobile_val["error"], 400)
    if body.get("department") not in VALID_REG_DEPTS:
        raise FnError("واحد سازمانی انتخاب‌شده معتبر نیست.", 400)
    if body.get("password") != body.get("confirm_password"):
        raise FnError("تکرار رمز عبور با رمز اصلی یکسان نیست.", 400)
    pw = validate_password(body.get("password"), {"fullName": name_val["value"], "email": email_val["value"], "mobile": mobile_val["value"]})
    if not pw["valid"]:
        raise FnError(pw["error"], 400)
    if db.query(Employee).filter(Employee.email == email_val["value"]).first():
        raise FnError("برای این ایمیل قبلاً حساب کاربری ایجاد شده است.", 400)
    if db.query(Employee).filter(Employee.mobile == mobile_val["value"]).first():
        raise FnError("این شماره تلفن قبلاً در سامانه ثبت شده است.", 400)
    emp = Employee(
        full_name=name_val["value"],
        email=email_val["value"],
        mobile=mobile_val["value"],
        department=body.get("department") or "",
        password=hash_password(body.get("password")),
        must_change_password=False,
        role="user",
        account_type="کارمند ثبت‌نامی",
        status="pending_approval",
        is_active=False,
        personal_link=_slug(name_val["value"]),
        approved_at="",
        permissions=[],
    )
    db.add(emp)
    db.flush()
    admins = db.query(Employee).filter(Employee.role.in_(ADMINS), Employee.is_active.is_(True)).all()
    for admin in admins:
        db.add(Notification(
            user_id=admin.id,
            title="درخواست ثبت‌نام جدید",
            message=f"{emp.full_name} درخواست عضویت داده است و منتظر تأیید شماست.",
            type="approval",
            is_urgent=True,
            link="/team",
        ))
    return {
        "employee": None,
        "status": "pending_approval",
        "message": "ثبت‌نام شما دریافت شد. پس از تأیید مدیر با دسترسی کامل، امکان ورود فعال می‌شود.",
    }


def _otp_mobile(emp: Employee) -> str:
    for value in (emp.mobile, emp.phone):
        checked = validate_mobile(value)
        if checked["valid"]:
            return checked["value"]
    return ""


def _find_active_by_mobile(db: Session, mobile: str) -> Employee | None:
    rows = (
        db.query(Employee)
        .filter(or_(Employee.mobile == mobile, Employee.phone == mobile))
        .all()
    )
    for emp in rows:
        if emp.status == "suspended" or emp.is_active is False:
            continue
        if _otp_mobile(emp) == mobile:
            return emp
    return None


def _mask_mobile(mobile: str) -> str:
    if len(mobile) < 8:
        return mobile
    return f"{mobile[:4]}***{mobile[-2:]}"


def _otp_digits(value: str) -> str:
    return normalize_mobile(value or "")


def _otp_matches(emp: Employee, code: str) -> bool:
    expected = _otp_digits(emp.reset_code)
    given = _otp_digits(str(code or ""))
    if len(expected) != 6 or len(given) != 6:
        return False
    return hmac.compare_digest(expected, given)


def _otp_unexpired(emp: Employee) -> bool:
    expires = parse_dt(emp.reset_code_expires_at)
    return bool(expires and expires >= utcnow())


def _otp_recently_sent(emp: Employee) -> bool:
    expires = parse_dt(emp.reset_code_expires_at)
    if not expires:
        return False
    remaining = (expires - utcnow()).total_seconds()
    return remaining > (OTP_TTL_MINUTES * 60 - OTP_RESEND_SECONDS)


def _issue_otp(emp: Employee) -> str:
    code = random_code()
    emp.reset_code = code
    emp.reset_code_expires_at = (utcnow() + timedelta(minutes=OTP_TTL_MINUTES)).isoformat()
    return code


def _deliver_otp(emp: Employee, code: str) -> None:
    mobile = _otp_mobile(emp)
    if not mobile:
        raise FnError("شماره موبایل معتبری برای ارسال کد تأیید ثبت نشده است.", 400)
    try:
        send_verify_code(mobile, code)
    except SmsError as exc:
        raise FnError(str(exc), 502) from exc


def _change_password(db: Session, body: dict) -> dict:
    emp = require_employee(db, body.get("employee_id"))
    if not verify_password(body.get("current_password") or "", emp.password):
        raise FnError("رمز فعلی اشتباه است", 401)
    mobile = _otp_mobile(emp)
    if mobile:
        if not _otp_matches(emp, body.get("otp_code") or body.get("code") or "") or not _otp_unexpired(emp):
            raise FnError("کد تأیید نامعتبر یا منقضی است.", 400)
    pw = validate_password(body.get("new_password"), {"fullName": emp.full_name, "email": emp.email, "mobile": emp.mobile})
    if not pw["valid"]:
        raise FnError(pw["error"], 400)
    emp.password = hash_password(body.get("new_password"))
    emp.must_change_password = False
    emp.reset_code = ""
    emp.reset_code_expires_at = ""
    db.flush()
    return {"success": True}


def _request_change_password_otp(db: Session, body: dict) -> dict:
    emp = require_employee(db, body.get("employee_id"))
    if not verify_password(body.get("current_password") or "", emp.password):
        raise FnError("رمز فعلی اشتباه است", 401)
    mobile = _otp_mobile(emp)
    if not mobile:
        return {"status": "skipped", "reason": "no_mobile"}
    if _otp_recently_sent(emp) and emp.reset_code:
        return {"status": "sent", "mobile_hint": _mask_mobile(mobile)}
    code = _issue_otp(emp)
    db.flush()
    _deliver_otp(emp, code)
    return {"status": "sent", "mobile_hint": _mask_mobile(mobile)}


def _add_employee(db: Session, body: dict) -> dict:
    admin = require_employee(db, body.get("admin_employee_id") or body.get("employee_id"))
    if admin.role not in MANAGERS:
        raise FnError("Forbidden", 403)
    role = body.get("role") or "user"
    if role not in ["user", "manager", "admin", "super_admin", "viewer"]:
        raise FnError("نقش نامعتبر است", 400)
    if not body.get("full_name") or not body.get("email"):
        raise FnError("نام و ایمیل الزامی است", 400)
    email = normalize_email(body.get("email"))
    if db.query(Employee).filter(Employee.email == email).first():
        raise FnError("این ایمیل قبلاً ثبت شده", 400)
    target_role = "user" if admin.role == "manager" else role
    permissions = []
    if target_role == "viewer":
        permissions = ["employee:view_all", "task:view_all", "report:view_all", "report:export", "audit:view"]
    emp = Employee(
        full_name=body["full_name"],
        email=email,
        password=hash_password(settings.default_password),
        must_change_password=True,
        role=target_role,
        department=body.get("department") or "",
        job_title=body.get("job_title") or "",
        additional_role=body.get("additional_role") or "",
        manager_id=body.get("manager_id") or admin.id,
        personal_link=_slug(body["full_name"]),
        is_active=True,
        status="active",
        account_type="کارمند سازمانی",
        permissions=permissions,
        mobile=body.get("mobile") or "",
    )
    db.add(emp)
    db.flush()
    return {"employee": sanitize_employee(emp), "default_password": settings.default_password}


def _reset_password(db: Session, body: dict) -> dict:
    admin = require_employee(db, body.get("admin_employee_id") or body.get("employee_id"))
    if admin.role not in ADMINS:
        raise FnError("Forbidden", 403)
    target = db.get(Employee, body.get("target_employee_id"))
    if not target:
        raise FnError("کاربر یافت نشد", 404)
    target.password = hash_password(settings.default_password)
    target.must_change_password = True
    db.flush()
    return {"success": True, "default_password": settings.default_password}


def _list_employees(db: Session, body: dict) -> dict:
    emp = require_employee(db, body.get("employee_id"))
    if emp.role in {"super_admin", "admin", "viewer"}:
        rows = db.query(Employee).order_by(Employee.created_date.desc()).limit(2000).all()
    elif emp.role == "manager":
        rows = db.query(Employee).filter(Employee.manager_id == emp.id).all()
        rows = rows + [emp]
    else:
        rows = [emp]
    return {"employees": [sanitize_employee(r) for r in rows]}


def _list_all_employees(db: Session, body: dict) -> dict:
    require_employee(db, body.get("employee_id"))
    rows = (
        db.query(Employee)
        .filter(Employee.is_active.is_(True), Employee.status == "active")
        .order_by(Employee.full_name.asc())
        .limit(2000)
        .all()
    )
    return {"employees": [sanitize_employee(r) for r in rows]}


def _update_employee(db: Session, body: dict) -> dict:
    actor = require_employee(db, body.get("employee_id"))
    payload = dict(body.get("data") or {})
    for key, value in body.items():
        if key not in payload:
            payload[key] = value
    target_id = payload.get("target_employee_id") or payload.get("id") or body.get("target_employee_id")
    if not target_id or target_id == actor.id:
        target = actor
    else:
        target = db.get(Employee, target_id)
    if not target:
        raise FnError("کاربر یافت نشد", 404)
    if target.id != actor.id and actor.role not in MANAGERS:
        raise FnError("Forbidden", 403)
    allowed = [
        "full_name", "department", "job_title", "job_scope", "city", "phone", "mobile",
        "avatar_url", "additional_role", "personal_link", "manager_id",
    ]
    admin_only = ["role", "permissions", "is_active", "status"]
    if actor.role in ADMINS:
        allowed = allowed + admin_only
    elif actor.role == "manager" and target.id != actor.id:
        allowed = ["department", "job_title", "manager_id"]
    changed = False
    for key in allowed:
        if key in payload and key not in {"action", "employee_id", "target_employee_id", "data"}:
            setattr(target, key, payload[key] if payload[key] is not None else getattr(target, key))
            changed = True
    if not changed and actor.id == target.id:
        for key in ["full_name", "phone", "mobile", "city", "job_scope", "avatar_url"]:
            if key in payload:
                setattr(target, key, payload[key])
                changed = True
    target.version = (target.version or 1) + 1
    db.flush()
    return {"employee": sanitize_employee(target)}


def _get_employee(db: Session, body: dict) -> dict:
    emp = require_employee(db, body.get("employee_id"))
    return {"employee": sanitize_employee(emp)}


def _approve(db: Session, body: dict) -> dict:
    admin = require_employee(db, body.get("admin_employee_id") or body.get("employee_id"))
    if admin.role not in ADMINS:
        raise FnError("Forbidden", 403)
    target = db.get(Employee, body.get("target_employee_id"))
    if not target:
        raise FnError("کاربر یافت نشد", 404)
    target.status = "active"
    target.is_active = True
    target.approved_at = now_iso()
    target.approved_by = admin.full_name
    db.add(Notification(
        user_id=target.id,
        title="حساب شما تأیید شد",
        message="ثبت‌نام شما توسط مدیر سامانه تأیید شد. اکنون می‌توانید وارد شوید.",
        type="approval",
        link="/",
    ))
    db.flush()
    return {"employee": sanitize_employee(target)}


def _suspend(db: Session, body: dict) -> dict:
    admin = require_employee(db, body.get("admin_employee_id") or body.get("employee_id"))
    if admin.role not in ADMINS:
        raise FnError("Forbidden", 403)
    target = db.get(Employee, body.get("target_employee_id"))
    if not target:
        raise FnError("کاربر یافت نشد", 404)
    target.status = "suspended"
    target.is_active = False
    db.flush()
    return {"employee": sanitize_employee(target)}


def _setup(db: Session, body: dict) -> dict:
    if db.query(Employee).first():
        raise FnError("Setup already complete", 403)
    if not body.get("full_name") or not body.get("email"):
        raise FnError("نام و ایمیل الزامی است", 400)
    emp = Employee(
        full_name=body["full_name"],
        email=normalize_email(body["email"]),
        password=hash_password(settings.default_password),
        must_change_password=True,
        role="super_admin",
        department="Management",
        job_title="CEO",
        personal_link="admin",
        is_active=True,
        status="active",
        account_type="کارمند سازمانی",
        permissions=[],
    )
    db.add(emp)
    db.flush()
    return {"employee": sanitize_employee(emp)}


def _request_reset(db: Session, body: dict) -> dict:
    mobile_val = validate_mobile(body.get("mobile") or body.get("phone") or "")
    if mobile_val["valid"]:
        emp = _find_active_by_mobile(db, mobile_val["value"])
        if emp:
            if not (_otp_recently_sent(emp) and emp.reset_code):
                code = _issue_otp(emp)
                db.flush()
                _deliver_otp(emp, code)
    return {"status": "sent"}


def _reset_with_code(db: Session, body: dict) -> dict:
    mobile_val = validate_mobile(body.get("mobile") or body.get("phone") or "")
    if not mobile_val["valid"]:
        raise FnError("شماره تلفن همراه واردشده صحیح نیست.", 400)
    if not body.get("code") or not body.get("new_password"):
        raise FnError("کد تأیید و رمز عبور جدید الزامی است.", 400)
    emp = _find_active_by_mobile(db, mobile_val["value"])
    if not emp or not _otp_matches(emp, body.get("code") or ""):
        raise FnError("کد تأیید نامعتبر یا منقضی است.", 400)
    if not _otp_unexpired(emp):
        raise FnError("کد تأیید منقضی شده است. لطفاً کد جدید درخواست کنید.", 400)
    if body.get("new_password") != body.get("confirm_password"):
        raise FnError("تکرار رمز عبور با رمز اصلی یکسان نیست.", 400)
    pw = validate_password(body.get("new_password"), {"fullName": emp.full_name, "email": emp.email, "mobile": emp.mobile})
    if not pw["valid"]:
        raise FnError(pw["error"], 400)
    emp.password = hash_password(body.get("new_password"))
    emp.reset_code = ""
    emp.reset_code_expires_at = ""
    emp.must_change_password = False
    emp.last_login_at = now_iso()
    db.flush()
    token = create_session(db, emp, body.get("_ua") or "", body.get("_ip") or "")
    return {"status": "success", "employee": sanitize_employee(emp), "_session_token": token}


def _check_setup(db: Session, body: dict) -> dict:
    return {"needsSetup": db.query(Employee).first() is None}


def _counts(db: Session) -> dict:
    models = {
        "employees": Employee,
        "activity_logs": ActivityLog,
        "notifications": Notification,
        "pause_logs": PauseLog,
        "conversations": Conversation,
        "messages": Message,
        "reports": GeneratedReport,
        "weekly_summaries": WeeklySummary,
        "audit_logs": AuditLog,
        "tasks_to_clean": Task,
        "folders_to_clean": Folder,
    }
    return {k: db.query(m).count() for k, m in models.items()}


def _purge_preflight(db: Session, body: dict) -> dict:
    admin = require_employee(db, body.get("employee_id"))
    if admin.role != "super_admin":
        raise FnError("Forbidden", 403)
    return {"counts": _counts(db), "current_admin_name": admin.full_name}


def _wipe_all(db: Session) -> dict:
    deleted = {}
    for name, model in [
        ("employees", Employee), ("activity_logs", ActivityLog), ("notifications", Notification),
        ("pause_logs", PauseLog), ("conversations", Conversation), ("messages", Message),
        ("reports", GeneratedReport), ("weekly_summaries", WeeklySummary), ("audit_logs", AuditLog),
        ("tasks", Task), ("folders", Folder), ("quick_works", QuickWork),
        ("daily_reports", DailyWorkReport), ("presence", UserPresence),
        ("intervals", ActivityInterval), ("summaries", DailyActivitySummary),
        ("collaborators", TaskCollaborator), ("files", TaskFile), ("stages", TaskStage),
        ("read_states", TaskReadState), ("templates", TaskTemplate),
    ]:
        n = db.query(model).count()
        db.query(model).delete()
        deleted[name] = n
    return deleted


def _system_purge(db: Session, body: dict) -> dict:
    admin = require_employee(db, body.get("employee_id"))
    if admin.role != "super_admin":
        raise FnError("Forbidden", 403)
    if not verify_password(body.get("current_password") or "", admin.password):
        raise FnError("رمز عبور فعلی اشتباه است.", 401)
    if body.get("confirm_text") != "حذف همه کاربران":
        raise FnError("عبارت تأیید صحیح نیست.", 400)
    name = validate_full_name(body.get("bootstrap_full_name"))
    email = validate_email(body.get("bootstrap_email"))
    mobile = validate_mobile(body.get("bootstrap_mobile"))
    if not name["valid"]:
        raise FnError(name["error"], 400)
    if not email["valid"]:
        raise FnError(email["error"], 400)
    if not mobile["valid"]:
        raise FnError(mobile["error"], 400)
    if body.get("bootstrap_password") != body.get("bootstrap_confirm_password"):
        raise FnError("تکرار رمز عبور با رمز اصلی یکسان نیست.", 400)
    pw = validate_password(body.get("bootstrap_password"), {"fullName": name["value"], "email": email["value"], "mobile": mobile["value"]})
    if not pw["valid"]:
        raise FnError(pw["error"], 400)
    deleted = _wipe_all(db)
    emp = Employee(
        full_name=name["value"],
        email=email["value"],
        mobile=mobile["value"],
        password=hash_password(body.get("bootstrap_password")),
        must_change_password=False,
        role="super_admin",
        department="Management",
        job_title="CEO",
        personal_link="admin",
        is_active=True,
        status="active",
        account_type="کارمند سازمانی",
        permissions=[],
        approved_at=now_iso(),
    )
    db.add(emp)
    db.flush()
    return {"success": True, "deleted": deleted, "employee": sanitize_employee(emp)}


def _related_counts_for_ids(db: Session, remove_ids: list[str]) -> dict:
    if not remove_ids:
        return {
            "employees": 0, "tasks": 0, "time_entries": 0, "daily_reports": 0,
            "notifications": 0, "sessions": 0, "comments": 0, "files": 0,
        }
    return {
        "employees": len(remove_ids),
        "tasks": db.query(Task).filter(or_(Task.assigned_to_id.in_(remove_ids), Task.creator_id.in_(remove_ids))).count(),
        "time_entries": db.query(TimeEntry).filter(TimeEntry.employee_id.in_(remove_ids)).count(),
        "daily_reports": db.query(DailyWorkReport).filter(DailyWorkReport.user_id.in_(remove_ids)).count(),
        "notifications": db.query(Notification).filter(Notification.user_id.in_(remove_ids)).count(),
        "sessions": db.query(AuthSession).filter(AuthSession.employee_id.in_(remove_ids)).count(),
        "comments": db.query(TaskComment).filter(TaskComment.author_id.in_(remove_ids)).count(),
        "files": db.query(TaskFile).filter(TaskFile.uploaded_by.in_(remove_ids)).count(),
    }


def _targeted_preflight(db: Session, body: dict) -> dict:
    admin = require_employee(db, body.get("employee_id"))
    if admin.role != "super_admin":
        raise FnError("Forbidden", 403)
    keep = set(body.get("keep_employee_ids") or [])
    keep.add(admin.id)
    emps = db.query(Employee).all()
    remove_ids = [e.id for e in emps if e.id not in keep]
    counts = _related_counts_for_ids(db, remove_ids)
    return {
        "keep": [sanitize_employee(e) for e in emps if e.id in keep],
        "remove_count": len(remove_ids),
        "counts": counts,
        "task_count": counts["tasks"],
        "current_admin_name": admin.full_name,
    }


def _targeted_cleanup(db: Session, body: dict) -> dict:
    admin = require_employee(db, body.get("employee_id"))
    if admin.role != "super_admin":
        raise FnError("Forbidden", 403)
    if not verify_password(body.get("current_password") or "", admin.password):
        raise FnError("رمز عبور فعلی اشتباه است.", 401)
    keep = set(body.get("keep_employee_ids") or [admin.id])
    keep.add(admin.id)
    remove_ids = [e.id for e in db.query(Employee).all() if e.id not in keep]
    counts = _related_counts_for_ids(db, remove_ids)
    if not remove_ids:
        return {"success": True, "deleted": counts, "preserved": list(keep)}
    db.query(TimeEntry).filter(TimeEntry.employee_id.in_(remove_ids)).delete(synchronize_session=False)
    db.query(TaskComment).filter(TaskComment.author_id.in_(remove_ids)).delete(synchronize_session=False)
    db.query(TaskCollaborator).filter(TaskCollaborator.user_id.in_(remove_ids)).delete(synchronize_session=False)
    db.query(TaskFile).filter(TaskFile.uploaded_by.in_(remove_ids)).delete(synchronize_session=False)
    db.query(TaskReadState).filter(TaskReadState.user_id.in_(remove_ids)).delete(synchronize_session=False)
    db.query(DailyWorkReport).filter(DailyWorkReport.user_id.in_(remove_ids)).delete(synchronize_session=False)
    db.query(Notification).filter(Notification.user_id.in_(remove_ids)).delete(synchronize_session=False)
    db.query(UserPresence).filter(UserPresence.user_id.in_(remove_ids)).delete(synchronize_session=False)
    db.query(AuthSession).filter(AuthSession.employee_id.in_(remove_ids)).delete(synchronize_session=False)
    db.query(FollowUp).filter(FollowUp.assigned_to_id.in_(remove_ids)).delete(synchronize_session=False)
    db.query(Order).filter(Order.owner_employee_id.in_(remove_ids)).update({Order.owner_employee_id: None}, synchronize_session=False)
    db.query(Customer).filter(Customer.owner_employee_id.in_(remove_ids)).update({Customer.owner_employee_id: None}, synchronize_session=False)
    db.query(Task).filter(or_(Task.assigned_to_id.in_(remove_ids), Task.creator_id.in_(remove_ids))).delete(synchronize_session=False)
    db.query(Employee).filter(Employee.id.in_(remove_ids)).delete(synchronize_session=False)
    db.flush()
    return {"success": True, "deleted": counts, "preserved": list(keep)}


def _today_report(db: Session, body: dict) -> dict:
    emp = require_employee(db, body.get("employee_id"))
    today = tehran_today()
    report = (
        db.query(DailyWorkReport)
        .filter(DailyWorkReport.user_id == emp.id, DailyWorkReport.report_date == today)
        .first()
    )
    from .weekly_report import wednesday_ready
    return {
        "report": to_dict(report) if report else None,
        "today": today,
        "weekly": wednesday_ready(db, emp),
    }


def _report_date_or_today(value) -> str:
    today = tehran_today()
    if not value:
        return today
    raw = str(value).strip()[:10]
    try:
        datetime.strptime(raw, "%Y-%m-%d")
    except ValueError:
        raise FnError("تاریخ گزارش نامعتبر است.", 400)
    if raw > today:
        raise FnError("برای روزهای آینده نمی‌توان گزارش ثبت کرد.", 400)
    return raw


def _create_report(db: Session, body: dict) -> dict:
    emp = require_employee(db, body.get("employee_id"))
    text = to_plain_report(body.get("work_report_text"))
    if len(text) < 2:
        raise FnError("لطفاً کارهایی که امروز انجام داده‌اید را وارد کنید.", 400)
    if len(text) > 10000:
        raise FnError("متن واردشده بیش از حد مجاز است.", 400)
    report_date = _report_date_or_today(body.get("report_date"))
    client_id = body.get("client_request_id") or ""
    if client_id:
        existing = db.query(DailyWorkReport).filter(
            DailyWorkReport.user_id == emp.id,
            DailyWorkReport.client_request_id == client_id,
        ).first()
        if existing and existing.status != "archived":
            return {"report": to_dict(existing), "already_exists": True}
    existing = db.query(DailyWorkReport).filter(
        DailyWorkReport.user_id == emp.id, DailyWorkReport.report_date == report_date
    ).first()
    if existing and existing.status != "archived":
        return {"report": to_dict(existing), "already_exists": True}
    report = DailyWorkReport(
        user_id=emp.id,
        user_name=emp.full_name,
        department=emp.department or "",
        report_date=report_date,
        work_report_text=text,
        status="active",
        revision_number=1,
        is_historical_locked=False,
        client_request_id=client_id,
    )
    db.add(report)
    db.flush()
    db.add(AuditLog(
        actor_id=emp.id, actor_name=emp.full_name, actor_role=emp.role,
        action="daily_report_created", entity_type="DailyWorkReport", entity_id=report.id,
        details="ثبت گزارش کار امروز", severity="info",
    ))
    return {"report": to_dict(report)}


def _update_report(db: Session, body: dict) -> dict:
    emp = require_employee(db, body.get("employee_id"))
    report = db.get(DailyWorkReport, body.get("report_id"))
    if not report:
        raise FnError("رکورد یافت نشد", 404)
    if report.user_id != emp.id:
        raise FnError("شما مجوز ویرایش این گزارش را ندارید.", 403)
    today = tehran_today()
    allow_past = bool(body.get("allow_past"))
    if not allow_past:
        if report.report_date != today:
            report.status = "historical_locked"
            report.is_historical_locked = True
            report.locked_at = now_iso()
            report.locked_reason = "عبور از نیمه‌شب"
            raise FnError("گزارش‌های روزهای گذشته فقط قابل مشاهده و چاپ هستند.", 403)
        if report.is_historical_locked or report.status == "historical_locked":
            raise FnError("گزارش‌های روزهای گذشته فقط قابل مشاهده و چاپ هستند.", 403)
    elif report.status == "archived":
        raise FnError("این گزارش قابل ویرایش نیست.", 403)
    text = to_plain_report(body.get("work_report_text"))
    if len(text) < 2:
        raise FnError("لطفاً کارهایی که امروز انجام داده‌اید را وارد کنید.", 400)
    if len(text) > 10000:
        raise FnError("متن واردشده بیش از حد مجاز است.", 400)
    report.work_report_text = text
    report.revision_number = (report.revision_number or 1) + 1
    db.flush()
    return {"report": to_dict(report)}


def _list_my_reports(db: Session, body: dict) -> dict:
    emp = require_employee(db, body.get("employee_id"))
    rows = (
        db.query(DailyWorkReport)
        .filter(DailyWorkReport.user_id == emp.id, DailyWorkReport.status != "archived")
        .order_by(DailyWorkReport.report_date.desc())
        .all()
    )
    return {"reports": [to_dict(r) for r in rows]}


def _get_report(db: Session, body: dict) -> dict:
    emp = require_employee(db, body.get("employee_id"))
    report = db.get(DailyWorkReport, body.get("report_id"))
    if not report:
        raise FnError("رکورد یافت نشد", 404)
    is_owner = report.user_id == emp.id
    is_mgr = emp.role in MANAGERS
    if not is_owner and not is_mgr:
        raise FnError("شما مجوز مشاهده این گزارش را ندارید.", 403)
    if not is_owner and emp.role == "manager":
        ids = {e.id for e in db.query(Employee).filter(Employee.manager_id == emp.id).all()}
        if report.user_id not in ids:
            raise FnError("شما مجوز مشاهده این گزارش را ندارید.", 403)
    return {"report": to_dict(report)}


def _list_team_reports(db: Session, body: dict) -> dict:
    admin = require_employee(db, body.get("employee_id"))
    if admin.role not in MANAGERS:
        raise FnError("Forbidden", 403)
    if admin.role in ADMINS:
        team = db.query(Employee).all()
    else:
        team = db.query(Employee).filter(Employee.manager_id == admin.id).all() + [admin]
    ids = [e.id for e in team]
    target = body.get("report_date") or tehran_today()
    reports = (
        db.query(DailyWorkReport)
        .filter(DailyWorkReport.report_date == target, DailyWorkReport.status != "archived")
        .all()
    )
    reports = [r for r in reports if r.user_id in ids]
    reporter_ids = {r.user_id for r in reports}
    not_submitted = [e for e in team if e.id not in reporter_ids]
    return {
        "reports": [to_dict(r) for r in reports],
        "stats": {
            "total_reports": len(reports),
            "submitted_users": len(reporter_ids),
            "not_submitted_count": len(not_submitted),
            "total_team_members": len(team),
            "not_submitted": [{"id": e.id, "full_name": e.full_name, "department": e.department} for e in not_submitted],
        },
    }


def _record_print(db: Session, body: dict) -> dict:
    emp = require_employee(db, body.get("employee_id"))
    report = db.get(DailyWorkReport, body.get("report_id"))
    if not report:
        raise FnError("رکورد یافت نشد", 404)
    if report.user_id != emp.id and emp.role not in MANAGERS:
        raise FnError("شما مجوز چاپ این گزارش را ندارید.", 403)
    report.last_printed_at = now_iso()
    report.last_printed_by = emp.full_name
    db.flush()
    return {"success": True}


def _weekly_report(db: Session, body: dict) -> dict:
    from .weekly_report import build_my_weekly_report
    emp = require_employee(db, body.get("employee_id"))
    return build_my_weekly_report(db, emp)


def _lock_historical(db: Session, body: dict) -> dict:
    require_employee(db, body.get("employee_id"))
    today = tehran_today()
    rows = db.query(DailyWorkReport).filter(
        DailyWorkReport.report_date < today,
        DailyWorkReport.is_historical_locked.is_(False),
    ).all()
    for r in rows:
        r.is_historical_locked = True
        r.status = "historical_locked"
        r.locked_at = now_iso()
        r.locked_reason = "قفل خودکار گزارش‌های تاریخی"
    db.flush()
    return {"locked": len(rows)}


ACTIONS = {
    "login": _login,
    "checkEmail": _check_email,
    "register": _register,
    "changePassword": _change_password,
    "requestChangePasswordOtp": _request_change_password_otp,
    "addEmployee": _add_employee,
    "resetPassword": _reset_password,
    "listEmployees": _list_employees,
    "listAllEmployees": _list_all_employees,
    "updateEmployee": _update_employee,
    "getEmployee": _get_employee,
    "approveEmployee": _approve,
    "suspendEmployee": _suspend,
    "setup": _setup,
    "requestPasswordReset": _request_reset,
    "resetPasswordWithCode": _reset_with_code,
    "checkSetup": _check_setup,
    "purgePreflight": _purge_preflight,
    "systemPurge": _system_purge,
    "targetedCleanupPreflight": _targeted_preflight,
    "targetedCleanup": _targeted_cleanup,
    "getMyTodayReport": _today_report,
    "createDailyWorkReport": _create_report,
    "updateDailyWorkReport": _update_report,
    "listMyWorkReports": _list_my_reports,
    "getWorkReport": _get_report,
    "listTeamWorkReports": _list_team_reports,
    "recordReportPrint": _record_print,
    "lockHistoricalReports": _lock_historical,
    "buildMyWeeklyReport": _weekly_report,
}
