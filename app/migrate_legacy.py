"""Replay legacy task accumulators into time_entries when migrating old OptiFlow DBs."""
from __future__ import annotations

from sqlalchemy.orm import Session

from .db import SessionLocal
from .models import Task, TimeEntry
from .timeutil import parse_dt, utcnow


def replay(db: Session) -> int:
    created = 0
    for task in db.query(Task).all():
        if not task.actual_work_time:
            continue
        exists = db.query(TimeEntry).filter(TimeEntry.task_id == task.id, TimeEntry.kind == "work").first()
        if exists:
            continue
        ended = parse_dt(task.finished_at) or utcnow()
        started = parse_dt(task.started_at) or ended
        db.add(TimeEntry(
            task_id=task.id,
            employee_id=task.assigned_to_id or task.creator_id or "system",
            kind="work",
            started_at=started,
            ended_at=ended,
            duration_seconds=float(task.actual_work_time or 0),
            source="server",
            note="migrated from accumulator",
        ))
        created += 1
    db.flush()
    return created


if __name__ == "__main__":
    db = SessionLocal()
    try:
        n = replay(db)
        db.commit()
        print(f"migrated {n} time entries")
    finally:
        db.close()
