from __future__ import annotations

from sqlalchemy.orm import Session

from ..models import Employee, FollowUp, Notification, Task
from ..timeutil import is_tehran_today, now_iso, parse_dt, utcnow


def auto_mark_delayed(db: Session) -> int:
    now = utcnow()
    count = 0
    tasks = db.query(Task).filter(Task.status.in_(["To Do", "In Progress", "Paused"])).all()
    for task in tasks:
        deadline = parse_dt(task.deadline)
        if deadline and deadline < now:
            newly = not task.is_delayed
            if newly:
                task.is_delayed = True
                hist = list(task.status_history or [])
                hist.append({"status": "DelayedFlag", "timestamp": now_iso(), "user_id": "system"})
                task.status_history = hist
            link = f"/tasks/{task.id}"
            if newly and task.assigned_to_id and not _already_sent(db, task.assigned_to_id, "delayed", link):
                db.add(Notification(
                    user_id=task.assigned_to_id,
                    title="وظیفه با تأخیر",
                    message=f"مهلت «{task.title}» گذشته است",
                    type="delayed",
                    is_urgent=True,
                    task_id=task.id,
                    link=link,
                ))
                count += 1
    db.flush()
    return count


def deadline_notifications(db: Session) -> int:
    now = utcnow()
    count = 0
    tasks = db.query(Task).filter(Task.status.in_(["To Do", "In Progress", "Paused"])).all()
    for task in tasks:
        deadline = parse_dt(task.deadline)
        if not deadline or not task.assigned_to_id:
            continue
        hours = (deadline - now).total_seconds() / 3600
        link = f"/tasks/{task.id}"
        if 0 < hours <= 24 and not _already_sent(db, task.assigned_to_id, "deadline", link):
            db.add(Notification(
                user_id=task.assigned_to_id,
                title="نزدیک شدن مهلت",
                message=f"مهلت «{task.title}» کمتر از ۲۴ ساعت دیگر است",
                type="deadline",
                is_urgent=True,
                task_id=task.id,
                link=link,
            ))
            count += 1
    db.flush()
    return count


def _already_sent(db: Session, user_id: str, kind: str, link: str) -> bool:
    for obj in db.new:
        if isinstance(obj, Notification) and obj.user_id == user_id and obj.type == kind and obj.link == link:
            return True
    return (
        db.query(Notification.id)
        .filter(Notification.user_id == user_id, Notification.type == kind, Notification.link == link)
        .first()
        is not None
    )


def remind_task_defined_today(db: Session, task: Task) -> bool:
    if not task or not task.assigned_to_id or task.status == "Done":
        return False
    if not is_tehran_today(task.created_date):
        return False
    link = f"/tasks/{task.id}"
    if _already_sent(db, task.assigned_to_id, "day_task", link):
        return False
    if _already_sent(db, task.assigned_to_id, "assignment", link):
        return False
    db.add(Notification(
        user_id=task.assigned_to_id,
        title="وظیفه امروز",
        message=f"امروز وظیفه «{task.title}» برای شما ثبت شده است.",
        type="day_task",
        is_urgent=True,
        task_id=task.id,
        link=link,
    ))
    return True


def remind_follow_due_today(db: Session, row: FollowUp) -> bool:
    if not row or row.status not in {"scheduled", "overdue"}:
        return False
    if not is_tehran_today(row.due_at):
        return False
    user_id = row.assigned_to_id or row.created_by_id
    if not user_id:
        return False
    link = f"/follow-ups?focus={row.id}"
    if _already_sent(db, user_id, "follow_due", link):
        return False
    label = row.title or "مشتری"
    if row.customer_id:
        from ..models import Customer
        cust = db.get(Customer, row.customer_id)
        if cust and cust.name:
            label = cust.name
    db.add(Notification(
        user_id=user_id,
        title="موعد پیگیری امروز",
        message=f"موعد پیگیری «{label}» امروز است.",
        type="follow_due",
        is_urgent=True,
        link=link,
    ))
    return True


def same_day_reminders(db: Session) -> int:
    count = 0
    for task in db.query(Task).filter(Task.status.in_(["To Do", "In Progress", "Paused", "Delayed", "Blocked"])).all():
        if remind_task_defined_today(db, task):
            count += 1
    for row in db.query(FollowUp).filter(FollowUp.status.in_(["scheduled", "overdue"])).all():
        if remind_follow_due_today(db, row):
            count += 1
    db.flush()
    return count
