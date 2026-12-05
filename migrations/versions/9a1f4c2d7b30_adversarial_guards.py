"""adversarial validation and assistant guards

Revision ID: 9a1f4c2d7b30
Revises: 22b925bd9b67
Create Date: 2026-12-05 21:40:00.000000
"""
from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "9a1f4c2d7b30"
down_revision: str | None = "22b925bd9b67"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "validation_runs",
        sa.Column(
            "targets_json",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )
    op.add_column(
        "assistant_tasks",
        sa.Column(
            "config_generation",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("'none'"),
        ),
    )


def downgrade() -> None:
    op.drop_column("assistant_tasks", "config_generation")
    op.drop_column("validation_runs", "targets_json")
