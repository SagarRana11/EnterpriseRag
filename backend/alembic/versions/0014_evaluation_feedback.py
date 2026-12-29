"""Evaluation feedback, drafts and online scores (spec 017, FR-EVL-14..19).

Revision ID: 0014_evaluation_feedback
Revises: 0013_evaluation_core
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0014_evaluation_feedback"
down_revision: str | None = "0013_evaluation_core"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOW = sa.text("now()")


def upgrade() -> None:
    op.create_table(
        "eval_feedback",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False, index=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("message_id", sa.Uuid(), nullable=False, index=True),
        sa.Column("rating", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.UniqueConstraint("user_id", "message_id", name="uq_eval_feedback_user_msg"),
        sa.CheckConstraint("rating IN (-1, 1)", name="ck_eval_feedback_rating"),
    )
    op.create_table(
        "eval_drafts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False, index=True),
        sa.Column("department_id", sa.Uuid()),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("source_ref", sa.String(128)),
        sa.Column("type", sa.String(32), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("answer", sa.Text()),
        sa.Column("evidence", JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, index=True),
        sa.Column("created_by", sa.Uuid()),
        sa.Column("decided_by", sa.Uuid()),
        sa.Column("golden_set_id", sa.Uuid(), sa.ForeignKey("eval_golden_sets.id")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "eval_online_scores",
        sa.Column("message_id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=False, index=True),
        sa.Column("faithfulness", sa.Float()),
        sa.Column("citation_validity", sa.Float()),
        sa.Column("detail", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=NOW, nullable=False),
    )
    op.create_table(
        "eval_sweep_marks",
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("mark", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("eval_sweep_marks")
    op.drop_table("eval_online_scores")
    op.drop_table("eval_drafts")
    op.drop_table("eval_feedback")
