"""saved_jobs.score integer -> float

The deterministic matcher emits fractional, sometimes negative scores; the
column dates from the LLM ranker's 0-100 integer. Existing integer values
widen losslessly.

Revision ID: a1b7c4e90f21
Revises: 781953e7bc0d
Create Date: 2026-08-09

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a1b7c4e90f21"
down_revision: str | Sequence[str] | None = "781953e7bc0d"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column(
        "saved_jobs",
        "score",
        existing_type=sa.Integer(),
        type_=sa.Float(),
        existing_nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "saved_jobs",
        "score",
        existing_type=sa.Float(),
        type_=sa.Integer(),
        existing_nullable=True,
        postgresql_using="score::integer",
    )
