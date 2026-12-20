from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, Query, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response as RawResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from .config import settings
from .core.deps import (
    check_login_rate,
    clear_session_cookie,
    current_employee,
    optional_employee,
    record_failed_login,
    set_session_cookie,
)
from .core.sessions import COOKIE_NAME, get_employee_by_token, revoke_session
from .db import Base, SessionLocal, engine, get_db
from .domains import crm, time_ledger
from .engine import (
    ENTITY_MODELS,
    entity_create,
    entity_delete,
    entity_delete_many,
    entity_get,
    entity_list,
    entity_update,
    entity_update_many,
)
from .models import Conversation, Employee, Task, TaskFile
from .realtime import hub
from .schema_evolve import evolve_crm_schema
from .services.report_text import normalize_daily_report_texts
from .seed import seed_if_needed
from .serialize import sanitize_employee, to_dict
from .services.attachments import router as attachments_router
from .services.calendar_done import router as calendar_done_router
from .services.calendar_team import router as calendar_team_router
from .services.agents import add_message, create_conversation, get_conversation, list_conversations
from .services.auth import FnError, handle_employee_auth
from .services.files import delete_stored, resolve_stored, save_avatar_webp, save_upload, stored_name_from_url
from .services.jobs import auto_mark_delayed, deadline_notifications, same_day_reminders
from .services.lifecycle import handle_lifecycle
from .services.llm import invoke_llm, transcribe_audio_bytes
from .services.grok_mcp import handle_mcp, oauth_protected_resource
from .services.presence import handle_presence
from .services.reports import build_team_activity, export_excel_bytes, generate_html_report
from .services.sop import save_sop, sop_for, sop_home
from .timeutil import utcnow


def _fn_error_response(exc: FnError):
    return JSONResponse({"error": exc.message, "detail": exc.message}, status_code=exc.status)


def _auth_form_error(exc: FnError):
    # CDN replaces 4xx JSON with an HTML error page, so login/register
    # business errors must go out as 200 with an error field.
    return JSONResponse({"ok": False, "error": exc.message, "detail": exc.message}, status_code=200)


_main_loop: asyncio.AbstractEventLoop | None = None


def _run_scheduled_jobs() -> None:
    db = SessionLocal()
    try:
        auto_mark_delayed(db)
        deadline_notifications(db)
        same_day_reminders(db)
        db.commit()
    except Exception:
        db.rollback()
    finally:
        db.close()


async def _scheduler():
    while True:
        await asyncio.sleep(60)
        await asyncio.to_thread(_run_scheduled_jobs)


def _schedule_coro(coro) -> None:
    loop = _main_loop
    if loop is None or loop.is_closed():
        coro.close()
        return
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        loop.create_task(coro)
    else:
        asyncio.run_coroutine_threadsafe(coro, loop)


def _schedule_task_changed(op: str, data=None) -> None:
    payload = {"type": "task.changed", "op": op}
    if isinstance(data, dict) and data.get("id"):
        payload["id"] = data["id"]
        if data.get("status"):
            payload["status"] = data["status"]
    _schedule_coro(hub.broadcast(payload))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _main_loop
    _main_loop = asyncio.get_running_loop()
    Base.metadata.create_all(bind=engine)
    evolve_crm_schema(engine)
    db = SessionLocal()
    try:
        if settings.should_seed:
            seed_if_needed(db)
            db.commit()
        auto_mark_delayed(db)
        db.commit()
        normalize_daily_report_texts(db)
        db.commit()
    finally:
        db.close()
    task = asyncio.create_task(_scheduler())
    yield
    task.cancel()
    _main_loop = None


app = FastAPI(title="SHATOU FLOW API", lifespan=lifespan)
app.include_router(attachments_router)
app.include_router(calendar_done_router)
app.include_router(calendar_team_router)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.origins or ["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

settings.uploads_dir.mkdir(parents=True, exist_ok=True)
settings.reports_dir.mkdir(parents=True, exist_ok=True)


@app.exception_handler(FnError)
async def fn_error_handler(_request: Request, exc: FnError):
    return _fn_error_response(exc)


@app.get("/api/health")
def health():
    db_ok = False
    try:
        db = SessionLocal()
        db.execute(__import__("sqlalchemy").text("SELECT 1"))
        db.close()
        db_ok = True
    except Exception:
        db_ok = False
    uploads_ok = settings.uploads_dir.exists()
    return {
        "ok": db_ok and uploads_ok,
        "name": settings.app_name,
        "name_fa": settings.app_name_fa,
        "env": settings.app_env,
        "db": db_ok,
        "uploads": uploads_ok,
        "time": utcnow().isoformat(),
        "assistant_version": __import__("app.services.assistant_nlu", fromlist=["VERSION"]).VERSION,
    }


@app.get("/.well-known/oauth-protected-resource")
@app.get("/.well-known/oauth-protected-resource/mcp")
def mcp_protected_resource():
    return oauth_protected_resource()


@app.api_route("/api/mcp", methods=["GET", "POST"])
@app.api_route("/mcp", methods=["GET", "POST"])
async def grok_mcp(request: Request, db: Session = Depends(get_db)):
    return await handle_mcp(request, db)


def _actor(request: Request, db: Session, body: dict | None = None) -> Employee:
    emp = get_employee_by_token(db, request.cookies.get(COOKIE_NAME))
    if not emp:
        raise FnError("Unauthorized", 401)
    return emp


@app.post("/api/v1/auth/login")
def api_login(body: dict, request: Request, response: Response, db: Session = Depends(get_db)):
    ip = request.client.host if request.client else "unknown"
    try:
        check_login_rate(ip)
        result = handle_employee_auth(db, {
            **body,
            "action": "login",
            "_ua": request.headers.get("user-agent", ""),
            "_ip": ip,
        })
    except FnError as e:
        if e.status in (401, 403):
            record_failed_login(ip)
        return _auth_form_error(e)
    token = result.pop("_session_token", None)
    if token:
        set_session_cookie(response, token)
    return result


@app.post("/api/v1/auth/logout")
def api_logout(request: Request, response: Response, db: Session = Depends(get_db)):
    revoke_session(db, request.cookies.get(COOKIE_NAME))
    clear_session_cookie(response)
    return {"ok": True}


@app.get("/api/v1/auth/me")
def api_me(employee: Employee = Depends(current_employee)):
    return {"employee": sanitize_employee(employee)}


@app.post("/api/v1/auth/avatar")
async def upload_avatar(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)):
    actor = _actor(request, db)
    content = await file.read()
    saved = save_avatar_webp(content, file.filename or "photo", file.content_type or "")
    old_name = stored_name_from_url(actor.avatar_url)
    actor.avatar_url = saved["file_url"]
    actor.version = (actor.version or 1) + 1
    db.flush()
    if old_name and old_name != saved["stored_name"]:
        delete_stored(old_name)
    _broadcast_avatar(actor)
    return {"employee": sanitize_employee(actor)}


@app.delete("/api/v1/auth/avatar")
def delete_avatar(request: Request, db: Session = Depends(get_db)):
    actor = _actor(request, db)
    old_name = stored_name_from_url(actor.avatar_url)
    actor.avatar_url = ""
    actor.version = (actor.version or 1) + 1
    db.flush()
    if old_name:
        delete_stored(old_name)
    _broadcast_avatar(actor)
    return {"employee": sanitize_employee(actor)}


def _broadcast_avatar(actor: Employee) -> None:
    _schedule_coro(hub.broadcast({
        "type": "avatar.changed",
        "user_id": actor.id,
        "avatar_url": actor.avatar_url or "",
    }))


@app.post("/api/functions/{name}")
def invoke_function(name: str, body: dict, request: Request, response: Response, db: Session = Depends(get_db)):
    try:
        public = {"login", "checkEmail", "register", "requestPasswordReset", "resetPasswordWithCode", "checkSetup", "setup"}
        actor = None
        if name == "employeeAuth" and (body or {}).get("action") in public:
            if (body or {}).get("action") in {"login", "resetPasswordWithCode"}:
                ip = request.client.host if request.client else "unknown"
                check_login_rate(ip)
                try:
                    result = handle_employee_auth(db, {
                        **body,
                        "_ua": request.headers.get("user-agent", ""),
                        "_ip": ip,
                    })
                except FnError as e:
                    if e.status in (401, 403) and (body or {}).get("action") == "login":
                        record_failed_login(ip)
                    if (body or {}).get("action") == "login":
                        return _auth_form_error(e)
                    raise
                token = result.pop("_session_token", None)
                if token:
                    set_session_cookie(response, token)
                return result
            if (body or {}).get("action") == "register":
                try:
                    return handle_employee_auth(db, body)
                except FnError as e:
                    return _auth_form_error(e)
            return handle_employee_auth(db, body)
        actor = _actor(request, db, body)
        if name == "employeeAuth":
            return handle_employee_auth(db, body, actor=actor)
        if name == "taskLifecycle":
            result = handle_lifecycle(db, body, actor=actor)
            db.commit()
            _schedule_task_changed("lifecycle", result.get("task"))
            return result
        if name == "assistantCommand":
            from .engine import _ping_users
            from .services.voice_commands import handle_assistant_command
            result = handle_assistant_command(db, body, actor)
            if result.get("created"):
                db.commit()
                _ping_users(set(result.get("notified") or []))
                _schedule_task_changed("create")
            return result
        if name == "teamPresence":
            return handle_presence(db, body, actor=actor)
        if name == "generateHtmlReport":
            return generate_html_report(db, body, actor=actor)
        if name == "getTeamActivityReport":
            return build_team_activity(db, body, actor=actor)
        if name == "listUsers":
            from .services.auth import _list_all_employees
            listed = _list_all_employees(db, {"employee_id": actor.id})
            return {"users": listed.get("employees") or []}
        if name == "transcribePersian":
            import base64
            content = b""
            filename = (body or {}).get("filename") or "voice.webm"
            mime = (body or {}).get("mime") or ""
            b64 = (body or {}).get("audio_base64") or ""
            audio_url = (body or {}).get("audio_url") or ""
            if b64:
                if "," in b64[:100]:
                    b64 = b64.split(",", 1)[1]
                try:
                    content = base64.b64decode(b64)
                except Exception:
                    raise FnError("فایل صوتی نامعتبر است", 400)
            elif audio_url:
                stored = str(audio_url).rstrip("/").split("/")[-1]
                path = resolve_stored(stored)
                if not path:
                    raise FnError("فایل صوتی یافت نشد", 404)
                content = path.read_bytes()
                filename = stored
            else:
                raise FnError("فایل صوتی ارسال نشده است", 400)
            return transcribe_audio_bytes(content, filename, mime)
        if name == "googleCalendarSync":
            return {"ok": False, "synced": 0, "message": "اتصال تقویم هنوز پیکربندی نشده است."}
        if name == "lockHistoricalReports":
            return handle_employee_auth(db, {**body, "action": "lockHistoricalReports"}, actor=actor)
        if name in {"autoMarkDelayed", "deadlineNotifications"}:
            if actor.role not in {"admin", "super_admin"}:
                raise FnError("Forbidden", 403)
            if name == "autoMarkDelayed":
                return {"updated": auto_mark_delayed(db)}
            return {"created": deadline_notifications(db)}
        if name == "inviteTeamMember":
            return handle_employee_auth(db, {**body, "action": "addEmployee"}, actor=actor)
        raise FnError("Unknown function: " + name, 404)
    except FnError as e:
        return _fn_error_response(e)


@app.post("/api/v1/entities/{name}/{operation}")
def entity_api(name: str, operation: str, body: dict, request: Request, db: Session = Depends(get_db)):
    if name not in ENTITY_MODELS:
        raise FnError("Unknown entity: " + name, 400)
    actor = _actor(request, db)
    args = body.get("args") or body
    if operation == "list":
        return entity_list(db, name, actor, args.get("sort"), args.get("limit"))
    if operation == "filter":
        return entity_list(db, name, actor, args.get("sort"), args.get("limit"), args.get("query") or {})
    if operation == "get":
        return entity_get(db, name, actor, args.get("id"))
    if operation == "create":
        created = entity_create(db, name, actor, args.get("data") or args)
        db.commit()
        if name in {"Task", "TaskComment", "TaskCollaborator", "TaskStage"}:
            _schedule_task_changed("create", created if name == "Task" else {"id": (created or {}).get("task_id")})
        else:
            _schedule_coro(hub.send_user(actor.id, {"type": "entity.created", "entity": name}))
        return created
    if operation == "update":
        updated = entity_update(db, name, actor, args.get("id"), args.get("data") or {})
        db.commit()
        if name in {"Task", "TaskComment", "TaskCollaborator", "TaskStage"}:
            _schedule_task_changed("update", updated if name == "Task" else {"id": (updated or {}).get("task_id")})
        else:
            _schedule_coro(hub.send_user(actor.id, {"type": "entity.updated", "entity": name}))
        return updated
    if operation == "delete":
        ident = args.get("id")
        ok = entity_delete(db, name, actor, ident)
        db.commit()
        if name == "Task":
            _schedule_task_changed("delete", {"id": ident})
        return ok
    if operation == "updateMany":
        return entity_update_many(db, name, actor, args.get("query") or {}, args.get("update") or {})
    if operation == "deleteMany":
        return entity_delete_many(db, name, actor, args.get("query") or {})
    if operation == "schema":
        return {"name": name}
    raise FnError("Unknown operation", 400)


@app.post("/api/proxy")
async def proxy_removed():
    return JSONResponse({"error": "این درگاه حذف شده است. از /api/v1 استفاده کنید."}, status_code=410)


@app.post("/api/agents/conversations")
def api_create_conv(body: dict, request: Request, db: Session = Depends(get_db)):
    user = _actor(request, db)
    return create_conversation(db, user, body)


@app.get("/api/agents/conversations")
def api_list_conv(request: Request, agent_name: str = "report_agent", db: Session = Depends(get_db)):
    user = _actor(request, db)
    return list_conversations(db, user, agent_name)


@app.get("/api/agents/conversations/{conv_id}")
def api_get_conv(conv_id: str, request: Request, db: Session = Depends(get_db)):
    user = _actor(request, db)
    data = get_conversation(db, conv_id)
    if data.get("user_id") != user.id and user.role not in {"admin", "super_admin"}:
        raise FnError("Forbidden", 403)
    return data


@app.post("/api/agents/conversations/{conv_id}/messages")
def api_add_msg(conv_id: str, body: dict, request: Request, db: Session = Depends(get_db)):
    user = _actor(request, db)
    conv = db.get(Conversation, conv_id)
    if not conv or (conv.user_id != user.id and user.role not in {"admin", "super_admin"}):
        raise FnError("Forbidden", 403)
    return add_message(db, user, conv, body)


@app.post("/api/uploads")
async def upload(request: Request, file: UploadFile = File(...), db: Session = Depends(get_db)):
    _actor(request, db)
    content = await file.read()
    return save_upload(content, file.filename or "upload", file.content_type or "")


@app.get("/api/v1/files/{stored_name}")
def download_file(stored_name: str, request: Request, db: Session = Depends(get_db)):
    actor = _actor(request, db)
    rec = db.query(TaskFile).filter(TaskFile.stored_name == stored_name).first()
    if rec:
        task = db.get(Task, rec.task_id) if rec.task_id else None
        if task:
            from .services.lifecycle import can_view_task
            if not can_view_task(db, actor, task) and rec.uploaded_by != actor.id:
                raise FnError("Forbidden", 403)
    path = resolve_stored(stored_name)
    if not path:
        raise FnError("فایل یافت نشد", 404)
    media_type = "image/webp" if path.suffix.lower() == ".webp" else None
    return FileResponse(path, media_type=media_type)


@app.get("/api/v1/sop")
def api_sop_home(request: Request, db: Session = Depends(get_db)):
    return sop_home(db, _actor(request, db))


@app.get("/api/v1/sop/{employee_id}")
def api_sop_one(employee_id: str, request: Request, db: Session = Depends(get_db)):
    return sop_for(db, _actor(request, db), employee_id)


@app.put("/api/v1/sop/{employee_id}")
def api_sop_save(employee_id: str, body: dict, request: Request, db: Session = Depends(get_db)):
    return save_sop(db, _actor(request, db), employee_id, body or {})


@app.get("/api/v1/reports/download/{filename}")
def download_report(filename: str, request: Request, db: Session = Depends(get_db)):
    actor = _actor(request, db)
    if actor.role not in {"manager", "admin", "super_admin", "viewer"}:
        raise FnError("Forbidden", 403)
    if "/" in filename or ".." in filename:
        raise FnError("نام فایل نامعتبر است", 400)
    path = settings.reports_dir / filename
    if not path.exists():
        raise FnError("گزارش یافت نشد", 404)
    media_type = "text/html; charset=utf-8" if path.suffix.lower() == ".html" else None
    return FileResponse(
        path,
        media_type=media_type,
        filename=filename,
        content_disposition_type="attachment",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/v1/reports/excel")
def download_excel(request: Request, db: Session = Depends(get_db)):
    actor = _actor(request, db)
    data = build_team_activity(db, {"mode": "today"}, actor=actor)
    content = export_excel_bytes(data)
    return RawResponse(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": "attachment; filename=shatouflow-report.xlsx",
            "Cache-Control": "no-store",
        },
    )


@app.get("/api/v1/crm/catalog")
def api_crm_catalog(request: Request, db: Session = Depends(get_db)):
    _actor(request, db)
    return crm.get_catalog()


@app.get("/api/v1/customers/export.xlsx")
def api_export_customers(request: Request, db: Session = Depends(get_db)):
    content = crm.export_customers_xlsx(db, _actor(request, db))
    return RawResponse(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": "attachment; filename*=UTF-8''%D9%BE%D8%B2%D8%B4%DA%A9%D8%A7%D9%86-%D9%88-%DA%A9%D9%84%DB%8C%D9%86%DB%8C%DA%A9%E2%80%8C%D9%87%D8%A7.xlsx"},
    )


@app.get("/api/v1/customers")
def api_customers(request: Request, q: str = "", kind: str = "", brand: str = "", db: Session = Depends(get_db)):
    return crm.list_customers(db, _actor(request, db), q, kind, brand)


@app.post("/api/v1/customers")
def api_create_customer(body: dict, request: Request, db: Session = Depends(get_db)):
    return crm.create_customer(db, _actor(request, db), body)


@app.get("/api/v1/customers/{ident}")
def api_get_customer(ident: str, request: Request, db: Session = Depends(get_db)):
    return crm.get_customer(db, _actor(request, db), ident)


@app.patch("/api/v1/customers/{ident}")
def api_patch_customer(ident: str, body: dict, request: Request, db: Session = Depends(get_db)):
    return crm.update_customer(db, _actor(request, db), ident, body)


@app.get("/api/v1/customers/{ident}/report")
def api_customer_report(ident: str, request: Request, db: Session = Depends(get_db)):
    return crm.customer_report(db, _actor(request, db), ident)


@app.get("/api/v1/orders")
def api_orders(request: Request, customer_id: str | None = None, db: Session = Depends(get_db)):
    return crm.list_orders(db, _actor(request, db), customer_id)


@app.post("/api/v1/orders")
def api_create_order(body: dict, request: Request, db: Session = Depends(get_db)):
    return crm.create_order(db, _actor(request, db), body)


@app.patch("/api/v1/orders/{ident}")
def api_patch_order(ident: str, body: dict, request: Request, db: Session = Depends(get_db)):
    return crm.update_order(db, _actor(request, db), ident, body)


@app.get("/api/v1/follow-ups")
def api_followups(request: Request, scope: str = "today", db: Session = Depends(get_db)):
    return crm.list_follow_ups(db, _actor(request, db), scope)


@app.get("/api/v1/follow-ups/daily-report")
def api_followups_daily_report(
    request: Request,
    date: str = "",
    subject_id: str = "",
    db: Session = Depends(get_db),
):
    return crm.daily_follow_report(db, _actor(request, db), date or None, subject_id or None)


@app.get("/api/v1/follow-ups/export.xlsx")
def api_export_followups(
    request: Request,
    date: str = "",
    subject_id: str = "",
    db: Session = Depends(get_db),
):
    from urllib.parse import quote

    from .timeutil import fa_jalali_date

    actor = _actor(request, db)
    content = crm.export_follow_ups_xlsx(db, actor, date or None, subject_id or None)
    _, start, _ = crm._tehran_day_bounds(date or None)
    filename = f"پیگیری-{fa_jalali_date(start)}.xlsx"
    return RawResponse(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}",
            "Cache-Control": "no-store",
        },
    )


@app.post("/api/v1/follow-ups")
def api_create_followup(body: dict, request: Request, db: Session = Depends(get_db)):
    return crm.create_follow_up(db, _actor(request, db), body)


@app.patch("/api/v1/follow-ups/{ident}")
def api_patch_followup(ident: str, body: dict, request: Request, db: Session = Depends(get_db)):
    return crm.update_follow_up(db, _actor(request, db), ident, body)


@app.delete("/api/v1/follow-ups/{ident}")
def api_delete_followup(ident: str, request: Request, db: Session = Depends(get_db)):
    return crm.delete_follow_up(db, _actor(request, db), ident)


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket):
    db = SessionLocal()
    try:
        token = websocket.cookies.get(COOKIE_NAME)
        emp = get_employee_by_token(db, token)
        if not emp:
            await websocket.close(code=4401)
            return
        user_id = emp.id
    finally:
        db.close()
    await hub.connect(user_id, websocket)
    try:
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=25)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "ping"})
    except WebSocketDisconnect:
        await hub.disconnect(user_id, websocket)
    except Exception:
        await hub.disconnect(user_id, websocket)


@app.get("/api/live/overview")
def live_overview(request: Request, db: Session = Depends(get_db)):
    actor = _actor(request, db)
    return handle_presence(db, {"action": "getTeamPresence"}, actor=actor)


@app.post("/api/v1/assistant/tasks/batch/preview")
def api_task_batch_preview(body: dict, request: Request, db: Session = Depends(get_db)):
    from .services.task_batch import build_preview
    actor = _actor(request, db)
    result = build_preview(db, actor, str((body or {}).get("text") or ""), confirmation_id=str((body or {}).get("confirmation_id") or ""))
    db.commit()
    return result


@app.post("/api/v1/assistant/tasks/batch/commit")
def api_task_batch_commit(body: dict, request: Request, db: Session = Depends(get_db)):
    from .engine import _ping_users
    from .services.task_batch import commit_batch
    actor = _actor(request, db)
    selected = (body or {}).get("selected", None)
    result = commit_batch(
        db, actor, str((body or {}).get("confirmation_id") or ""), selected, (body or {}).get("tasks"),
    )
    db.commit()
    if result.get("notified"):
        _ping_users(set(result["notified"]))
        _schedule_task_changed("create")
    return result


@app.post("/api/v1/assistant/understand")
def api_assistant_understand(body: dict, request: Request, db: Session = Depends(get_db)):
    from .services.assistant_nlu import understand
    actor = _actor(request, db)
    result = understand(db, actor, str((body or {}).get("text") or ""), str((body or {}).get("confirmation_id") or ""))
    db.commit()
    return result


@app.post("/api/v1/assistant/brand-interest/commit")
def api_assistant_brand_commit(body: dict, request: Request, db: Session = Depends(get_db)):
    from .services.assistant_nlu import commit_brand
    actor = _actor(request, db)
    result = commit_brand(db, actor, str((body or {}).get("confirmation_id") or ""), bool((body or {}).get("confirm", True)))
    db.commit()
    return result


@app.post("/api/v1/llm")
async def api_llm(body: dict, request: Request, db: Session = Depends(get_db)):
    actor = _actor(request, db)
    payload = dict(body or {})
    if payload.get("include_work_context"):
        from .services.assistant_context import build_work_context, format_work_block
        work = build_work_context(db, actor)
        payload["_work_context"] = work
        prefix = format_work_block(work)
        payload["prompt"] = prefix + "\n\n" + str(payload.get("prompt") or "")
    return await invoke_llm(payload)
