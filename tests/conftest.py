from __future__ import annotations

import os
import tempfile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

os.environ["DATABASE_URL"] = "sqlite://"
os.environ["SEED_DEMO"] = "false"
os.environ["APP_ENV"] = "test"
os.environ["ALLOW_PUBLIC_REGISTER"] = "false"


@pytest.fixture
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "test.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("SEED_DEMO", "false")
    monkeypatch.setenv("APP_ENV", "test")

    from app import config as cfg
    cfg.settings.database_url = f"sqlite:///{db_path.as_posix()}"
    cfg.settings.seed_demo = False
    cfg.settings.app_env = "test"
    cfg.settings.allow_public_register = False
    cfg.settings.uploads_dir = tmp_path / "uploads"
    cfg.settings.reports_dir = tmp_path / "reports"
    cfg.settings.uploads_dir.mkdir(exist_ok=True)
    cfg.settings.reports_dir.mkdir(exist_ok=True)

    from app import db as dbmod
    from sqlalchemy import event
    from app.db import Base
    from app import models  # noqa: F401 — register metadata before create_all

    engine = create_engine(cfg.settings.database_url, connect_args={"check_same_thread": False}, future=True)

    @event.listens_for(engine, "connect")
    def _fk(dbapi_connection, _):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    TestingSession = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    Base.metadata.create_all(bind=engine)
    from app.schema_evolve import evolve_crm_schema
    evolve_crm_schema(engine)
    dbmod.engine = engine
    dbmod.SessionLocal = TestingSession

    def override_get_db():
        db = TestingSession()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    from app.main import app
    from app import main as mainmod
    mainmod.SessionLocal = TestingSession
    from app.db import get_db
    app.dependency_overrides[get_db] = override_get_db

    from app.models import Employee
    from app.security import hash_password
    db = TestingSession()
    admin = Employee(
        full_name="ساره شکاری",
        email="admin@shatouflow.ir",
        password=hash_password("ShatouFlow@1405"),
        must_change_password=False,
        role="super_admin",
        department="Management",
        is_active=True,
        status="active",
    )
    user = Employee(
        full_name="محدثه مرادی",
        email="user@shatouflow.ir",
        password=hash_password("ShatouFlow@1405"),
        must_change_password=False,
        role="user",
        department="Marketing",
        is_active=True,
        status="active",
        manager_id=None,
    )
    db.add_all([admin, user])
    db.commit()
    admin_id, user_id = admin.id, user.id
    db.close()

    with TestClient(app) as c:
        c.admin_id = admin_id
        c.user_id = user_id
        yield c
    app.dependency_overrides.clear()


def login(client: TestClient, email: str, password: str = "ShatouFlow@1405"):
    res = client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return res.json()["employee"]
