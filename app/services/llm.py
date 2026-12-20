from __future__ import annotations

import json
import re
from typing import Any

import httpx

from ..config import settings
from .assistant_context import (
    answer_from_context,
    classify_intent,
    extract_user_utterance,
    parse_create_params,
    parse_named_task,
)


TASK_INTENTS = {
    "create_task", "start_task", "pause_task", "finish_task", "add_note",
    "report_blocker", "resume_task", "unblock_task", "change_priority",
    "reassign_task", "queue_task",
}


def chat_endpoint() -> tuple[str, str, str] | None:
    if settings.xai_api_key:
        return "https://api.x.ai/v1/chat/completions", settings.xai_api_key, settings.xai_model or "grok-4-fast"
    if settings.openai_api_key:
        return "https://api.openai.com/v1/chat/completions", settings.openai_api_key, settings.openai_model or "gpt-4o-mini"
    return None


def openai_http_client(timeout: float, url: str = "https://api.openai.com/") -> httpx.Client:
    """httpx client for OpenAI calls; routes via OPENAI_PROXY_URL only for api.openai.com."""
    proxy = settings.openai_proxy_url if url.startswith("https://api.openai.com/") else ""
    return httpx.Client(timeout=timeout, proxy=proxy or None)


def complete_chat(
    messages: list[dict],
    *,
    json_object: bool = False,
    temperature: float | None = None,
    timeout: float = 40,
) -> str | None:
    cfg = chat_endpoint()
    if not cfg:
        return None
    url, key, model = cfg
    payload: dict[str, Any] = {"model": model, "messages": messages}
    if json_object:
        payload["response_format"] = {"type": "json_object"}
    if temperature is not None:
        payload["temperature"] = temperature
    with openai_http_client(timeout, url) as client:
        res = client.post(url, headers={"Authorization": f"Bearer {key}"}, json=payload)
        res.raise_for_status()
        return (res.json()["choices"][0]["message"]["content"] or "").strip()



def _rule_assistant(prompt: str, work: dict | None = None) -> dict[str, Any]:
    utterance = extract_user_utterance(prompt or "")
    if work:
        grounded = answer_from_context(classify_intent(utterance), work)
        if grounded:
            return grounded
    text = utterance or (prompt or "")
    action = "none"
    params: dict[str, Any] = {}
    response = "در خدمتم. می‌توانم وضعیت تیم، پیگیری فروش، وظایف باز یا خلاصه امروز را بگویم."
    people = (work or {}).get("people") or []

    intent = classify_intent(text)
    named = parse_named_task(text)
    if intent == "list_delayed":
        action = "list_delayed"
        response = "وظایف با تأخیر را برایتان استخراج کردم."
    elif intent == "list_tasks":
        action = "list_tasks"
        response = "فهرست وظایف فعلی آماده است."
    elif intent == "start_task":
        action = "start_task"
        if named:
            params["title"] = named
        response = "اگر وظیفه مشخص باشد آن را شروع می‌کنم."
    elif intent == "resume_task":
        action = "resume_task"
        if named:
            params["title"] = named
        response = "وظیفه متوقف‌شده را ادامه می‌دهم."
    elif intent == "pause_task":
        action = "pause_task"
        params["reason"] = "Other"
        if named:
            params["title"] = named
        response = "وظیفه فعال را متوقف می‌کنم."
    elif intent == "finish_task":
        action = "finish_task"
        if named:
            params["title"] = named
        response = "وظیفه را تکمیل می‌کنم."
    elif intent == "report_blocker":
        action = "report_blocker"
        if named:
            params["title"] = named
        params["note"] = text[-200:]
        response = "مسدودی ثبت می‌شود."
    elif intent == "unblock_task":
        action = "unblock_task"
        if named:
            params["title"] = named
        response = "مسدودی برداشته می‌شود."
    elif intent == "change_priority":
        action = "change_priority"
        if named:
            params["title"] = named
        created = parse_create_params(text, people)
        params["priority"] = created.get("priority") or "High"
        response = "اولویت وظیفه به‌روز می‌شود."
    elif intent == "add_note":
        action = "add_note"
        if named:
            params["title"] = named
        note = re.sub(r"^.*?(?:یادداشت)\s*(?:اضافه کن|ثبت کن|بنویس)?\s*(?:که|:)?\s*", "", text).strip()
        params["note"] = (note or text)[-400:]
        response = "یادداشت به وظیفه اضافه می‌شود."
    elif intent == "reassign_task":
        action = "reassign_task"
        if named:
            params["title"] = named
        created = parse_create_params(text, people)
        if created.get("assigned_to_id"):
            params["assigned_to_id"] = created["assigned_to_id"]
            params["assigned_to_name"] = created.get("assigned_to_name")
        response = "مسئول وظیفه تغییر می‌کند."
    elif intent == "queue_task":
        action = "queue_task"
        if named:
            params["title"] = named
        response = "وظیفه به صف انجام برمی‌گردد."
    elif intent == "summarize_day":
        action = "summarize_day"
        response = "خلاصه روز بر اساس داده‌های ثبت‌شده آماده است."
    elif intent == "create_task":
        action = "create_task"
        params = parse_create_params(text, people)
        response = f"کارت وظیفه «{params.get('title') or 'جدید'}» را آماده کردم. پس از بررسی تأیید کنید."
    return {"response": response, "action": action, "action_params": params}


async def invoke_llm(args: dict) -> Any:
    prompt = args.get("prompt") or args.get("messages") or ""
    if isinstance(prompt, list):
        prompt = "\n".join(str(m.get("content", m)) for m in prompt)
    work = args.get("_work_context") if isinstance(args.get("_work_context"), dict) else None
    utterance = extract_user_utterance(str(prompt))
    intent = classify_intent(utterance)
    if work:
        grounded = answer_from_context(intent, work)
        if grounded:
            return grounded
    if intent in TASK_INTENTS:
        return _rule_assistant(utterance, work)
    schema = args.get("response_json_schema")
    if chat_endpoint():
        try:
            system = "You are SHATOU FLOW, a Persian enterprise work assistant. Reply in Persian."
            if work:
                system += (
                    " Use ONLY the live snapshot in the user message. Do not invent tasks or follow-ups. "
                    "If a list is empty, say it is not registered. Do not suggest creating a task unless the user asked to create one. "
                    "For sales/clinic follow-ups, never treat them as tasks."
                )
            if schema:
                system += " Return valid JSON matching the provided schema. Keys: " + ", ".join(schema.get("properties", {}).keys() if isinstance(schema, dict) else [])
            content = complete_chat(
                [{"role": "system", "content": system}, {"role": "user", "content": str(prompt)}],
                json_object=bool(schema),
            )
            if not content:
                raise RuntimeError("empty llm")
            if schema:
                parsed = json.loads(content)
                if isinstance(schema, dict) and schema.get("required"):
                    missing = [k for k in schema["required"] if k not in parsed]
                    if missing:
                        parsed = _rule_assistant(str(prompt), work)
                if work and classify_intent(utterance) in {
                    "team_summary", "list_followups", "list_delayed", "list_tasks",
                    "summarize_day", "howto_clinic", "howto_order",
                }:
                    parsed["action"] = "none"
                return parsed
            return {"response": content, "action": "none", "action_params": {}}
        except Exception:
            pass
    if schema:
        return _rule_assistant(str(prompt), work)
    result = _rule_assistant(str(prompt), work)
    return result["response"]


POLISH_SYSTEM = (
    "تو ویرایشگر رونوشت گفتار فارسی هستی. متن ورودی، خروجی تبدیل گفتار به متن است. "
    "آن را با کمترین تغییر مرتب و خوانا کن: علائم نگارشی بگذار، فاصله‌ها را درست کن، "
    "غلط املایی واضح را اصلاح کن. معنی، ترتیب جمله‌ها و واژه‌های گوینده را عوض نکن. "
    "چیزی اضافه نکن و توضیح نده. فقط متن نهایی را برگردان."
)


def _polish_transcript(raw: str) -> str:
    text = (raw or "").strip()
    if not text or not chat_endpoint():
        return text
    try:
        polished = complete_chat(
            [{"role": "system", "content": POLISH_SYSTEM}, {"role": "user", "content": text}],
            temperature=0.1,
        )
        return polished or text
    except Exception:
        return text


def transcribe_audio_bytes(content: bytes, filename: str = "voice.webm", mime: str = "") -> dict:
    if not content:
        from .auth import FnError
        raise FnError("فایل صوتی خالی است", 400)
    if not settings.openai_api_key:
        from .auth import FnError
        raise FnError("سرویس تبدیل گفتار پیکربندی نشده است", 503)
    name = filename or "voice.webm"
    mime_type = mime or "application/octet-stream"
    with openai_http_client(90) as client:
        res = client.post(
            "https://api.openai.com/v1/audio/transcriptions",
            headers={"Authorization": f"Bearer {settings.openai_api_key}"},
            files={"file": (name, content, mime_type)},
            data={
                "model": settings.openai_stt_model or "gpt-4o-mini-transcribe",
                "language": "fa",
            },
        )
        if res.status_code >= 400:
            from .auth import FnError
            raise FnError("تبدیل گفتار ناموفق بود. دوباره تلاش کنید.", 502)
        raw = (res.json().get("text") or "").strip()
    transcript = _polish_transcript(raw)
    return {"transcript": transcript, "text": transcript, "raw": raw}
