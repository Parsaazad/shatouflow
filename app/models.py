from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from .db import Base
from .timeutil import utcnow


def uid() -> str:
    return str(uuid.uuid4())


class TimestampMixin:
    created_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    updated_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)


class Employee(TimestampMixin, Base):
    __tablename__ = "employees"
    __table_args__ = (
        Index("ix_employees_email", "email", unique=True),
        Index("ix_employees_manager", "manager_id"),
        Index("ix_employees_dept_role", "department", "role"),
        CheckConstraint("role IN ('super_admin','admin','manager','user','viewer')", name="ck_employee_role"),
        CheckConstraint("status IN ('active','pending_approval','suspended')", name="ck_employee_status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    full_name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(255))
    password: Mapped[str] = mapped_column(String(512))
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=True)
    role: Mapped[str] = mapped_column(String(32), default="user", index=True)
    department: Mapped[str] = mapped_column(String(80), default="")
    job_title: Mapped[str] = mapped_column(String(120), default="")
    job_scope: Mapped[str] = mapped_column(Text, default="")
    city: Mapped[str] = mapped_column(String(80), default="")
    manager_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)
    additional_role: Mapped[str] = mapped_column(String(120), default="")
    personal_link: Mapped[str] = mapped_column(String(80), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    mobile: Mapped[str] = mapped_column(String(40), default="")
    avatar_url: Mapped[str] = mapped_column(String(500), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    account_type: Mapped[str] = mapped_column(String(80), default="کارمند سازمانی")
    status: Mapped[str] = mapped_column(String(32), default="active", index=True)
    last_login_at: Mapped[str] = mapped_column(String(40), default="")
    approved_at: Mapped[str] = mapped_column(String(40), default="")
    approved_by: Mapped[str] = mapped_column(String(200), default="")
    reset_code: Mapped[str] = mapped_column(String(20), default="")
    reset_code_expires_at: Mapped[str] = mapped_column(String(40), default="")
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    permissions: Mapped[list] = mapped_column(JSON, default=list)
    sop_overview: Mapped[str] = mapped_column(Text, default="")
    sop_items: Mapped[str] = mapped_column(Text, default="[]")
    sop_updated_at: Mapped[str] = mapped_column(String(40), default="")
    sop_updated_by: Mapped[str] = mapped_column(String(200), default="")


class RegistrationWatch(TimestampMixin, Base):
    __tablename__ = "registration_watches"
    __table_args__ = (Index("ix_reg_watch_employee", "employee_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    employee_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AuthSession(TimestampMixin, Base):
    __tablename__ = "auth_sessions"
    __table_args__ = (Index("ix_sessions_employee", "employee_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    employee_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    user_agent: Mapped[str] = mapped_column(String(300), default="")
    ip: Mapped[str] = mapped_column(String(80), default="")


class Folder(TimestampMixin, Base):
    __tablename__ = "folders"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(200))
    creator_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True)
    creator_name: Mapped[str] = mapped_column(String(200), default="")
    color: Mapped[str] = mapped_column(String(32), default="blue")
    icon: Mapped[str] = mapped_column(String(40), default="Folder")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_shared: Mapped[bool] = mapped_column(Boolean, default=False)


class Task(TimestampMixin, Base):
    __tablename__ = "tasks"
    __table_args__ = (
        Index("ix_tasks_assignee_status", "assigned_to_id", "status"),
        Index("ix_tasks_creator", "creator_id"),
        Index("ix_tasks_dept_status", "department", "status"),
        Index("ix_tasks_deadline", "deadline"),
        Index("ix_tasks_folder", "folder_id"),
        CheckConstraint(
            "status IN ('To Do','In Progress','Paused','Blocked','Done')",
            name="ck_task_status",
        ),
        CheckConstraint(
            "priority IN ('Low','Medium','High','Urgent','Critical')",
            name="ck_task_priority",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    title: Mapped[str] = mapped_column(String(400))
    description: Mapped[str] = mapped_column(Text, default="")
    creator_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)
    creator_name: Mapped[str] = mapped_column(String(200), default="")
    assigned_to_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)
    assigned_to_name: Mapped[str] = mapped_column(String(200), default="")
    department: Mapped[str] = mapped_column(String(80), default="")
    task_type: Mapped[str] = mapped_column(String(80), default="")
    priority: Mapped[str] = mapped_column(String(32), default="Medium")
    personal_priority: Mapped[str] = mapped_column(String(32), default="")
    deadline: Mapped[str] = mapped_column(String(40), default="")
    estimated_time: Mapped[float] = mapped_column(Float, default=0)
    actual_work_time: Mapped[float] = mapped_column(Float, default=0)
    pause_duration: Mapped[float] = mapped_column(Float, default=0)
    calendar_duration: Mapped[float] = mapped_column(Float, default=0)
    status: Mapped[str] = mapped_column(String(32), default="To Do")
    is_delayed: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    blocker_status: Mapped[bool] = mapped_column(Boolean, default=False)
    blocker_notes: Mapped[str] = mapped_column(Text, default="")
    pause_reasons: Mapped[list] = mapped_column(JSON, default=list)
    pause_count: Mapped[int] = mapped_column(Integer, default=0)
    attachments: Mapped[list] = mapped_column(JSON, default=list)
    voice_notes: Mapped[list] = mapped_column(JSON, default=list)
    comments: Mapped[list] = mapped_column(JSON, default=list)
    status_history: Mapped[list] = mapped_column(JSON, default=list)
    started_at: Mapped[str] = mapped_column(String(40), default="")
    finished_at: Mapped[str] = mapped_column(String(40), default="")
    timer_started_at: Mapped[str] = mapped_column(String(40), default="")
    pause_started_at: Mapped[str] = mapped_column(String(40), default="")
    progress: Mapped[float] = mapped_column(Float, default=0)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    folder_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("folders.id", ondelete="SET NULL"), nullable=True)
    google_event_id: Mapped[str] = mapped_column(String(120), default="")
    seen_at: Mapped[str] = mapped_column(String(40), default="")
    seen_by_name: Mapped[str] = mapped_column(String(200), default="")


class TimeEntry(TimestampMixin, Base):
    __tablename__ = "time_entries"
    __table_args__ = (
        Index("ix_time_task_kind", "task_id", "kind"),
        Index("ix_time_employee_started", "employee_id", "started_at"),
        # v6.5: one open work entry per employee *per task* (was: per employee),
        # so a person can run several task timers at the same time.
        Index(
            "uq_time_entries_open_work_task",
            "employee_id",
            "task_id",
            unique=True,
            sqlite_where=text("ended_at IS NULL AND kind = 'work'"),
            postgresql_where=text("ended_at IS NULL AND kind = 'work'"),
        ),
        CheckConstraint("kind IN ('work','pause','block')", name="ck_time_kind"),
        CheckConstraint("source IN ('server','quick_work','reassign')", name="ck_time_source"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=True, index=True)
    employee_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="work")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[float] = mapped_column(Float, default=0)
    source: Mapped[str] = mapped_column(String(24), default="server")
    note: Mapped[str] = mapped_column(Text, default="")


class TaskComment(TimestampMixin, Base):
    __tablename__ = "task_comments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    author_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)
    author_name: Mapped[str] = mapped_column(String(200), default="")
    content: Mapped[str] = mapped_column(Text)


class CommentReaction(TimestampMixin, Base):
    __tablename__ = "comment_reactions"
    __table_args__ = (UniqueConstraint("comment_id", "employee_id", "emoji", name="uq_comment_reaction"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    comment_id: Mapped[str] = mapped_column(String(36), ForeignKey("task_comments.id", ondelete="CASCADE"), index=True)
    employee_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"))
    emoji: Mapped[str] = mapped_column(String(32))


class TaskTemplate(TimestampMixin, Base):
    __tablename__ = "task_templates"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    title: Mapped[str] = mapped_column(String(400))
    description: Mapped[str] = mapped_column(Text, default="")
    task_type: Mapped[str] = mapped_column(String(80), default="")
    department: Mapped[str] = mapped_column(String(80), default="")
    priority: Mapped[str] = mapped_column(String(32), default="Medium")
    estimated_time: Mapped[float] = mapped_column(Float, default=0)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    icon: Mapped[str] = mapped_column(String(40), default="")
    category: Mapped[str] = mapped_column(String(80), default="")
    creator_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)


class ActivityLog(TimestampMixin, Base):
    __tablename__ = "activity_logs"
    __table_args__ = (Index("ix_activity_user_task", "user_id", "task_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    task_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    task_title: Mapped[str] = mapped_column(String(400), default="")
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    user_name: Mapped[str] = mapped_column(String(200), default="")
    action: Mapped[str] = mapped_column(String(80), index=True)
    details: Mapped[str] = mapped_column(Text, default="")
    department: Mapped[str] = mapped_column(String(80), default="")


class PauseLog(TimestampMixin, Base):
    __tablename__ = "pause_logs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    task_id: Mapped[str] = mapped_column(String(36), index=True)
    task_title: Mapped[str] = mapped_column(String(400), default="")
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    user_name: Mapped[str] = mapped_column(String(200), default="")
    department: Mapped[str] = mapped_column(String(80), default="")
    reason: Mapped[str] = mapped_column(String(120), default="")
    started_at: Mapped[str] = mapped_column(String(40), default="")
    ended_at: Mapped[str] = mapped_column(String(40), default="")
    duration: Mapped[float] = mapped_column(Float, default=0)


class Notification(TimestampMixin, Base):
    __tablename__ = "notifications"
    __table_args__ = (Index("ix_notif_user_read", "user_id", "read"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    message: Mapped[str] = mapped_column(Text, default="")
    type: Mapped[str] = mapped_column(String(40), default="info")
    is_urgent: Mapped[bool] = mapped_column(Boolean, default=False)
    read: Mapped[bool] = mapped_column(Boolean, default=False)
    task_id: Mapped[str] = mapped_column(String(36), default="")
    link: Mapped[str] = mapped_column(String(300), default="")


class WeeklySummary(TimestampMixin, Base):
    __tablename__ = "weekly_summaries"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    week_start: Mapped[str] = mapped_column(String(20), index=True)
    week_end: Mapped[str] = mapped_column(String(20))
    department: Mapped[str] = mapped_column(String(80), default="")
    report_content: Mapped[str] = mapped_column(Text, default="")
    total_tasks: Mapped[int] = mapped_column(Integer, default=0)
    completed_tasks: Mapped[int] = mapped_column(Integer, default=0)
    delayed_tasks: Mapped[int] = mapped_column(Integer, default=0)
    total_work_hours: Mapped[float] = mapped_column(Float, default=0)
    total_pause_hours: Mapped[float] = mapped_column(Float, default=0)
    productivity_ratio: Mapped[float] = mapped_column(Float, default=0)
    insights: Mapped[list] = mapped_column(JSON, default=list)
    recommendations: Mapped[list] = mapped_column(JSON, default=list)


class Conversation(TimestampMixin, Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    last_message_preview: Mapped[str] = mapped_column(String(400), default="")
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    last_message_at: Mapped[str] = mapped_column(String(40), default="")
    agent_name: Mapped[str] = mapped_column(String(80), default="", index=True)
    metadata_json: Mapped[dict] = mapped_column("metadata", JSON, default=dict)


class Message(TimestampMixin, Base):
    __tablename__ = "messages"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    conversation_id: Mapped[str] = mapped_column(String(36), ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(36), default="")
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text, default="")
    msg_type: Mapped[str] = mapped_column(String(40), default="text")
    task_data: Mapped[dict] = mapped_column(JSON, default=dict)
    card_status: Mapped[str] = mapped_column(String(32), default="")
    source: Mapped[str] = mapped_column(String(20), default="text")
    client_request_id: Mapped[str] = mapped_column(String(80), default="")
    tool_calls: Mapped[list] = mapped_column(JSON, default=list)


class GeneratedReport(TimestampMixin, Base):
    __tablename__ = "generated_reports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    creator_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True, index=True)
    creator_name: Mapped[str] = mapped_column(String(200), default="")
    subject_id: Mapped[str] = mapped_column(String(36), default="")
    subject_name: Mapped[str] = mapped_column(String(200), default="")
    title: Mapped[str] = mapped_column(String(400))
    range_label: Mapped[str] = mapped_column(String(200), default="")
    range_start: Mapped[str] = mapped_column(String(40), default="")
    range_end: Mapped[str] = mapped_column(String(40), default="")
    file_url: Mapped[str] = mapped_column(String(500), default="")
    total_tasks: Mapped[int] = mapped_column(Integer, default=0)
    completed_tasks: Mapped[int] = mapped_column(Integer, default=0)


class AuditLog(TimestampMixin, Base):
    __tablename__ = "audit_logs"
    __table_args__ = (Index("ix_audit_actor", "actor_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    actor_id: Mapped[str] = mapped_column(String(36), default="")
    actor_name: Mapped[str] = mapped_column(String(200), default="")
    actor_role: Mapped[str] = mapped_column(String(32), default="")
    action: Mapped[str] = mapped_column(String(80), index=True)
    entity_type: Mapped[str] = mapped_column(String(80), default="")
    entity_id: Mapped[str] = mapped_column(String(36), default="")
    entity_name: Mapped[str] = mapped_column(String(400), default="")
    details: Mapped[str] = mapped_column(Text, default="")
    severity: Mapped[str] = mapped_column(String(20), default="info")
    before_state: Mapped[dict] = mapped_column(JSON, default=dict)
    after_state: Mapped[dict] = mapped_column(JSON, default=dict)


class TaskCollaborator(TimestampMixin, Base):
    __tablename__ = "task_collaborators"
    __table_args__ = (
        UniqueConstraint("task_id", "user_id", name="uq_collab_task_user"),
        Index("ix_collab_task_user", "task_id", "user_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    task_title: Mapped[str] = mapped_column(String(400), default="")
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    user_name: Mapped[str] = mapped_column(String(200), default="")
    role: Mapped[str] = mapped_column(String(40), default="contributor")
    note: Mapped[str] = mapped_column(Text, default="")
    added_by: Mapped[str] = mapped_column(String(36), default="")
    added_by_name: Mapped[str] = mapped_column(String(200), default="")
    status: Mapped[str] = mapped_column(String(20), default="active")
    last_activity_at: Mapped[str] = mapped_column(String(40), default="")


class TaskFile(TimestampMixin, Base):
    __tablename__ = "task_files"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    task_title: Mapped[str] = mapped_column(String(400), default="")
    uploaded_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)
    uploaded_by_name: Mapped[str] = mapped_column(String(200), default="")
    file_url: Mapped[str] = mapped_column(String(500))
    stored_name: Mapped[str] = mapped_column(String(200), default="")
    filename: Mapped[str] = mapped_column(String(300))
    mime_type: Mapped[str] = mapped_column(String(120), default="")
    file_size: Mapped[int] = mapped_column(Integer, default=0)


class TaskStage(TimestampMixin, Base):
    __tablename__ = "task_stages"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300))
    notes: Mapped[str] = mapped_column(Text, default="")
    order_index: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="todo")
    planned_date: Mapped[str] = mapped_column(String(20), default="")
    completed_at: Mapped[str] = mapped_column(String(40), default="")
    created_by_id: Mapped[str] = mapped_column(String(36), default="")
    created_by_name: Mapped[str] = mapped_column(String(200), default="")


class TaskReadState(TimestampMixin, Base):
    __tablename__ = "task_read_states"
    __table_args__ = (UniqueConstraint("task_id", "user_id", name="uq_task_read"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    task_id: Mapped[str] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    last_read_at: Mapped[str] = mapped_column(String(40), default="")


class DailyWorkReport(TimestampMixin, Base):
    __tablename__ = "daily_work_reports"
    __table_args__ = (
        UniqueConstraint("user_id", "report_date", name="uq_dwr_user_date"),
        Index("ix_dwr_user_date", "user_id", "report_date"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    user_name: Mapped[str] = mapped_column(String(200), default="")
    department: Mapped[str] = mapped_column(String(80), default="")
    report_date: Mapped[str] = mapped_column(String(20), index=True)
    work_report_text: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(32), default="active")
    revision_number: Mapped[int] = mapped_column(Integer, default=1)
    is_historical_locked: Mapped[bool] = mapped_column(Boolean, default=False)
    locked_at: Mapped[str] = mapped_column(String(40), default="")
    locked_reason: Mapped[str] = mapped_column(String(200), default="")
    last_printed_at: Mapped[str] = mapped_column(String(40), default="")
    last_printed_by: Mapped[str] = mapped_column(String(200), default="")
    client_request_id: Mapped[str] = mapped_column(String(80), default="", index=True)


class QuickWork(TimestampMixin, Base):
    __tablename__ = "quick_works"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    task_id: Mapped[str] = mapped_column(String(36), default="")
    task_title: Mapped[str] = mapped_column(String(400), default="")
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    user_name: Mapped[str] = mapped_column(String(200), default="")
    department: Mapped[str] = mapped_column(String(80), default="")
    title: Mapped[str] = mapped_column(String(400))
    description: Mapped[str] = mapped_column(Text, default="")
    work_type: Mapped[str] = mapped_column(String(80), default="")
    for_whom: Mapped[str] = mapped_column(String(200), default="")
    started_at: Mapped[str] = mapped_column(String(40), default="")
    ended_at: Mapped[str] = mapped_column(String(40), default="")
    duration: Mapped[float] = mapped_column(Float, default=0)


class SyncState(TimestampMixin, Base):
    __tablename__ = "sync_states"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    sync_token: Mapped[str] = mapped_column(String(400), default="")
    provider: Mapped[str] = mapped_column(String(80), default="googlecalendar")


class UserPresence(TimestampMixin, Base):
    __tablename__ = "user_presence"
    __table_args__ = (Index("ix_presence_user", "user_id", unique=True),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"))
    user_name: Mapped[str] = mapped_column(String(200), default="")
    department: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(20), default="offline", index=True)
    visibility: Mapped[str] = mapped_column(String(20), default="visible")
    last_heartbeat_at: Mapped[str] = mapped_column(String(40), default="")
    last_meaningful_activity_at: Mapped[str] = mapped_column(String(40), default="")
    last_seen_at: Mapped[str] = mapped_column(String(40), default="")
    current_task_id: Mapped[str] = mapped_column(String(36), default="")
    current_task_title: Mapped[str] = mapped_column(String(400), default="")
    active_session_count: Mapped[int] = mapped_column(Integer, default=0)


class DailyActivitySummary(TimestampMixin, Base):
    __tablename__ = "daily_activity_summaries"
    __table_args__ = (Index("ix_das_user_date", "user_id", "activity_date", unique=True),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"))
    user_name: Mapped[str] = mapped_column(String(200), default="")
    department: Mapped[str] = mapped_column(String(80), default="")
    activity_date: Mapped[str] = mapped_column(String(20), index=True)
    active_duration_seconds: Mapped[float] = mapped_column(Float, default=0)
    completed_task_count: Mapped[int] = mapped_column(Integer, default=0)
    last_activity_at: Mapped[str] = mapped_column(String(40), default="")


class ActivityInterval(TimestampMixin, Base):
    __tablename__ = "activity_intervals"
    __table_args__ = (Index("ix_interval_user_open", "user_id", "ended_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    user_name: Mapped[str] = mapped_column(String(200), default="")
    department: Mapped[str] = mapped_column(String(80), default="")
    started_at: Mapped[str] = mapped_column(String(40), default="")
    ended_at: Mapped[str] = mapped_column(String(40), default="")
    source_session_id: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(20), default="active")
    timezone: Mapped[str] = mapped_column(String(40), default="Asia/Tehran")


class Customer(TimestampMixin, Base):
    __tablename__ = "customers"
    __table_args__ = (
        Index("ix_customers_owner_status", "owner_employee_id", "status"),
        UniqueConstraint("code", name="uq_customer_code"),
        CheckConstraint("kind IN ('clinic','doctor')", name="ck_customer_kind"),
        CheckConstraint("status IN ('active','inactive','lead')", name="ck_customer_status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    code: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(300))
    kind: Mapped[str] = mapped_column(String(20), default="clinic")
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    owner_employee_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)
    created_by_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)
    created_by_name: Mapped[str] = mapped_column(String(200), default="")
    department: Mapped[str] = mapped_column(String(80), default="")
    city: Mapped[str] = mapped_column(String(80), default="")
    neighborhood: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    email: Mapped[str] = mapped_column(String(255), default="")
    specialty: Mapped[str] = mapped_column(String(160), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    brands: Mapped[list] = mapped_column(JSON, default=list)
    products: Mapped[list] = mapped_column(JSON, default=list)
    brand_other: Mapped[dict] = mapped_column(JSON, default=dict)
    general_interests: Mapped[list] = mapped_column(JSON, default=list)
    last_activity_summary: Mapped[str] = mapped_column(Text, default="")
    last_follow_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    next_follow_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)

    contacts = relationship("CustomerContact", back_populates="customer", cascade="all, delete-orphan")
    orders = relationship("Order", back_populates="customer")


class CustomerContact(TimestampMixin, Base):
    __tablename__ = "customer_contacts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    customer_id: Mapped[str] = mapped_column(String(36), ForeignKey("customers.id", ondelete="CASCADE"), index=True)
    full_name: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(120), default="")
    phone: Mapped[str] = mapped_column(String(40), default="")
    email: Mapped[str] = mapped_column(String(255), default="")
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False)
    customer = relationship("Customer", back_populates="contacts")


class Order(TimestampMixin, Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("number", name="uq_order_number"),
        Index("ix_orders_customer_status", "customer_id", "status"),
        CheckConstraint(
            "status IN ('draft','confirmed','in_progress','waiting','done','cancelled')",
            name="ck_order_status",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    number: Mapped[str] = mapped_column(String(40), index=True)
    customer_id: Mapped[str] = mapped_column(String(36), ForeignKey("customers.id", ondelete="RESTRICT"), index=True)
    status: Mapped[str] = mapped_column(String(24), default="draft", index=True)
    title: Mapped[str] = mapped_column(String(400), default="")
    amount: Mapped[float] = mapped_column(Float, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="IRT")
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    linked_task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)
    owner_employee_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)
    notes: Mapped[str] = mapped_column(Text, default="")
    customer = relationship("Customer", back_populates="orders")
    lines = relationship("OrderLine", back_populates="order", cascade="all, delete-orphan")


class OrderLine(TimestampMixin, Base):
    __tablename__ = "order_lines"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    order_id: Mapped[str] = mapped_column(String(36), ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(400))
    product_id: Mapped[str] = mapped_column(String(80), default="")
    brand_id: Mapped[str] = mapped_column(String(40), default="")
    quantity: Mapped[float] = mapped_column(Float, default=1)
    unit_price: Mapped[float] = mapped_column(Float, default=0)
    order = relationship("Order", back_populates="lines")


class FollowUp(TimestampMixin, Base):
    __tablename__ = "follow_ups"
    __table_args__ = (
        Index("ix_followups_due", "due_at"),
        Index("ix_followups_assignee_status", "assigned_to_id", "status"),
        CheckConstraint("status IN ('scheduled','done','skipped','overdue')", name="ck_followup_status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    customer_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("customers.id", ondelete="CASCADE"), nullable=True, index=True)
    order_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("orders.id", ondelete="SET NULL"), nullable=True)
    assigned_to_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)
    created_by_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)
    created_by_name: Mapped[str] = mapped_column(String(200), default="")
    title: Mapped[str] = mapped_column(String(400))
    channel: Mapped[str] = mapped_column(String(32), default="call")
    happened: Mapped[str] = mapped_column(Text, default="")
    remaining: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[str] = mapped_column(Text, default="")
    priority: Mapped[str] = mapped_column(String(32), default="Medium")
    status: Mapped[str] = mapped_column(String(20), default="scheduled", index=True)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    linked_task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True)



class Attachment(TimestampMixin, Base):
    """File attached to a task or a doctor follow-up (v6.6). Files live on the data volume."""
    __tablename__ = "attachments"
    __table_args__ = (Index("ix_attachments_parent", "parent_type", "parent_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    parent_type: Mapped[str] = mapped_column(String(20))
    parent_id: Mapped[str] = mapped_column(String(36))
    task_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=True, index=True)
    follow_up_id: Mapped[str | None] = mapped_column(String(36), ForeignKey("follow_ups.id", ondelete="CASCADE"), nullable=True, index=True)
    filename: Mapped[str] = mapped_column(String(300))
    stored_name: Mapped[str] = mapped_column(String(200), unique=True)
    ext: Mapped[str] = mapped_column(String(16), default="")
    mime_type: Mapped[str] = mapped_column(String(120), default="")
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    uploaded_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("employees.id", ondelete="SET NULL"), nullable=True)
    uploaded_by_name: Mapped[str] = mapped_column(String(200), default="")

ENTITY_MODELS = {
    "Task": Task,
    "TaskTemplate": TaskTemplate,
    "ActivityLog": ActivityLog,
    "PauseLog": PauseLog,
    "Notification": Notification,
    "WeeklySummary": WeeklySummary,
    "Employee": Employee,
    "Conversation": Conversation,
    "Message": Message,
    "GeneratedReport": GeneratedReport,
    "Folder": Folder,
    "AuditLog": AuditLog,
    "TaskCollaborator": TaskCollaborator,
    "TaskFile": TaskFile,
    "TaskStage": TaskStage,
    "TaskReadState": TaskReadState,
    "DailyWorkReport": DailyWorkReport,
    "QuickWork": QuickWork,
    "SyncState": SyncState,
    "UserPresence": UserPresence,
    "DailyActivitySummary": DailyActivitySummary,
    "ActivityInterval": ActivityInterval,
    "TimeEntry": TimeEntry,
    "TaskComment": TaskComment,
    "Customer": Customer,
    "CustomerContact": CustomerContact,
    "Order": Order,
    "OrderLine": OrderLine,
    "FollowUp": FollowUp,
}
