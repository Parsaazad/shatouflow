from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from ..models import TimeEntry
from ..timeutil import utcnow


def open_entry(db: Session, *, task_id: str | None, employee_id: str, kind: str, source: str = "server", note: str = "", at: datetime | None = None) -> TimeEntry:
    # v6.5: an employee may run several tasks at once, so only a stale open
    # work entry for the *same* task is closed here (one open entry per
    # employee+task, enforced by uq_time_entries_open_work_task).
    if kind == "work":
        q = db.query(TimeEntry).filter(
            TimeEntry.employee_id == employee_id, TimeEntry.kind == "work", TimeEntry.ended_at.is_(None)
        )
        q = q.filter(TimeEntry.task_id.is_(None)) if task_id is None else q.filter(TimeEntry.task_id == task_id)
        for existing in q.all():
            close_entry(db, existing, at=at)
    row = TimeEntry(
        task_id=task_id,
        employee_id=employee_id,
        kind=kind,
        started_at=at or utcnow(),
        source=source,
        note=note or "",
    )
    db.add(row)
    db.flush()
    return row


def add_closed_entry(db: Session, *, task_id: str | None, employee_id: str, kind: str, started: datetime, ended: datetime, source: str = "server", note: str = "") -> TimeEntry:
    """Insert an already-finished entry (e.g. quick work) without touching running timers."""
    row = TimeEntry(
        task_id=task_id, employee_id=employee_id, kind=kind, started_at=started, ended_at=ended,
        duration_seconds=max(0.0, (_aware(ended) - _aware(started)).total_seconds()), source=source, note=note or "",
    )
    db.add(row)
    db.flush()
    return row


def _aware(dt: datetime) -> datetime:
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt


def union_seconds(intervals) -> float:
    """Wall-clock seconds covered by (start, end) intervals; overlaps are counted once.

    Used for per-employee totals: when someone runs two tasks at the same
    time, each task keeps its full time, but the person's worked time is the
    real clock time (no double counting)."""
    spans = sorted((_aware(a), _aware(b)) for a, b in intervals if a is not None and b is not None and b > a)
    total = 0.0
    cur_s = cur_e = None
    for a, b in spans:
        if cur_e is None or a > cur_e:
            if cur_e is not None:
                total += (cur_e - cur_s).total_seconds()
            cur_s, cur_e = a, b
        elif b > cur_e:
            cur_e = b
    if cur_e is not None:
        total += (cur_e - cur_s).total_seconds()
    return total


def entry_span(entry: TimeEntry, now: datetime | None = None):
    """(start, end) of an entry. Closed entries use their stored duration (so
    totals match the previous plain sums exactly); open entries run until `now`."""
    from datetime import timedelta
    start = _aware(entry.started_at) if entry.started_at else None
    if start is None:
        return None, None
    if entry.ended_at is not None:
        secs = float(entry.duration_seconds or 0) or max(0.0, (_aware(entry.ended_at) - start).total_seconds())
        return start, start + timedelta(seconds=secs)
    return start, (now or utcnow())


def union_seconds_by(entries, key, now: datetime | None = None) -> dict:
    """Group entries with key(entry) and return non-overlapping seconds per group."""
    groups: dict = {}
    for e in entries:
        groups.setdefault(key(e), []).append(entry_span(e, now))
    return {k: union_seconds(v) for k, v in groups.items()}


def close_entry(db: Session, entry: TimeEntry, at: datetime | None = None) -> float:
    if entry.ended_at:
        return entry.duration_seconds or 0
    end = at or utcnow()
    entry.ended_at = end
    start = entry.started_at
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    if end.tzinfo is None:
        end = end.replace(tzinfo=timezone.utc)
    seconds = max(0, (end - start).total_seconds())
    entry.duration_seconds = seconds
    db.flush()
    return seconds


def close_open_for_task(db: Session, task_id: str, kinds: tuple[str, ...] = ("work", "pause", "block"), at: datetime | None = None) -> float:
    total = 0.0
    rows = (
        db.query(TimeEntry)
        .filter(TimeEntry.task_id == task_id, TimeEntry.ended_at.is_(None), TimeEntry.kind.in_(kinds))
        .all()
    )
    for row in rows:
        total += close_entry(db, row, at=at)
    return total


def close_open_work_for_employee(db: Session, employee_id: str, at: datetime | None = None) -> list[TimeEntry]:
    rows = (
        db.query(TimeEntry)
        .filter(TimeEntry.employee_id == employee_id, TimeEntry.kind == "work", TimeEntry.ended_at.is_(None))
        .all()
    )
    closed = []
    for row in rows:
        close_entry(db, row, at=at)
        closed.append(row)
    return closed


def work_seconds_for(db: Session, employee_ids: list[str], start: datetime, end: datetime) -> dict[str, float]:
    # Per-employee worked time = union of closed work intervals, so concurrent
    # tasks are not double-counted (identical to a plain sum when nothing overlaps).
    rows = (
        db.query(TimeEntry)
        .filter(
            TimeEntry.employee_id.in_(employee_ids),
            TimeEntry.kind == "work",
            TimeEntry.ended_at.is_not(None),
            TimeEntry.started_at >= start,
            TimeEntry.started_at <= end,
        )
        .all()
    )
    return {eid: float(total) for eid, total in union_seconds_by(rows, lambda e: e.employee_id).items()}


def work_seconds_by_task(db: Session, task_ids: list[str], start: datetime | None = None, end: datetime | None = None) -> dict[str, float]:
    from sqlalchemy import func

    q = db.query(TimeEntry.task_id, func.coalesce(func.sum(TimeEntry.duration_seconds), 0)).filter(
        TimeEntry.task_id.in_(task_ids),
        TimeEntry.kind == "work",
        TimeEntry.ended_at.is_not(None),
    )
    if start:
        q = q.filter(TimeEntry.started_at >= start)
    if end:
        q = q.filter(TimeEntry.started_at <= end)
    return {tid: float(total) for tid, total in q.group_by(TimeEntry.task_id).all() if tid}
