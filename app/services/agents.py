from __future__ import annotations

import json
import re

from sqlalchemy.orm import Session

from ..models import Conversation, Employee, Message
from ..serialize import to_dict
from ..timeutil import now_iso
from .auth import FnError
from .reports import build_team_activity, generate_customer_html_report, generate_html_report


def _extract_crm_query(text: str) -> str | None:
    raw = (text or "").strip()
    if not re.search(r"پزشک|کلینیک|دکتر|مشتری", raw):
        return None
    patterns = [
        r"(?:گزارش|وضعیت|پرونده|پیگیری)\s*(?:پزشک|دکتر|کلینیک|مشتری)\s*[:«»]?\s*(.+)$",
        r"(?:پزشک|دکتر|کلینیک|مشتری)\s+(.+)$",
    ]
    for pattern in patterns:
        match = re.search(pattern, raw)
        if match:
            query = match.group(1).strip(" .،")
            if query:
                return query
    return None



def conversation_payload(conv: Conversation, messages: list[Message] | None = None) -> dict:
    data = to_dict(conv)
    data["metadata"] = conv.metadata_json or {}
    if messages is not None:
        data["messages"] = [message_payload(m) for m in messages]
    return data


def message_payload(msg: Message) -> dict:
    data = to_dict(msg)
    return data


def list_conversations(db: Session, user: Employee, agent_name: str = "report_agent") -> list[dict]:
    rows = (
        db.query(Conversation)
        .filter(Conversation.user_id == user.id, Conversation.agent_name == agent_name)
        .order_by(Conversation.updated_date.desc())
        .all()
    )
    return [conversation_payload(c) for c in rows]


def create_conversation(db: Session, user: Employee, body: dict) -> dict:
    meta = body.get("metadata") or {}
    conv = Conversation(
        user_id=user.id,
        title=meta.get("name") or "گزارش جدید",
        agent_name=body.get("agent_name") or "report_agent",
        metadata_json=meta,
        last_message_at=now_iso(),
    )
    db.add(conv)
    db.flush()
    return conversation_payload(conv, [])


def get_conversation(db: Session, conv_id: str) -> dict:
    conv = db.get(Conversation, conv_id)
    if not conv:
        raise FnError("گفتگو یافت نشد", 404)
    msgs = db.query(Message).filter(Message.conversation_id == conv_id).order_by(Message.created_date.asc()).all()
    return conversation_payload(conv, msgs)


def add_message(db: Session, user: Employee, conv: Conversation | dict, payload: dict) -> dict:
    conv_id = conv.id if hasattr(conv, "id") else conv.get("id")
    row = db.get(Conversation, conv_id)
    if not row:
        raise FnError("گفتگو یافت نشد", 404)
    content = payload.get("content") or ""
    user_msg = Message(
        conversation_id=row.id,
        user_id=user.id,
        role=payload.get("role") or "user",
        content=content,
        source=payload.get("source") or "text",
        msg_type=payload.get("msg_type") or "text",
    )
    db.add(user_msg)
    visible = re.sub(r"^\[system_context:[^\]]*\]\s*", "", content).strip()
    reply, tool_calls = _report_agent_reply(db, user, visible)
    asst = Message(
        conversation_id=row.id,
        user_id=user.id,
        role="assistant",
        content=reply,
        tool_calls=tool_calls,
        msg_type="text",
    )
    db.add(asst)
    row.message_count = (row.message_count or 0) + 2
    row.last_message_preview = (reply or "")[:120]
    row.last_message_at = now_iso()
    db.flush()
    return get_conversation(db, row.id)


def _report_agent_reply(db: Session, user: Employee, text: str) -> tuple[str, list]:
    from ..timeutil import fa_num
    from ..domains.crm import customer_report

    crm_query = _extract_crm_query(text)
    html_request = bool(re.search(r"html|اچ‌تی‌ام‌ال|دانلود|فایل گزارش|گزارش html", text, re.I))
    if crm_query:
        try:
            report = customer_report(db, user, crm_query)
            extra = generate_customer_html_report(db, user, report)
            report["file_url"] = extra["file_url"]
            report["html"] = extra["html"]
            summary = report["summary"] + f"\n\nگزارش HTML پرونده آماده است."
            return summary, [{"name": "getCustomerFollowUpReport", "results": report}]
        except FnError:
            return (
                f"پرونده‌ای با عنوان «{crm_query}» پیدا نشد. نام دقیق پزشک یا کلینیک را بنویسید.",
                [],
            )

    if not html_request and not re.search(r"الان|اکنون|همین حالا|چه کار می‌کند", text):
        from .assistant_nlu import report_answer
        sp = db.begin_nested()  # read-only; savepoint so a failed query can never poison the old path
        try:
            got = report_answer(db, user, text)
            sp.commit()
        except Exception:  # noqa: BLE001 - never break the old report path
            sp.rollback()
            got = None
        if got:
            return got["text"], ([{"name": "structuredReport", "results": {"reports": got["reports"]}}] if got["reports"] else [])

    mode = "yesterday"
    if re.search(r"الان|اکنون|همین حالا|چه کار می‌کند", text):
        mode = "current"
    elif re.search(r"امروز", text):
        mode = "today"
    if re.search(r"هفته", text):
        from datetime import timedelta
        from ..timeutil import tehran_now
        end = tehran_now()
        start = end - timedelta(days=7)
        body = {"mode": "range", "range_start": start.isoformat(), "range_end": end.isoformat(), "kind": "provider"}
    else:
        body = {"mode": mode, "kind": "provider"}
    data = build_team_activity(db, body, actor=user)
    ts = data["team_stats"]
    if mode == "current":
        summary = f"الان {fa_num(ts['active_now'])} نفر فعال و {fa_num(ts['idle_now'])} نفر آفلاین هستند. {fa_num(ts['total_in_progress'])} وظیفه در حال انجام است."
    elif mode == "today":
        summary = f"گزارش امروز آماده است. {fa_num(ts['total_members'])} نفر در تیم، {fa_num(ts['total_completed'])} وظیفه تکمیل و {fa_num(ts['members_with_daily_report'])} نفر گزارش روزانه ثبت کرده‌اند."
    else:
        summary = f"گزارش دیروز آماده است. {fa_num(ts['members_with_daily_report'])} نفر گزارش نوشتند و {fa_num(ts['total_completed'])} وظیفه تکمیل شد. فعال‌ترین افراد بالاتر نمایش داده می‌شوند."

    tool_calls = [{"name": "getTeamActivityReport", "results": data}]
    if html_request or re.search(r"پیگیری|پزشک|تسک‌های انجام|انجام شده|پروواید", text):
        report = generate_html_report(db, body, actor=user)
        summary += "\n\nگزارش HTML پیگیری مشتریان و تسک‌های انجام‌شده آماده دانلود است."
        tool_calls.append({"name": "generateHtmlReport", "results": report})
    return summary, tool_calls
