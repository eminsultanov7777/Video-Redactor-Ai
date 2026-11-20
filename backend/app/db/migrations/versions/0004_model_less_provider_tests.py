"""allow model-less provider connectivity tests in the AI usage ledger

``ai_usage.model_id`` becomes nullable, with a CHECK constraint that a model is
required for every purpose except ``provider_test`` (a connectivity probe that
authenticates without generating text). ``provider_id`` stays required.

SQLite cannot alter a column in place, so the table is rebuilt in Alembic batch
mode: existing rows, foreign keys, the unique idempotency key and all indexes
are preserved. As with every migration after 0001, ``python -m app db upgrade``
writes and verifies a backup before running it.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-21
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

CHECK_NAME = "model_required_except_provider_test"
CHECK_SQL = "model_id IS NOT NULL OR purpose = 'provider_test'"


def upgrade() -> None:
    with op.batch_alter_table("ai_usage", schema=None) as batch_op:
        batch_op.alter_column("model_id", existing_type=sa.String(length=128), nullable=True)
        batch_op.create_check_constraint(op.f(f"ck_ai_usage_{CHECK_NAME}"), CHECK_SQL)


def downgrade() -> None:
    bind = op.get_bind()
    model_less = bind.execute(sa.text("SELECT count(*) FROM ai_usage WHERE model_id IS NULL")).scalar_one()
    if model_less:
        # Refuse rather than delete audit history or invent a model ID.
        raise RuntimeError(
            f"cannot downgrade below 0004: {model_less} model-less provider_test ledger row(s) exist; "
            "restore the pre-upgrade backup instead"
        )
    with op.batch_alter_table("ai_usage", schema=None) as batch_op:
        batch_op.drop_constraint(op.f(f"ck_ai_usage_{CHECK_NAME}"), type_="check")
        batch_op.alter_column("model_id", existing_type=sa.String(length=128), nullable=False)
