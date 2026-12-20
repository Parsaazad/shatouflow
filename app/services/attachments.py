"""Task / doctor follow-up file attachments (v6.6).

Files are stored on the persistent data volume under <data>/attachments with random
names; metadata lives in the ``attachments`` table. Permissions mirror the parent
record: task visibility/action rules and CRM follow-up ownership rules.
"""
from __future__ import annotations

import uuid
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Query, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ..config import settings
from ..core.rbac import ADMINS, has_permission
from ..core.sessions import COOKIE_NAME, get_employee_by_token
from ..db import get_db
from ..models import Attachment, Employee, FollowUp, Task
from .auth import FnError

router = APIRouter()

ATTACH_DIR: Path = settings.uploads_dir.parent / "attachments"
MAX_BYTES = 20 * 1024 * 1024
MAX_PER_PARENT = 50
CHUNK = 1024 * 1024

MIME_BY_EXT = {
    ".pdf": "application/pdf",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".xls": "application/vnd.ms-excel",
    ".csv": "text/csv",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".doc": "application/msword",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".ppt": "application/vnd.ms-powerpoint",
    ".odt": "application/vnd.oasis.opendocument.text",
    ".ods": "application/vnd.oasis.opendocument.spreadsheet",
    ".odp": "application/vnd.oasis.opendocument.presentation",
    ".rtf": "application/rtf",
    ".txt": "text/plain",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".zip": "application/zip",
    ".rar": "application/vnd.rar",
    ".7z": "application/x-7z-compressed",
}
ALLOWED_CLIENT_MIME_PREFIXES = ("application/", "text/", "image/")
BLOCKED_CLIENT_MIME = {"text/html", "application/xhtml+xml", "image/svg+xml", "application/javascript", "text/javascript", "application/x-msdownload"}
INLINE_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp"}
OOXML = {".xlsx", ".docx", ".pptx", ".odt", ".ods", ".odp", ".zip"}
OLE = {".xls", ".doc", ".ppt"}
TEXTUAL = {".csv", ".txt", ".rtf"}


def _actor(request: Request, db: Session) -> Employee:
    emp = get_employee_by_token(db, request.cookies.get(COOKIE_NAME))
    if not emp:
        raise FnError("Unauthorized", 401)
    return emp


def _signature_ok(ext: str, head: bytes) -> bool:
    if ext == ".pdf":
        return b"%PDF" in head[:1024]
    if ext in OOXML:
        return head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06")
    if ext in OLE:
        return head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
    if ext == ".png":
        return head.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in {".jpg", ".jpeg"}:
        return head.startswith(b"\xff\xd8\xff")
    if ext == ".gif":
        return head.startswith(b"GIF87a") or head.startswith(b"GIF89a")
    if ext == ".webp":
        return head[:4] == b"RIFF" and head[8:12] == b"WEBP"
    if ext in {".heic", ".heif"}:
        return head[4:8] == b"ftyp"
    if ext == ".rar":
        return head.startswith(b"Rar!\x1a\x07")
    if ext == ".7z":
        return head.startswith(b"7z\xbc\xaf\x27\x1c")
    if ext in TEXTUAL:
        sample = head[:4096]
        if b"\x00" in sample:
            return False
        low = sample.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
        if low.startswith((b"<!doctype", b"<html", b"<svg", b"<script", b"<?xml")):
            return False
        return ext != ".rtf" or low.startswith(b"{\\rtf")
    return False


def _clean_name(name: str) -> str:
    base = (name or "file").replace("\\", "/").split("/")[-1].strip()
    base = "".join(ch for ch in base if ch >= " " and ch not in '<>:"|?*')
    return (base or "file")[:240]


# ---------- permissions ----------

def _task_rules(db: Session, actor: Employee, task: Task) -> tuple[bool, bool]:
    from .lifecycle import _can_act, can_view_task

    view = can_view_task(db, actor, task)
    return view, view and _can_act(db, actor, task)


def _follow_rules(actor: Employee, row: FollowUp) -> tuple[bool, bool]:
    view = has_permission(actor, "crm:view") or has_permission(actor, "crm:manage")
    owner = actor.role == "super_admin" or (bool(row.created_by_id) and row.created_by_id == actor.id)
    return view, owner and has_permission(actor, "crm:manage")


def _parent(db: Session, parent_type: str, parent_id: str):
    if parent_type == "task":
        row = db.get(Task, parent_id)
        if not row:
            raise FnError("وظیفه یافت نشد", 404)
        return row
    if parent_type == "follow_up":
        row = db.get(FollowUp, parent_id)
        if not row:
            raise FnError("پیگیری یافت نشد", 404)
        return row
    raise FnError("نوع پیوست نامعتبر است", 400)


def _rules(db: Session, actor: Employee, parent_type: str, row) -> tuple[bool, bool]:
    return _task_rules(db, actor, row) if parent_type == "task" else _follow_rules(actor, row)


def _can_delete(actor: Employee, att: Attachment, parent_type: str, can_upload: bool) -> bool:
    if parent_type == "task":
        return actor.role in ADMINS or (att.uploaded_by == actor.id)
    return actor.role == "super_admin" or (att.uploaded_by == actor.id and has_permission(actor, "crm:manage"))


def _payload(att: Attachment, can_delete: bool) -> dict:
    return {
        "id": att.id,
        "parent_type": att.parent_type,
        "parent_id": att.parent_id,
        "filename": att.filename,
        "ext": (att.ext or "").lstrip("."),
        "mime_type": att.mime_type,
        "file_size": att.file_size,
        "uploaded_by": att.uploaded_by,
        "uploaded_by_name": att.uploaded_by_name,
        "created_date": att.created_date.isoformat() if att.created_date else None,
        "url": f"/api/v1/attachments/{att.id}/file",
        "previewable": (att.ext or "") in INLINE_EXT,
        "can_delete": can_delete,
    }


# ---------- endpoints ----------

@router.get("/api/v1/attachments")
def list_attachments(
    request: Request,
    parent_type: str = Query(...),
    parent_ids: str = Query(""),
    db: Session = Depends(get_db),
):
    actor = _actor(request, db)
    ids = [i.strip() for i in (parent_ids or "").split(",") if i.strip()][:300]
    if parent_type not in {"task", "follow_up"}:
        raise FnError("نوع پیوست نامعتبر است", 400)
    if not ids:
        return {"items": [], "can_upload": {}}
    model = Task if parent_type == "task" else FollowUp
    parents = {row.id: row for row in db.query(model).filter(model.id.in_(ids)).all()}
    allowed: dict[str, bool] = {}
    for pid, row in parents.items():
        view, upload = _rules(db, actor, parent_type, row)
        if view:
            allowed[pid] = upload
    if not allowed:
        return {"items": [], "can_upload": {}}
    rows = (
        db.query(Attachment)
        .filter(Attachment.parent_type == parent_type, Attachment.parent_id.in_(list(allowed.keys())))
        .order_by(Attachment.created_date.desc())
        .limit(2000)
        .all()
    )
    items = [_payload(a, _can_delete(actor, a, parent_type, allowed.get(a.parent_id, False))) for a in rows]
    return {"items": items, "can_upload": allowed}


@router.post("/api/v1/attachments")
async def upload_attachment(
    request: Request,
    parent_type: str = Form(...),
    parent_id: str = Form(...),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    actor = _actor(request, db)
    row = _parent(db, parent_type, parent_id)
    view, upload = _rules(db, actor, parent_type, row)
    if not view or not upload:
        raise FnError("اجازه افزودن پیوست به این مورد را ندارید", 403)
    filename = _clean_name(file.filename or "")
    ext = (Path(filename).suffix or "").lower()
    if ext not in MIME_BY_EXT:
        raise FnError("این نوع فایل مجاز نیست. فقط اکسل، پی‌دی‌اف، ورد، پاورپوینت، متن، عکس و فایل فشرده", 400)
    client_mime = (file.content_type or "").split(";", 1)[0].strip().lower()
    if client_mime in BLOCKED_CLIENT_MIME or (client_mime and not client_mime.startswith(ALLOWED_CLIENT_MIME_PREFIXES)):
        raise FnError("نوع فایل مجاز نیست", 400)
    count = db.query(Attachment).filter(Attachment.parent_type == parent_type, Attachment.parent_id == parent_id).count()
    if count >= MAX_PER_PARENT:
        raise FnError(f"حداکثر {MAX_PER_PARENT} پیوست برای هر مورد مجاز است", 400)

    ATTACH_DIR.mkdir(parents=True, exist_ok=True)
    stored = f"{uuid.uuid4().hex}{ext}"
    path = ATTACH_DIR / stored
    size = 0
    head = b""
    try:
        with path.open("wb") as out:
            while True:
                chunk = await file.read(CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_BYTES:
                    raise FnError("حجم فایل بیشتر از ۲۰ مگابایت است", 413)
                if len(head) < 4096:
                    head += chunk[: 4096 - len(head)]
                out.write(chunk)
        if size == 0:
            raise FnError("فایل خالی است", 400)
        if not _signature_ok(ext, head):
            raise FnError("محتوای فایل با پسوند آن هم‌خوانی ندارد یا فایل مجاز نیست", 400)
    except BaseException:
        path.unlink(missing_ok=True)
        raise

    att = Attachment(
        parent_type=parent_type,
        parent_id=parent_id,
        task_id=parent_id if parent_type == "task" else None,
        follow_up_id=parent_id if parent_type == "follow_up" else None,
        filename=filename,
        stored_name=stored,
        ext=ext,
        mime_type=MIME_BY_EXT[ext],
        file_size=size,
        uploaded_by=actor.id,
        uploaded_by_name=actor.full_name or "",
    )
    db.add(att)
    try:
        db.flush()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return _payload(att, True)


def _load_checked(db: Session, actor: Employee, att_id: str) -> tuple[Attachment, bool]:
    att = db.get(Attachment, att_id)
    if not att:
        raise FnError("پیوست یافت نشد", 404)
    row = _parent(db, att.parent_type, att.parent_id)
    view, upload = _rules(db, actor, att.parent_type, row)
    if not view:
        raise FnError("Forbidden", 403)
    return att, upload


@router.get("/api/v1/attachments/{att_id}/file")
def download_attachment(att_id: str, request: Request, inline: int = 0, db: Session = Depends(get_db)):
    actor = _actor(request, db)
    att, _ = _load_checked(db, actor, att_id)
    stored = att.stored_name or ""
    if not stored or "/" in stored or "\\" in stored or ".." in stored:
        raise FnError("فایل یافت نشد", 404)
    path = ATTACH_DIR / stored
    if not path.is_file():
        raise FnError("فایل یافت نشد", 404)
    disposition = "inline" if inline and (att.ext or "") in INLINE_EXT else "attachment"
    ascii_name = "".join(c if c.isascii() and c.isalnum() or c in "._-" else "_" for c in att.filename) or "file"
    headers = {
        "Content-Disposition": f"{disposition}; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(att.filename)}",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    }
    return FileResponse(path, media_type=att.mime_type or "application/octet-stream", headers=headers)


@router.delete("/api/v1/attachments/{att_id}")
def delete_attachment(att_id: str, request: Request, db: Session = Depends(get_db)):
    actor = _actor(request, db)
    att, upload = _load_checked(db, actor, att_id)
    if not _can_delete(actor, att, att.parent_type, upload):
        raise FnError("فقط بارگذارکننده یا مدیر می‌تواند این پیوست را حذف کند", 403)
    stored = att.stored_name or ""
    db.delete(att)
    db.flush()
    if stored and "/" not in stored and ".." not in stored:
        (ATTACH_DIR / stored).unlink(missing_ok=True)
    return {"ok": True}
