"""initial shatouflow schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-09-18
"""
from alembic import op
from sqlalchemy.orm import Session

from app.db import Base
from app import models  # noqa: F401

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)


def downgrade() -> None:
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind)
