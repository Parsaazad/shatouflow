from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import or_, and_
from sqlalchemy.orm import Session

from ..catalog import (
    CHANNEL_LABELS,
    KIND_LABELS,
    STATUS_LABELS,
    catalog_payload,
    describe_interests,
    product_label,
    product_meta,
    sanitize_interests,
)
from ..core.rbac import MANAGERS, has_permission
from ..models import Customer, CustomerContact, Employee, FollowUp, Order, OrderLine, Task
from ..serialize import to_dict
from ..services.auth import FnError
from ..timeutil import parse_dt, utcnow
from ..iran_cities import is_iran_city


def _can_crm(actor: Employee, write: bool = False) -> None:
    perm = "crm:manage" if write else "crm:view"
    if not has_permission(actor, perm):
        raise FnError("Forbidden", 403)


def _code(prefix: str, n: int) -> str:
    return f"{prefix}-{n:05d}"


def _scope_customers(query, _actor: Employee):
    return query


def _parse_dt(value):
    return parse_dt(value)


def _normalize_kind(value: str | None) -> str:
    if value in {"doctor", "individual"}:
        return "doctor"
    return "clinic"


def _apply_interests(row: Customer, body: dict) -> None:
    brands, products, brand_other, interests = sanitize_interests(body)
    if "brands" in body or "products" in body:
        row.brands = brands
        row.products = products
        row.brand_other = brand_other
    elif "brand_other" in body:
        row.brand_other = brand_other
    if "general_interests" in body:
        row.general_interests = interests


def _summary_from_follow(follow: FollowUp | None) -> str:
    if not follow:
        return ""
    remaining = (follow.remaining or "").strip()
    happened = (follow.happened or follow.notes or "").strip()
    if remaining:
        return remaining[:240]
    if happened:
        return happened[:240]
    return (follow.title or "")[:240]


def _enrich(db: Session, row: Customer, extra: bool = False) -> dict:
    data = to_dict(row)
    data["kind_label"] = KIND_LABELS.get(row.kind, row.kind)
    data["status_label"] = STATUS_LABELS.get(row.status, row.status)
    data["product_labels"] = [product_label(pid) for pid in (row.products or [])]
    data["interest_labels"] = describe_interests(row.brands, row.products, row.brand_other, row.general_interests)
    owner = db.get(Employee, row.owner_employee_id) if row.owner_employee_id else None
    data["owner_name"] = owner.full_name if owner else ""
    data["created_by_name"] = row.created_by_name or data["owner_name"]
    if extra:
        data["contacts"] = [to_dict(c) for c in db.query(CustomerContact).filter(CustomerContact.customer_id == row.id).all()]
        data["orders"] = [to_dict(o) for o in db.query(Order).filter(Order.customer_id == row.id).order_by(Order.created_date.desc()).all()]
        follows = (
            db.query(FollowUp)
            .filter(FollowUp.customer_id == row.id)
            .order_by(FollowUp.created_date.desc())
            .all()
        )
        data["follow_ups"] = [_follow_payload(db, f) for f in follows]
        last_name = ""
        if follows:
            last_name = follows[0].created_by_name or ""
            if not last_name and follows[0].created_by_id:
                author = db.get(Employee, follows[0].created_by_id)
                last_name = author.full_name if author else ""
        data["last_follower_name"] = last_name
        for item in data["follow_ups"]:
            item["last_follower_name"] = last_name
        task_ids = [f.linked_task_id for f in follows if f.linked_task_id]
        task_ids.extend(o.get("linked_task_id") for o in data["orders"] if o.get("linked_task_id"))
        tasks = []
        if task_ids:
            tasks = db.query(Task).filter(Task.id.in_([t for t in task_ids if t])).order_by(Task.updated_date.desc()).all()
        data["works"] = [
            {
                "id": t.id,
                "title": t.title,
                "status": t.status,
                "assigned_to_name": t.assigned_to_name,
                "updated_date": t.updated_date.isoformat() if t.updated_date else "",
            }
            for t in tasks
        ]
    return data


def _follow_payload(db: Session, row: FollowUp) -> dict:
    data = to_dict(row)
    data["channel_label"] = CHANNEL_LABELS.get(row.channel, row.channel)
    if row.customer_id:
        cust = db.get(Customer, row.customer_id)
        data["customer_name"] = cust.name if cust else ""
        data["customer_kind"] = cust.kind if cust else ""
        data["customer_city"] = cust.city if cust else ""
        data["customer_neighborhood"] = cust.neighborhood if cust else ""
        data["customer_phone"] = cust.phone if cust else ""
    assignee = db.get(Employee, row.assigned_to_id) if row.assigned_to_id else None
    data["assigned_to_name"] = assignee.full_name if assignee else ""
    author = db.get(Employee, row.created_by_id) if row.created_by_id else None
    data["created_by_name"] = row.created_by_name or (author.full_name if author else "")
    return data


def list_customers(db: Session, actor: Employee, q: str = "", kind: str = "", brand: str = "") -> list[dict]:
    _can_crm(actor)
    query = _scope_customers(db.query(Customer), actor)
    if q:
        like = f"%{q.strip()}%"
        query = query.filter(
            (Customer.name.ilike(like))
            | (Customer.code.ilike(like))
            | (Customer.phone.ilike(like))
            | (Customer.city.ilike(like))
            | (Customer.neighborhood.ilike(like))
        )
    if kind in {"clinic", "doctor"}:
        query = query.filter(Customer.kind == kind)
    rows = query.order_by(Customer.updated_date.desc()).limit(500).all()
    if brand:
        rows = [r for r in rows if brand in (r.brands or [])]
    ids = [r.id for r in rows]
    last_by: dict[str, FollowUp] = {}
    if ids:
        follows = (
            db.query(FollowUp)
            .filter(FollowUp.customer_id.in_(ids))
            .order_by(FollowUp.created_date.desc())
            .all()
        )
        for follow in follows:
            if follow.customer_id and follow.customer_id not in last_by:
                last_by[follow.customer_id] = follow
    out = []
    now = utcnow()
    for row in rows:
        data = _enrich(db, row)
        last = last_by.get(row.id)
        data["last_follow_up"] = _follow_payload(db, last) if last else None
        nxt = row.next_follow_up_at
        nxt = parse_dt(nxt)
        if nxt and nxt < now:
            data["follow_state"] = "overdue"
        elif nxt:
            data["follow_state"] = "scheduled"
        else:
            data["follow_state"] = "none"
        out.append(data)
    return out


def get_customer(db: Session, actor: Employee, ident: str) -> dict:
    _can_crm(actor)
    row = db.get(Customer, ident)
    if not row:
        raise FnError("مشتری یافت نشد", 404)
    return _enrich(db, row, extra=True)


def _digits(value: str) -> str:
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    return "".join(ch for ch in (value or "").translate(trans) if ch.isdigit())


def _norm_text(value: str) -> str:
    text = (value or "").replace("\u200c", " ").replace("ي", "ی").replace("ك", "ک")
    return " ".join(text.split()).casefold()


def _duplicate_customer(db: Session, name: str, phone: str, exclude_id: str | None = None) -> Customer | None:
    wanted_name = _norm_text(name)
    wanted_phone = _digits(phone)
    rows = db.query(Customer).all()
    for row in rows:
        if exclude_id and row.id == exclude_id:
            continue
        if wanted_name and _norm_text(row.name) == wanted_name:
            return row
        if wanted_phone and _digits(row.phone) == wanted_phone:
            return row
    return None


def create_customer(db: Session, actor: Employee, body: dict) -> dict:
    _can_crm(actor, write=True)
    name = (body.get("name") or "").strip()
    if not name:
        raise FnError("نام پزشک یا کلینیک الزامی است", 400)
    phone = (body.get("phone") or "").strip()
    city = (body.get("city") or "").strip()
    if len(name) < 2:
        raise FnError("نام پزشک یا کلینیک الزامی است", 400)
    if len(_digits(phone)) < 8:
        raise FnError("شماره تماس باید حداقل ۸ رقم باشد", 400)
    if len(city) < 2:
        raise FnError("شهر الزامی است", 400)
    if not is_iran_city(city):
        raise FnError("شهر را از شهرهای ایران انتخاب کنید", 400)
    if _duplicate_customer(db, name, phone):
        raise FnError("پزشک یا کلینیک با همین نام یا شماره تماس قبلاً ثبت شده است", 400)
    n = db.query(Customer).count() + 1
    brands, products, brand_other, interests = sanitize_interests(body)
    row = Customer(
        code=body.get("code") or _code("CUS", n),
        name=name,
        kind=_normalize_kind(body.get("kind")),
        status=body.get("status") if body.get("status") in {"active", "inactive", "lead"} else "active",
        owner_employee_id=body.get("owner_employee_id") or actor.id,
        created_by_id=actor.id,
        created_by_name=actor.full_name,
        department=body.get("department") or actor.department or "",
        city=city,
        neighborhood=(body.get("neighborhood") or "").strip(),
        phone=phone,
        email=(body.get("email") or "").strip(),
        specialty=(body.get("specialty") or "").strip(),
        notes=body.get("notes") or "",
        tags=body.get("tags") or [],
        brands=brands,
        products=products,
        brand_other=brand_other,
        general_interests=interests,
    )
    db.add(row)
    db.flush()
    for contact in body.get("contacts") or []:
        if contact.get("full_name"):
            db.add(CustomerContact(
                customer_id=row.id,
                full_name=contact["full_name"],
                role=contact.get("role") or "",
                phone=contact.get("phone") or "",
                email=contact.get("email") or "",
                is_primary=bool(contact.get("is_primary")),
            ))
    db.flush()
    return get_customer(db, actor, row.id)


def update_customer(db: Session, actor: Employee, ident: str, body: dict) -> dict:
    _can_crm(actor, write=True)
    row = db.get(Customer, ident)
    if not row:
        raise FnError("مشتری یافت نشد", 404)
    for key in ("name", "status", "owner_employee_id", "department", "city", "neighborhood", "phone", "email", "specialty", "notes", "tags"):
        if key in body:
            value = body[key]
            if key in {"name", "city", "neighborhood", "phone", "email", "specialty"} and isinstance(value, str):
                value = value.strip()
            setattr(row, key, value)
    if "kind" in body:
        row.kind = _normalize_kind(body.get("kind"))
    _apply_interests(row, body)
    if "name" in body and len((row.name or "").strip()) < 2:
        raise FnError("نام پزشک یا کلینیک الزامی است", 400)
    if "phone" in body and len(_digits(row.phone)) < 8:
        raise FnError("شماره تماس باید حداقل ۸ رقم باشد", 400)
    if "city" in body and len((row.city or "").strip()) < 2:
        raise FnError("شهر الزامی است", 400)
    if "city" in body and not is_iran_city(row.city):
        raise FnError("شهر را از شهرهای ایران انتخاب کنید", 400)
    if _duplicate_customer(db, row.name, row.phone, exclude_id=row.id):
        raise FnError("پزشک یا کلینیک با همین نام یا شماره تماس قبلاً ثبت شده است", 400)
    row.version = (row.version or 1) + 1
    db.flush()
    return get_customer(db, actor, row.id)


def _order_number(value, default: float) -> float:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).translate(str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789"))
    text = text.replace(",", "").replace("٬", "").replace(" ", "").strip()
    try:
        return float(text)
    except ValueError:
        return default


def _order_payload(db: Session, row: Order) -> dict:
    data = to_dict(row)
    cust = db.get(Customer, row.customer_id) if row.customer_id else None
    data["customer_name"] = cust.name if cust else ""
    data["customer_kind"] = cust.kind if cust else ""
    data["customer_phone"] = cust.phone if cust else ""
    data["lines"] = [
        to_dict(line)
        for line in (
            db.query(OrderLine)
            .filter(OrderLine.order_id == row.id)
            .order_by(OrderLine.created_date.asc(), OrderLine.id.asc())
            .all()
        )
    ]
    data["line_count"] = len(data["lines"])
    return data


def list_orders(db: Session, actor: Employee, customer_id: str | None = None) -> list[dict]:
    _can_crm(actor)
    q = db.query(Order)
    if customer_id:
        q = q.filter(Order.customer_id == customer_id)
    if actor.role == "user":
        q = q.filter(Order.owner_employee_id == actor.id)
    rows = q.order_by(Order.created_date.desc()).limit(500).all()
    return [_order_payload(db, row) for row in rows]


def create_order(db: Session, actor: Employee, body: dict) -> dict:
    _can_crm(actor, write=True)
    customer = db.get(Customer, body.get("customer_id"))
    if not customer:
        raise FnError("پزشک یا کلینیک را انتخاب کنید", 404)
    raw_lines = body.get("lines") or []
    parsed = []
    total = 0.0
    for line in raw_lines:
        if not isinstance(line, dict):
            continue
        pid = str(line.get("product_id") or "").strip()
        meta = product_meta(pid) if pid else None
        title = (line.get("title") or "").strip()
        if meta:
            if meta.get("other"):
                title = title or meta["label"]
            else:
                title = title or meta["label"]
        if not title and not pid:
            continue
        if not title:
            title = pid
        qty = _order_number(line.get("quantity"), 1)
        price = _order_number(line.get("unit_price"), 0)
        if qty <= 0:
            qty = 1
        if qty > 9999:
            raise FnError("تعداد هر قلم بیش از حد مجاز است", 400)
        if price < 0:
            raise FnError("قیمت نمی‌تواند منفی باشد", 400)
        brand_id = (meta or {}).get("brand_id") or str(line.get("brand_id") or "").strip()
        parsed.append({
            "title": title[:400],
            "product_id": pid,
            "brand_id": brand_id,
            "quantity": qty,
            "unit_price": price,
        })
        total += qty * price
    if not parsed:
        raise FnError("حداقل یک محصول یا قلم سفارش انتخاب کنید", 400)
    status = body.get("status") if body.get("status") in {"draft", "confirmed", "in_progress", "waiting", "done", "cancelled"} else "draft"
    names = "، ".join(item["title"] for item in parsed[:3])
    if len(parsed) > 3:
        names += "…"
    n = db.query(Order).count() + 1
    due_at = _parse_dt(body.get("due_at"))
    notes = body.get("notes") if isinstance(body.get("notes"), str) else ""
    row = Order(
        number=body.get("number") or _code("ORD", n),
        customer_id=customer.id,
        status=status,
        title=(body.get("title") or "").strip() or names or f"سفارش {customer.name}",
        amount=total,
        due_at=due_at,
        owner_employee_id=body.get("owner_employee_id") or actor.id,
        notes=notes,
    )
    db.add(row)
    db.flush()
    for item in parsed:
        db.add(OrderLine(
            order_id=row.id,
            title=item["title"],
            product_id=item["product_id"],
            brand_id=item["brand_id"],
            quantity=item["quantity"],
            unit_price=item["unit_price"],
        ))
    if body.get("create_task"):
        owner = db.get(Employee, row.owner_employee_id) if row.owner_employee_id else actor
        task = Task(
            title=f"پیگیری سفارش {row.number}",
            description=row.notes or row.title,
            creator_id=actor.id,
            creator_name=actor.full_name,
            assigned_to_id=row.owner_employee_id,
            assigned_to_name=owner.full_name if owner else actor.full_name,
            department=actor.department or "",
            task_type="Follow Up",
            priority="High" if total > 0 else "Medium",
            status="To Do",
        )
        db.add(task)
        db.flush()
        row.linked_task_id = task.id
    db.flush()
    return _order_payload(db, row)


def update_order(db: Session, actor: Employee, ident: str, body: dict) -> dict:
    _can_crm(actor, write=True)
    row = db.get(Order, ident)
    if not row:
        raise FnError("سفارش یافت نشد", 404)
    for key in ("status", "title", "amount", "notes", "owner_employee_id"):
        if key in body:
            setattr(row, key, body[key])
    if body.get("due_at"):
        row.due_at = _parse_dt(body["due_at"])
    row.version = (row.version or 1) + 1
    db.flush()
    return to_dict(row)


def list_follow_ups(db: Session, actor: Employee, scope: str = "today") -> list[dict]:
    _can_crm(actor)
    q = db.query(FollowUp)
    now = utcnow()
    start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if scope == "today":
        q = q.filter(FollowUp.due_at >= start, FollowUp.due_at < start + timedelta(days=1))
    elif scope == "overdue":
        q = q.filter(FollowUp.due_at < now, FollowUp.status == "scheduled")
    elif scope == "upcoming":
        q = q.filter(FollowUp.due_at >= start, FollowUp.status.in_(["scheduled", "overdue"]))
    elif scope != "all":
        q = q.filter(FollowUp.due_at >= start, FollowUp.due_at < start + timedelta(days=1))
    rows = q.order_by(FollowUp.due_at.asc()).limit(500).all()
    out = []
    for row in rows:
        due = parse_dt(row.due_at)
        if row.status == "scheduled" and due and due < now:
            row.status = "overdue"
        out.append(_follow_payload(db, row))
    db.flush()
    last_names: dict[str, str] = {}
    customer_ids = [item.get("customer_id") for item in out if item.get("customer_id")]
    if customer_ids:
        history = (
            db.query(FollowUp)
            .filter(FollowUp.customer_id.in_(customer_ids))
            .order_by(FollowUp.created_date.desc())
            .all()
        )
        for follow in history:
            if follow.customer_id and follow.customer_id not in last_names:
                last_names[follow.customer_id] = follow.created_by_name or ""
    for item in out:
        item["last_follower_name"] = last_names.get(item.get("customer_id")) or item.get("created_by_name") or ""
    return out


def create_follow_up(db: Session, actor: Employee, body: dict) -> dict:
    _can_crm(actor, write=True)
    due = body.get("due_at")
    if not due:
        raise FnError("زمان پیگیری بعدی الزامی است", 400)
    happened = (body.get("happened") or body.get("notes") or "").strip()
    remaining = (body.get("remaining") or "").strip()
    if not happened and not remaining:
        raise FnError("بنویسید چه اتفاقی افتاد و چه کاری باقی مانده است", 400)
    due_at = _parse_dt(due)
    title = (body.get("title") or remaining or happened or "پیگیری مشتری").strip()[:400]
    channel = body.get("channel") if body.get("channel") in CHANNEL_LABELS else "call"
    row = FollowUp(
        customer_id=body.get("customer_id") or None,
        order_id=body.get("order_id") or None,
        assigned_to_id=body.get("assigned_to_id") or actor.id,
        created_by_id=actor.id,
        created_by_name=actor.full_name,
        title=title,
        channel=channel,
        happened=happened,
        remaining=remaining,
        notes=body.get("notes") or happened,
        priority=body.get("priority") or "Medium",
        status="scheduled",
        due_at=due_at,
    )
    db.add(row)
    db.flush()
    if row.customer_id:
        cust = db.get(Customer, row.customer_id)
        if cust:
            cust.next_follow_up_at = due_at
            cust.last_follow_up_at = utcnow()
            cust.last_activity_summary = _summary_from_follow(row)
            cust.updated_date = utcnow()
    if body.get("create_task"):
        task = Task(
            title=row.title,
            description=f"اتفاق‌افتاده:\n{happened}\n\nباقی‌مانده:\n{remaining}",
            creator_id=actor.id,
            creator_name=actor.full_name,
            assigned_to_id=row.assigned_to_id,
            assigned_to_name=actor.full_name,
            department=actor.department or "",
            task_type="Follow Up",
            status="To Do",
            deadline=due_at.isoformat() if due_at else "",
        )
        db.add(task)
        db.flush()
        row.linked_task_id = task.id
    db.flush()
    from ..services.jobs import remind_follow_due_today, remind_task_defined_today
    remind_follow_due_today(db, row)
    if row.linked_task_id:
        linked = db.get(Task, row.linked_task_id)
        if linked:
            remind_task_defined_today(db, linked)
    db.flush()
    payload = _follow_payload(db, row)
    payload["last_follower_name"] = row.created_by_name or actor.full_name
    return payload


def update_follow_up(db: Session, actor: Employee, ident: str, body: dict) -> dict:
    _can_crm(actor, write=True)
    row = db.get(FollowUp, ident)
    if not row:
        raise FnError("پیگیری یافت نشد", 404)
    _require_follow_owner(actor, row)
    if body.get("status") in {"done", "skipped", "scheduled"}:
        row.status = body["status"]
        if body["status"] == "done":
            row.completed_at = utcnow()
            row.result = body.get("result") or row.result or row.happened
    for key in ("title", "notes", "result", "priority", "happened", "remaining", "channel"):
        if key in body:
            setattr(row, key, body[key])
    if body.get("due_at"):
        row.due_at = _parse_dt(body["due_at"])
    if "happened" in body or "remaining" in body:
        row.title = ((row.remaining or row.happened or row.title) or "پیگیری")[:400]
    if row.customer_id:
        _sync_customer_follow(db, row.customer_id)
    from ..services.jobs import remind_follow_due_today
    remind_follow_due_today(db, row)
    db.flush()
    return _follow_payload(db, row)


def delete_follow_up(db: Session, actor: Employee, ident: str) -> dict:
    _can_crm(actor, write=True)
    row = db.get(FollowUp, ident)
    if not row:
        raise FnError("پیگیری یافت نشد", 404)
    _require_follow_owner(actor, row)
    customer_id = row.customer_id
    db.delete(row)
    db.flush()
    _sync_customer_follow(db, customer_id)
    return {"ok": True}


def _require_follow_owner(actor: Employee, row: FollowUp) -> None:
    if actor.role == "super_admin":
        return
    if row.created_by_id and row.created_by_id == actor.id:
        return
    raise FnError("فقط ثبت‌کننده این پیگیری یا مدیرعامل می‌تواند آن را ویرایش کند", 403)


def _sync_customer_follow(db: Session, customer_id: str | None) -> None:
    if not customer_id:
        return
    cust = db.get(Customer, customer_id)
    if not cust:
        return
    open_rows = (
        db.query(FollowUp)
        .filter(FollowUp.customer_id == customer_id, FollowUp.status.in_(["scheduled", "overdue"]))
        .order_by(FollowUp.due_at.asc())
        .all()
    )
    cust.next_follow_up_at = open_rows[0].due_at if open_rows else None
    latest = (
        db.query(FollowUp)
        .filter(FollowUp.customer_id == customer_id)
        .order_by(FollowUp.created_date.desc())
        .first()
    )
    if latest:
        cust.last_activity_summary = _summary_from_follow(latest)
    else:
        cust.last_activity_summary = ""
    cust.updated_date = utcnow()


def find_customer(db: Session, actor: Employee, query: str) -> Customer | None:
    _can_crm(actor)
    text = (query or "").strip()
    if not text:
        return None
    scoped = _scope_customers(db.query(Customer), actor)
    by_id = scoped.filter(Customer.id == text).first()
    if by_id:
        return by_id
    like = f"%{text}%"
    return scoped.filter(Customer.name.ilike(like) | Customer.phone.ilike(like)).order_by(Customer.updated_date.desc()).first()


def customer_report(db: Session, actor: Employee, query: str) -> dict:
    row = find_customer(db, actor, query)
    if not row:
        raise FnError("پزشک یا کلینیک مورد نظر پیدا نشد", 404)
    detail = get_customer(db, actor, row.id)
    follows = detail.get("follow_ups") or []
    last = follows[0] if follows else None
    open_follows = [f for f in follows if f.get("status") in {"scheduled", "overdue"}]
    lines = [
        f"گزارش {detail.get('kind_label')} «{detail['name']}»",
        f"تماس: {detail.get('phone') or 'ثبت نشده'} · شهر: {detail.get('city') or '—'} · محله: {detail.get('neighborhood') or '—'}",
        f"وضعیت پرونده: {detail.get('status_label')} · مسئول: {detail.get('owner_name') or '—'}",
    ]
    if detail.get("interest_labels"):
        lines.append("علاقه‌مندی‌ها: " + "، ".join(detail["interest_labels"][:12]))
    if last:
        lines.append(
            f"آخرین پیگیری ({last.get('channel_label') or last.get('channel')}): "
            f"{(last.get('happened') or last.get('title') or 'بدون شرح').strip()}"
        )
        if last.get("remaining"):
            lines.append("کار باقی‌مانده: " + last["remaining"].strip())
    if open_follows:
        nxt = min(open_follows, key=lambda f: f.get("due_at") or "")
        due = nxt.get("due_at") or "بدون موعد"
        lines.append(f"پیگیری باز: {len(open_follows)} مورد · نزدیک‌ترین موعد: {due}")
    if detail.get("works"):
        work = detail["works"][0]
        lines.append(f"آخرین کار مرتبط: {work['title']} ({work['status']})")
    summary = "\n".join(lines)
    return {
        "customer": detail,
        "summary": summary,
        "open_follow_ups": len(open_follows),
    }


def get_catalog() -> dict:
    return catalog_payload()


_FA_ORDER = "اآأإئءبپتثجچحخدذرزژسشصضطظعغفقکگلمنوهی"


def _fa_sort_key(value: str) -> tuple:
    text = (value or "").replace("\u200c", "").replace("ي", "ی").replace("ك", "ک").strip()
    return tuple(_FA_ORDER.find(ch) if ch in _FA_ORDER else 500 + ord(ch) for ch in text)


def export_customers_xlsx(db: Session, actor: Employee) -> bytes:
    _can_crm(actor)
    if actor.role not in {"admin", "super_admin"}:
        raise FnError("فقط مدیر کامل می‌تواند این خروجی را بگیرد", 403)
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo
    from ..timeutil import fa_datetime

    rows = db.query(Customer).all()
    rows.sort(key=lambda row: (_fa_sort_key(row.city), _fa_sort_key(row.name)))
    headers = ["ردیف", "نام", "نوع", "شماره تماس", "شهر", "محله", "آدرس", "تخصص", "ایمیل", "وضعیت", "ثبت‌کننده", "تاریخ ثبت"]
    book = Workbook()
    sheet = book.active
    sheet.title = "پزشکان و کلینیک‌ها"
    sheet.sheet_view.rightToLeft = True
    sheet.sheet_properties.tabColor = "0F766E"
    font_name = "Vazirmatn"
    header_font = Font(name=font_name, bold=True, color="FFFFFF", size=12)
    body_font = Font(name=font_name, size=11)
    header_fill = PatternFill("solid", fgColor="0F766E")
    alt_fill = PatternFill("solid", fgColor="F4FBFA")
    thin = Border(
        left=Side(style="thin", color="D7E4E1"),
        right=Side(style="thin", color="D7E4E1"),
        top=Side(style="thin", color="D7E4E1"),
        bottom=Side(style="thin", color="D7E4E1"),
    )
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    right = Alignment(horizontal="right", vertical="center", wrap_text=True)
    for col, title in enumerate(headers, 1):
        cell = sheet.cell(1, col, title)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = center
        cell.border = thin
    for index, row in enumerate(rows, 1):
        address = "، ".join(part for part in [row.city, row.neighborhood] if part)
        values = [
            index,
            row.name or "",
            KIND_LABELS.get(row.kind, row.kind or ""),
            row.phone or "",
            row.city or "",
            row.neighborhood or "",
            address,
            row.specialty or "",
            row.email or "",
            STATUS_LABELS.get(row.status, row.status or ""),
            row.created_by_name or "",
            fa_datetime(row.created_date) if row.created_date else "",
        ]
        for col, value in enumerate(values, 1):
            cell = sheet.cell(index + 1, col, value)
            cell.font = body_font
            cell.alignment = center if col in {1, 3, 4, 10, 12} else right
            cell.border = thin
            if index % 2 == 0:
                cell.fill = alt_fill
            if col == 4:
                cell.number_format = "@"
    widths = [8, 28, 12, 16, 16, 18, 28, 18, 26, 16, 22, 18]
    for col, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    sheet.row_dimensions[1].height = 24
    sheet.freeze_panes = "A2"
    if rows:
        table = Table(displayName="Customers", ref=f"A1:L{len(rows) + 1}")
        table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
        sheet.add_table(table)
    out = BytesIO()
    book.save(out)
    return out.getvalue()


FOLLOW_STATUS_FA = {
    "scheduled": "زمان‌بندی‌شده",
    "done": "انجام شد",
    "skipped": "رد شد",
    "overdue": "دیرکرد",
}
_FA_WEEKDAYS = ["دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه", "شنبه", "یکشنبه"]
_FA_MONTHS = ["فروردین", "اردیبهشت", "خرداد", "تیر", "مرداد", "شهریور", "مهر", "آبان", "آذر", "دی", "بهمن", "اسفند"]


def _tehran_day_bounds(date_str: str | None):
    from ..timeutil import TEHRAN, tehran_today

    raw = str(date_str or tehran_today()).strip()[:10]
    try:
        day = datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        raise FnError("تاریخ نامعتبر است.", 400)
    start = datetime(day.year, day.month, day.day, tzinfo=TEHRAN)
    return raw, start, start + timedelta(days=1)


def _fa_day_label(start: datetime) -> str:
    from ..timeutil import fa_num, gregorian_to_jalali

    jy, jm, jd = gregorian_to_jalali(start.year, start.month, start.day)
    return f"{_FA_WEEKDAYS[start.weekday()]} {fa_num(jd)} {_FA_MONTHS[jm - 1]} {fa_num(jy)}"


def _owner_name(db: Session, customer: Customer | None) -> str:
    if not customer:
        return ""
    if customer.owner_employee_id:
        owner = db.get(Employee, customer.owner_employee_id)
        if owner:
            return owner.full_name or ""
    return customer.created_by_name or ""


def _last_follow_for_customers(db: Session, customer_ids: list[str]) -> dict:
    last: dict[str, FollowUp] = {}
    ids = [cid for cid in customer_ids if cid]
    if not ids:
        return last
    history = (
        db.query(FollowUp)
        .filter(FollowUp.customer_id.in_(ids))
        .order_by(FollowUp.created_date.desc())
        .all()
    )
    for follow in history:
        if follow.customer_id and follow.customer_id not in last:
            last[follow.customer_id] = follow
    return last


def daily_follow_report(db: Session, actor: Employee, date_str: str | None = None, subject_id: str | None = None) -> dict:
    _can_crm(actor)
    from ..timeutil import fa_jalali_date, fa_jalali_datetime, fa_num

    day, start, end = _tehran_day_bounds(date_str)
    if actor.role not in MANAGERS:
        subject_id = actor.id
    elif not subject_id or subject_id in {"all", "team"}:
        subject_id = None
    subject = db.get(Employee, subject_id) if subject_id else None
    if subject_id and not subject:
        raise FnError("کاربر موردنظر یافت نشد", 404)

    q = db.query(FollowUp).filter(
        or_(
            and_(FollowUp.created_date >= start, FollowUp.created_date < end),
            and_(FollowUp.completed_at.isnot(None), FollowUp.completed_at >= start, FollowUp.completed_at < end),
        )
    )
    if subject_id:
        q = q.filter(FollowUp.created_by_id == subject_id)
    rows = q.order_by(FollowUp.created_date.asc(), FollowUp.id.asc()).limit(2000).all()

    customers = {}
    for row in rows:
        if row.customer_id and row.customer_id not in customers:
            customers[row.customer_id] = db.get(Customer, row.customer_id)
    last_map = _last_follow_for_customers(db, list(customers.keys()))

    items = []
    for index, row in enumerate(rows, 1):
        payload = _follow_payload(db, row)
        cust = customers.get(row.customer_id)
        last = last_map.get(row.customer_id)
        last_name = ""
        last_result = ""
        if last:
            last_name = last.created_by_name or ""
            if not last_name and last.created_by_id:
                author = db.get(Employee, last.created_by_id)
                last_name = author.full_name if author else ""
            last_result = (last.result or last.happened or last.notes or "").strip()
        items.append({
            **payload,
            "row_no": index,
            "row_no_fa": fa_num(index),
            "owner_name": _owner_name(db, cust),
            "kind_label": KIND_LABELS.get((cust.kind if cust else payload.get("customer_kind")) or "", ""),
            "status_label": FOLLOW_STATUS_FA.get(row.status, row.status or ""),
            "at_fa": fa_jalali_datetime(row.created_date),
            "due_fa": fa_jalali_datetime(row.due_at) if row.due_at else "—",
            "completed_fa": fa_jalali_datetime(row.completed_at) if row.completed_at else "",
            "last_follower_name": last_name or payload.get("created_by_name") or "",
            "last_result": last_result or (row.result or row.happened or "").strip(),
            "happened": (row.happened or row.notes or "").strip(),
            "remaining": (row.remaining or "").strip(),
            "result": (row.result or "").strip(),
        })

    board_map: dict[str, dict] = {}
    for item in items:
        key = item.get("customer_id") or item.get("id")
        bucket = board_map.get(key)
        if not bucket:
            board_map[key] = {
                "customer_id": item.get("customer_id") or "",
                "customer_name": item.get("customer_name") or "بدون مشتری",
                "kind_label": item.get("kind_label") or "",
                "customer_city": item.get("customer_city") or "",
                "customer_phone": item.get("customer_phone") or "",
                "owner_name": item.get("owner_name") or "—",
                "last_follower_name": item.get("last_follower_name") or "—",
                "last_result": item.get("last_result") or "—",
                "last_at_fa": item.get("at_fa") or "—",
                "channel_label": item.get("channel_label") or "",
                "remaining": item.get("remaining") or "—",
                "day_count": 0,
            }
            bucket = board_map[key]
        bucket["day_count"] += 1
        bucket["last_follower_name"] = item.get("last_follower_name") or bucket["last_follower_name"]
        bucket["last_result"] = item.get("last_result") or bucket["last_result"]
        bucket["last_at_fa"] = item.get("at_fa") or bucket["last_at_fa"]
        bucket["channel_label"] = item.get("channel_label") or bucket["channel_label"]
        bucket["remaining"] = item.get("remaining") or bucket["remaining"]
        bucket["owner_name"] = item.get("owner_name") or bucket["owner_name"]
    board = sorted(board_map.values(), key=lambda row: _fa_sort_key(row["customer_name"]))
    for index, row in enumerate(board, 1):
        row["row_no"] = index
        row["row_no_fa"] = fa_num(index)
        row["day_count_fa"] = fa_num(row["day_count"])

    people = sorted({item.get("created_by_name") or item.get("assigned_to_name") or "" for item in items if item.get("created_by_name") or item.get("assigned_to_name")})
    return {
        "date": day,
        "date_fa": fa_jalali_date(start),
        "date_label": _fa_day_label(start),
        "subject_id": subject.id if subject else "",
        "subject_name": subject.full_name if subject else ("همه پیگیری‌کنندگان" if actor.role in MANAGERS else actor.full_name),
        "is_manager_view": actor.role in MANAGERS,
        "items": items,
        "day_board": board if actor.role in MANAGERS else [],
        "stats": {
            "follow_count": len(items),
            "follow_count_fa": fa_num(len(items)),
            "customer_count": len(board),
            "customer_count_fa": fa_num(len(board)),
            "people_count": len([p for p in people if p]),
            "people_count_fa": fa_num(len([p for p in people if p])),
        },
    }


def export_follow_ups_xlsx(db: Session, actor: Employee, date_str: str | None = None, subject_id: str | None = None) -> bytes:
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.table import Table, TableStyleInfo

    data = daily_follow_report(db, actor, date_str, subject_id)
    book = Workbook()
    font_name = "Vazirmatn"
    title_font = Font(name=font_name, bold=True, color="FFFFFF", size=14)
    header_font = Font(name=font_name, bold=True, color="FFFFFF", size=11)
    body_font = Font(name=font_name, size=11)
    meta_font = Font(name=font_name, size=10, color="134E4A")
    title_fill = PatternFill("solid", fgColor="0F766E")
    header_fill = PatternFill("solid", fgColor="115E59")
    alt_fill = PatternFill("solid", fgColor="F0FDFA")
    meta_fill = PatternFill("solid", fgColor="CCFBF1")
    thin = Border(
        left=Side(style="thin", color="99F6E4"),
        right=Side(style="thin", color="99F6E4"),
        top=Side(style="thin", color="99F6E4"),
        bottom=Side(style="thin", color="99F6E4"),
    )
    center = Alignment(horizontal="center", vertical="center", wrap_text=True, readingOrder=2)
    right = Alignment(horizontal="right", vertical="center", wrap_text=True, readingOrder=2)

    def paint(sheet, headers, rows, widths, table_name, title, subtitle):
        sheet.sheet_view.rightToLeft = True
        sheet.sheet_properties.tabColor = "0F766E"
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.fitToPage = True
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        sheet.page_setup.rightToLeft = True
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        last_col = get_column_letter(len(headers))
        sheet.merge_cells(f"A1:{last_col}1")
        sheet.merge_cells(f"A2:{last_col}2")
        t = sheet.cell(1, 1, title)
        t.font = title_font
        t.fill = title_fill
        t.alignment = center
        m = sheet.cell(2, 1, subtitle)
        m.font = meta_font
        m.fill = meta_fill
        m.alignment = right
        for col in range(2, len(headers) + 1):
            sheet.cell(1, col).fill = title_fill
            sheet.cell(2, col).fill = meta_fill
        for col, title_text in enumerate(headers, 1):
            cell = sheet.cell(3, col, title_text)
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = center
            cell.border = thin
        for r_i, values in enumerate(rows, 4):
            for col, value in enumerate(values, 1):
                cell = sheet.cell(r_i, col, value if value not in (None, "") else "—")
                cell.font = body_font
                cell.alignment = center if col in {1, 2, 4, 6, 11, 12} else right
                cell.border = thin
                if (r_i - 3) % 2 == 0:
                    cell.fill = alt_fill
        for col, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(col)].width = width
        sheet.row_dimensions[1].height = 28
        sheet.row_dimensions[2].height = 22
        sheet.row_dimensions[3].height = 24
        for r_i in range(4, 4 + len(rows)):
            sheet.row_dimensions[r_i].height = 36
        sheet.freeze_panes = "A4"
        if rows:
            table = Table(displayName=table_name, ref=f"A3:{last_col}{3 + len(rows)}")
            table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
            sheet.add_table(table)
        sheet.print_title_rows = "1:3"
        sheet.sheet_view.zoomScale = 120

    log_headers = [
        "ردیف", "ساعت ثبت", "طرف پیگیری", "نوع", "شهر", "کانال",
        "چه اتفاقی افتاد", "نتیجه", "کار باقی‌مانده", "پیگیری‌کننده", "مسئول پرونده", "وضعیت", "موعد بعدی",
    ]
    log_rows = [
        [
            item["row_no_fa"],
            item.get("at_fa") or "—",
            item.get("customer_name") or "بدون مشتری",
            item.get("kind_label") or "—",
            item.get("customer_city") or "—",
            item.get("channel_label") or "—",
            item.get("happened") or "—",
            item.get("result") or item.get("last_result") or "—",
            item.get("remaining") or "—",
            item.get("created_by_name") or item.get("assigned_to_name") or "—",
            item.get("owner_name") or "—",
            item.get("status_label") or "—",
            item.get("due_fa") or "—",
        ]
        for item in data["items"]
    ]
    sheet = book.active
    sheet.title = "پیگیری‌های روزانه"
    paint(
        sheet,
        log_headers,
        log_rows,
        [8, 22, 26, 12, 14, 16, 36, 28, 28, 20, 20, 14, 22],
        "FollowLog",
        "گزارش روزانه پیگیری‌ها",
        f"{data['date_label']}  ·  {data['subject_name']}  ·  {data['stats']['follow_count_fa']} پیگیری  ·  {data['stats']['customer_count_fa']} پرونده",
    )

    if data["is_manager_view"]:
        board_headers = [
            "ردیف", "طرف پیگیری", "نوع", "شهر", "مسئول پرونده",
            "آخرین پیگیر", "زمان آخرین پیگیری", "نتیجه آخرین پیگیر", "کار باقی‌مانده", "تعداد پیگیری امروز",
        ]
        board_rows = [
            [
                row["row_no_fa"],
                row["customer_name"],
                row["kind_label"] or "—",
                row["customer_city"] or "—",
                row["owner_name"] or "—",
                row["last_follower_name"] or "—",
                row["last_at_fa"] or "—",
                row["last_result"] or "—",
                row["remaining"] or "—",
                row["day_count_fa"],
            ]
            for row in data["day_board"]
        ]
        board_sheet = book.create_sheet("نمای روز مدیر")
        paint(
            board_sheet,
            board_headers,
            board_rows,
            [8, 26, 12, 14, 22, 20, 22, 40, 32, 16],
            "DayBoard",
            "تمام پیگیری‌های روز — مسئول پرونده و آخرین پیگیر",
            f"{data['date_label']}  ·  {data['subject_name']}",
        )

    out = BytesIO()
    book.save(out)
    return out.getvalue()
