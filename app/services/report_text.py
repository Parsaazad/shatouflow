from __future__ import annotations

import re
from html import unescape
from html.parser import HTMLParser

from ..timeutil import fa_num

_TAG_RE = re.compile(r"</?\s*[a-zA-Z][a-zA-Z0-9]*\b[^>]*>")
_ENCODED_MARKUP_RE = re.compile(r"&lt;/?\s*[a-zA-Z][\s\S]*?&gt;|&amp;(?:nbsp|lt|gt|amp|quot|#\d+);", re.I)
_ENTITY_RE = re.compile(r"&(?:nbsp|amp|lt|gt|quot|apos|#\d+|#x[0-9a-fA-F]+);")
_BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "ul", "ol", "li", "tr", "blockquote", "pre", "section", "article"}
_SKIP_TAGS = {"script", "style", "iframe", "object", "embed", "head", "title"}


def _decode(text: str) -> str:
    out = text or ""
    for _ in range(3):
        if not _ENCODED_MARKUP_RE.search(out):
            break
        out = unescape(out)
    return out


class _PlainWriter(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.lists: list[list] = []
        self.skip = 0

    def _newline(self) -> None:
        if self.parts and not self.parts[-1].endswith("\n"):
            self.parts.append("\n")

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self.skip += 1
            return
        if tag == "br":
            self.parts.append("\n")
        elif tag in {"ul", "ol"}:
            self._newline()
            self.lists.append([tag, 0])
        elif tag == "li":
            self._newline()
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                self.parts.append(f"{fa_num(self.lists[-1][1])}. ")
            else:
                self.parts.append("• ")
        elif tag in _BLOCK_TAGS:
            self._newline()

    def handle_startendtag(self, tag, attrs):
        if tag.lower() == "br":
            self.parts.append("\n")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self.skip = max(0, self.skip - 1)
            return
        if tag in {"ul", "ol"} and self.lists:
            self.lists.pop()
        if tag in _BLOCK_TAGS:
            self._newline()

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def to_plain_report(text: str | None) -> str:
    """Readable plain text for a daily work report, whatever format it was saved in."""
    raw = _decode(str(text or ""))
    if _TAG_RE.search(raw):
        writer = _PlainWriter()
        writer.feed(raw)
        writer.close()
        raw = "".join(writer.parts)
    elif _ENTITY_RE.search(raw):
        raw = unescape(raw)
    raw = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ").replace("\u200b", "")
    lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in raw.split("\n")]
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


def needs_plain_conversion(text: str | None) -> bool:
    raw = str(text or "")
    return bool(_TAG_RE.search(_decode(raw)) or _ENTITY_RE.search(raw))


def normalize_daily_report_texts(db) -> int:
    from sqlalchemy import update

    from ..models import DailyWorkReport

    changed = 0
    rows = db.query(DailyWorkReport.id, DailyWorkReport.work_report_text, DailyWorkReport.updated_date).all()
    for row_id, text, updated in rows:
        if not needs_plain_conversion(text):
            continue
        plain = to_plain_report(text)
        if plain and plain != text:
            db.execute(
                update(DailyWorkReport)
                .where(DailyWorkReport.id == row_id)
                .values(work_report_text=plain, updated_date=updated)
            )
            changed += 1
    return changed
