from __future__ import annotations

import uuid
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageOps, UnidentifiedImageError

from ..config import settings
from .auth import FnError

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
except Exception:
    pass

ALLOWED_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".pdf", ".doc", ".docx",
    ".xls", ".xlsx", ".csv", ".txt", ".zip", ".mp3", ".wav", ".m4a", ".ogg", ".webm",
}
BLOCKED_EXT = {".html", ".htm", ".svg", ".js", ".mjs", ".exe", ".bat", ".cmd", ".php"}
MAX_BYTES = 15 * 1024 * 1024
AVATAR_MAX_BYTES = 8 * 1024 * 1024
AVATAR_MAX_PX = 512
AVATAR_WEBP_QUALITY = 82
VIDEO_EXT = {
    ".mp4", ".m4v", ".mov", ".avi", ".mkv", ".webm", ".mpeg", ".mpg",
    ".3gp", ".wmv", ".flv", ".ogv", ".ts", ".mts",
}
HEIF_BRANDS = {b"heic", b"heix", b"heif", b"hevc", b"mif1", b"msf1", b"avif", b"avis"}
FILES_URL_PREFIX = "/api/v1/files/"


def save_upload(content: bytes, filename: str, content_type: str = "", private: bool = True) -> dict:
    if len(content) > MAX_BYTES:
        raise FnError("حجم فایل بیش از حد مجاز است", 400)
    ext = (Path(filename or "file").suffix or "").lower()
    if ext in BLOCKED_EXT or (ext and ext not in ALLOWED_EXT):
        raise FnError("نوع فایل مجاز نیست", 400)
    stored = f"{uuid.uuid4().hex}{ext}"
    path = settings.uploads_dir / stored
    path.write_bytes(content)
    return {
        "file_url": f"/api/v1/files/{stored}",
        "stored_name": stored,
        "filename": filename,
        "content_type": content_type,
        "file_size": len(content),
        "private": private,
    }


def resolve_stored(stored_name: str) -> Path | None:
    if not stored_name or "/" in stored_name or "\\" in stored_name or ".." in stored_name:
        return None
    path = settings.uploads_dir / stored_name
    if not path.exists() or not path.is_file():
        return None
    return path


def delete_stored(stored_name: str) -> None:
    path = resolve_stored(stored_name)
    if path:
        path.unlink(missing_ok=True)


def stored_name_from_url(url: str | None) -> str | None:
    if not url or not str(url).startswith(FILES_URL_PREFIX):
        return None
    name = str(url)[len(FILES_URL_PREFIX):].split("?", 1)[0]
    if not name or "/" in name or "\\" in name or ".." in name:
        return None
    return name


def _is_video_payload(filename: str, content_type: str, content: bytes) -> bool:
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype.startswith("video/"):
        return True
    ext = (Path(filename or "").suffix or "").lower()
    if ext in VIDEO_EXT:
        return True
    head = content[:32]
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return head[8:12] not in HEIF_BRANDS
    if head.startswith(b"\x1aE\xdf\xa3"):
        return True
    if head.startswith(b"RIFF") and head[8:12] == b"AVI ":
        return True
    return False


def _is_svg(filename: str, content_type: str, content: bytes) -> bool:
    ext = (Path(filename or "").suffix or "").lower()
    ctype = (content_type or "").lower()
    if ext == ".svg" or "svg" in ctype:
        return True
    sample = content[:256].lstrip().lower()
    return sample.startswith(b"<svg") or b"<svg" in sample


def save_avatar_webp(content: bytes, filename: str, content_type: str = "") -> dict:
    if not content:
        raise FnError("فقط عکس مجاز است", 400)
    if len(content) > AVATAR_MAX_BYTES:
        raise FnError("حجم فایل بیش از حد مجاز است", 400)
    if _is_video_payload(filename, content_type, content) or _is_svg(filename, content_type, content):
        raise FnError("فقط عکس مجاز است", 400)
    try:
        with Image.open(BytesIO(content)) as src:
            src.load()
            image = ImageOps.exif_transpose(src)
            if image is src:
                image = src.copy()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError):
        raise FnError("فقط عکس مجاز است", 400) from None
    image.thumbnail((AVATAR_MAX_PX, AVATAR_MAX_PX), Image.Resampling.LANCZOS)
    if image.mode in {"P", "PA", "LA"}:
        image = image.convert("RGBA")
    elif image.mode == "CMYK":
        image = image.convert("RGB")
    elif image.mode not in {"RGB", "RGBA"}:
        image = image.convert("RGBA" if "A" in image.mode else "RGB")
    out = BytesIO()
    image.save(out, format="WEBP", quality=AVATAR_WEBP_QUALITY, method=6)
    data = out.getvalue()
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise FnError("بارگذاری عکس ناموفق بود", 500)
    stored = f"{uuid.uuid4().hex}.webp"
    path = settings.uploads_dir / stored
    path.write_bytes(data)
    return {
        "file_url": f"{FILES_URL_PREFIX}{stored}",
        "stored_name": stored,
        "filename": stored,
        "content_type": "image/webp",
        "file_size": len(data),
    }
