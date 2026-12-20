from __future__ import annotations

from sqlalchemy.orm import Session

from .config import settings
from .models import (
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
from .security import hash_password
from .timeutil import now_iso

KEEPER_NAME = "ساره شکاری"
KEEPER_EMAIL = "sareh@shatouflow.ir"

DEMO_USERS = [
    {
        "full_name": KEEPER_NAME,
        "job_title": "CEO",
        "department": "Management",
        "role": "super_admin",
        "personal_link": "sareh-sh",
        "email": KEEPER_EMAIL,
    },
]


def seed_if_needed(db: Session) -> None:
    if db.query(Employee).first():
        return
    hashed = hash_password(settings.default_password)
    item = DEMO_USERS[0]
    emp = Employee(
        full_name=item["full_name"],
        email=item["email"],
        password=hashed,
        must_change_password=False,
        role=item["role"],
        department=item["department"],
        job_title=item["job_title"],
        additional_role="",
        personal_link=item["personal_link"],
        is_active=True,
        status="active",
        account_type="کارمند سازمانی",
        permissions=[],
        approved_at=now_iso(),
    )
    db.add(emp)
    db.flush()


def purge_except_sareh(db: Session) -> dict:
    """Keep only ساره شکاری. Delete other employees, all tasks, and related demo rows."""
    keeper = (
        db.query(Employee)
        .filter((Employee.full_name == KEEPER_NAME) | (Employee.email == KEEPER_EMAIL))
        .first()
    )
    if not keeper:
        seed_if_needed(db)
        keeper = db.query(Employee).filter(Employee.email == KEEPER_EMAIL).first()
    if not keeper:
        return {"ok": False, "reason": "keeper_missing"}

    remove_ids = [e.id for e in db.query(Employee).all() if e.id != keeper.id]
    deleted = {
        "employees": len(remove_ids),
        "tasks": db.query(Task).count(),
    }

    db.query(TimeEntry).delete()
    db.query(TaskComment).delete()
    db.query(TaskCollaborator).delete()
    db.query(TaskFile).delete()
    db.query(TaskReadState).delete()
    db.query(TaskStage).delete()
    db.query(PauseLog).delete()
    db.query(ActivityLog).delete()
    db.query(QuickWork).delete()
    db.query(DailyWorkReport).delete()
    db.query(DailyActivitySummary).delete()
    db.query(ActivityInterval).delete()
    db.query(FollowUp).filter(FollowUp.linked_task_id.isnot(None)).update(
        {FollowUp.linked_task_id: None}, synchronize_session=False
    )
    db.query(Order).filter(Order.linked_task_id.isnot(None)).update(
        {Order.linked_task_id: None}, synchronize_session=False
    )
    db.query(Task).delete()
    db.query(GeneratedReport).delete()
    db.query(WeeklySummary).delete()
    db.query(TaskTemplate).delete()
    db.query(Message).delete()
    db.query(Conversation).delete()
    db.query(AuditLog).delete()

    if remove_ids:
        db.query(Notification).filter(Notification.user_id.in_(remove_ids)).delete(synchronize_session=False)
        db.query(UserPresence).filter(UserPresence.user_id.in_(remove_ids)).delete(synchronize_session=False)
        db.query(AuthSession).filter(AuthSession.employee_id.in_(remove_ids)).delete(synchronize_session=False)
        db.query(Folder).filter(Folder.creator_id.in_(remove_ids)).delete(synchronize_session=False)
        db.query(FollowUp).filter(FollowUp.assigned_to_id.in_(remove_ids)).update(
            {FollowUp.assigned_to_id: None}, synchronize_session=False
        )
        db.query(Customer).filter(Customer.owner_employee_id.in_(remove_ids)).update(
            {Customer.owner_employee_id: keeper.id}, synchronize_session=False
        )
        db.query(Order).filter(Order.owner_employee_id.in_(remove_ids)).update(
            {Order.owner_employee_id: keeper.id}, synchronize_session=False
        )
        db.query(Employee).filter(Employee.id.in_(remove_ids)).delete(synchronize_session=False)

    db.query(Notification).delete()
    keeper.full_name = KEEPER_NAME
    keeper.email = KEEPER_EMAIL
    keeper.role = "super_admin"
    keeper.is_active = True
    keeper.status = "active"
    db.flush()
    return {"ok": True, "kept": keeper.email, "deleted": deleted}
