"""Evolve SQLite/Postgres CRM columns without dropping live data."""
from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine


CUSTOMER_COLUMNS = {
    "neighborhood": "VARCHAR(120) DEFAULT ''",
    "specialty": "VARCHAR(160) DEFAULT ''",
    "brands": "JSON",
    "products": "JSON",
    "brand_other": "JSON",
    "general_interests": "JSON",
    "last_activity_summary": "TEXT DEFAULT ''",
    "last_follow_up_at": "DATETIME",
    "created_by_id": "VARCHAR(36)",
    "created_by_name": "VARCHAR(200) DEFAULT ''",
}

FOLLOWUP_COLUMNS = {
    "channel": "VARCHAR(32) DEFAULT 'call'",
    "happened": "TEXT DEFAULT ''",
    "remaining": "TEXT DEFAULT ''",
    "created_by_name": "VARCHAR(200) DEFAULT ''",
}

ORDER_LINE_COLUMNS = {
    "product_id": "VARCHAR(80) DEFAULT ''",
    "brand_id": "VARCHAR(40) DEFAULT ''",
}

EMPLOYEE_SOP_COLUMNS = {
    "sop_overview": "TEXT DEFAULT ''",
    "sop_items": "TEXT DEFAULT '[]'",
    "sop_updated_at": "VARCHAR(40) DEFAULT ''",
    "sop_updated_by": "VARCHAR(200) DEFAULT ''",
}

DUMMY_CUSTOMER_NAMES = ("هتل اسپیناس پالاس",)
DUMMY_CUSTOMER_EMAILS = ("vip@espinas.example",)


def _add_missing(conn, table: str, existing: set[str], wanted: dict[str, str]) -> None:
    for name, ddl in wanted.items():
        if name not in existing:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def _sqlite_rebuild_customer_kind(conn) -> None:
    row = conn.execute(text("SELECT sql FROM sqlite_master WHERE type='table' AND name='customers'")).fetchone()
    if not row or not row[0]:
        return
    sql = row[0]
    if "'clinic'" in sql and "'doctor'" in sql and "'company'" not in sql:
        return
    conn.execute(text("PRAGMA foreign_keys=OFF"))
    cols = {row[1] for row in conn.execute(text("PRAGMA table_info(customers)")).fetchall()}

    def col(name: str, fallback: str = "''"):
        return name if name in cols else fallback

    conn.execute(text(
        """
        CREATE TABLE customers_new (
            id VARCHAR(36) NOT NULL PRIMARY KEY,
            created_date DATETIME,
            updated_date DATETIME,
            version INTEGER DEFAULT 1,
            code VARCHAR(40) NOT NULL,
            name VARCHAR(300) NOT NULL,
            kind VARCHAR(20) DEFAULT 'clinic',
            status VARCHAR(20) DEFAULT 'active',
            owner_employee_id VARCHAR(36),
            created_by_id VARCHAR(36),
            created_by_name VARCHAR(200) DEFAULT '',
            department VARCHAR(80) DEFAULT '',
            city VARCHAR(80) DEFAULT '',
            neighborhood VARCHAR(120) DEFAULT '',
            phone VARCHAR(40) DEFAULT '',
            email VARCHAR(255) DEFAULT '',
            specialty VARCHAR(160) DEFAULT '',
            notes TEXT DEFAULT '',
            tags JSON,
            brands JSON,
            products JSON,
            brand_other JSON,
            general_interests JSON,
            last_activity_summary TEXT DEFAULT '',
            last_follow_up_at DATETIME,
            next_follow_up_at DATETIME,
            CHECK (kind IN ('clinic','doctor')),
            CHECK (status IN ('active','inactive','lead'))
        )
        """
    ))
    conn.execute(text(
        f"""
        INSERT INTO customers_new (
            id, created_date, updated_date, version, code, name, kind, status,
            owner_employee_id, created_by_id, created_by_name, department, city, neighborhood, phone, email, specialty,
            notes, tags, brands, products, brand_other, general_interests,
            last_activity_summary, last_follow_up_at, next_follow_up_at
        )
        SELECT
            id, created_date, updated_date, version, code, name,
            CASE kind WHEN 'doctor' THEN 'doctor' WHEN 'individual' THEN 'doctor' ELSE 'clinic' END,
            CASE WHEN status IN ('active','inactive','lead') THEN status ELSE 'active' END,
            owner_employee_id, {col('created_by_id', 'NULL')}, {col('created_by_name')}, department, city,
            {col('neighborhood')}, phone, email, {col('specialty')},
            notes, tags, {col('brands', "'[]'")}, {col('products', "'[]'")},
            {col('brand_other', "'{{}}'")}, {col('general_interests', "'[]'")},
            {col('last_activity_summary')}, {col('last_follow_up_at', 'NULL')}, next_follow_up_at
        FROM customers
        """
    ))
    conn.execute(text("DROP TABLE customers"))
    conn.execute(text("ALTER TABLE customers_new RENAME TO customers"))
    conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS uq_customer_code ON customers (code)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_customers_owner_status ON customers (owner_employee_id, status)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_customers_status ON customers (status)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_customers_code ON customers (code)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_customers_next_follow_up_at ON customers (next_follow_up_at)"))
    conn.execute(text("CREATE INDEX IF NOT EXISTS ix_customers_last_follow_up_at ON customers (last_follow_up_at)"))
    conn.execute(text("PRAGMA foreign_keys=ON"))


def purge_dummy_crm(conn) -> None:
    names = ",".join(f"'{n}'" for n in DUMMY_CUSTOMER_NAMES)
    emails = ",".join(f"'{e}'" for e in DUMMY_CUSTOMER_EMAILS)
    rows = conn.execute(text(
        f"SELECT id FROM customers WHERE name IN ({names}) OR email IN ({emails})"
    )).fetchall()
    ids = [r[0] for r in rows]
    if not ids:
        return
    quoted = ",".join(f"'{i}'" for i in ids)
    conn.execute(text(f"DELETE FROM follow_ups WHERE customer_id IN ({quoted})"))
    conn.execute(text(
        f"DELETE FROM order_lines WHERE order_id IN (SELECT id FROM orders WHERE customer_id IN ({quoted}))"
    ))
    conn.execute(text(f"DELETE FROM orders WHERE customer_id IN ({quoted})"))
    conn.execute(text(f"DELETE FROM customer_contacts WHERE customer_id IN ({quoted})"))
    conn.execute(text(f"DELETE FROM customers WHERE id IN ({quoted})"))


def evolve_crm_schema(engine: Engine) -> None:
    insp = inspect(engine)
    tables = set(insp.get_table_names())
    dialect = engine.dialect.name
    with engine.begin() as conn:
        if "customers" in tables:
            existing = {c["name"] for c in inspect(conn).get_columns("customers")}
            _add_missing(conn, "customers", existing, CUSTOMER_COLUMNS)
            if dialect == "sqlite":
                _sqlite_rebuild_customer_kind(conn)
            else:
                conn.execute(text(
                    "UPDATE customers SET kind = CASE WHEN kind IN ('doctor','individual') THEN 'doctor' ELSE 'clinic' END "
                    "WHERE kind NOT IN ('clinic','doctor')"
                ))
        if "follow_ups" in tables:
            existing = {c["name"] for c in inspect(conn).get_columns("follow_ups")}
            _add_missing(conn, "follow_ups", existing, FOLLOWUP_COLUMNS)
        if "employees" in tables:
            existing = {c["name"] for c in inspect(conn).get_columns("employees")}
            _add_missing(conn, "employees", existing, EMPLOYEE_SOP_COLUMNS)
        if "order_lines" in tables:
            existing = {c["name"] for c in inspect(conn).get_columns("order_lines")}
            _add_missing(conn, "order_lines", existing, ORDER_LINE_COLUMNS)
        if "customers" in set(inspect(conn).get_table_names()):
            purge_dummy_crm(conn)
        if "time_entries" in tables:
            evolve_time_entries_concurrency(conn)


def evolve_time_entries_concurrency(conn) -> None:
    """v6.5 (additive, idempotent): allow several running task timers per employee.

    Adds a unique index on (employee_id, task_id) for open work entries and then
    drops the old per-employee one. No rows are touched; the new rule is strictly
    weaker than the old one, so existing data always satisfies it."""
    conn.execute(text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_time_entries_open_work_task ON time_entries (employee_id, task_id) "
        "WHERE ended_at IS NULL AND kind = 'work'"
    ))
    conn.execute(text("DROP INDEX IF EXISTS uq_time_entries_open_work"))
