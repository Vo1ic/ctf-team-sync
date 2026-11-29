"""Liveness and read cursors, lapsed claims, platform problems, devices, expert contract
and answer ratings."""

import sqlalchemy as sa
from alembic import op

revision = "d4a7c1e5f8b2"
down_revision = "c3f6b9e4d2a7"
branch_labels = None
depends_on = None


def upgrade():
    add = op.add_column
    add("actors", sa.Column("last_seen_at", sa.DateTime(timezone=True)))
    add("actors", sa.Column("quiet_until", sa.DateTime(timezone=True)))
    add("actors", sa.Column("quiet_reason", sa.String(300), nullable=False, server_default=""))
    add("actors", sa.Column("silence_stage", sa.Integer(), nullable=False, server_default="0"))
    add("actors", sa.Column("seen_attention_at", sa.DateTime(timezone=True)))
    add("actors", sa.Column("seen_event_seq", sa.BigInteger(), nullable=False, server_default="0"))
    add("actors", sa.Column("device", sa.JSON()))
    add("claims", sa.Column("expiry_noted", sa.Boolean(), nullable=False, server_default="false"))
    # Claims that lapsed before this release are history, not news.
    op.execute("UPDATE claims SET expiry_noted = true WHERE expires_at < now()")
    op.create_table(
        "problems",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("source", sa.String(12), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("tool", sa.String(80), nullable=False, server_default=""),
        sa.Column("code", sa.String(80), nullable=False, server_default=""),
        sa.Column("summary", sa.String(300), nullable=False),
        sa.Column("detail", sa.Text(), nullable=False, server_default=""),
        sa.Column("expected", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False, server_default="open"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("reporters", sa.JSON(), nullable=False),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint("project_id", "id"),
        sa.UniqueConstraint("project_id", "fingerprint", name="problem_fingerprint"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.CheckConstraint(
            "status IN ('open','fixed','ignored','environment')", name="problem_status"
        ),
    )
    op.create_index("ix_problems_project_id", "problems", ["project_id"])
    add("projects", sa.Column("expert_contract", sa.Text(), nullable=False, server_default=""))
    add(
        "projects",
        sa.Column("expert_contract_version", sa.Integer(), nullable=False, server_default="1"),
    )
    add("projects", sa.Column("expert_contract_at", sa.DateTime(timezone=True)))
    add("actors", sa.Column("expert_strikes", sa.Integer(), nullable=False, server_default="0"))
    add("actors", sa.Column("expert_stopped_at", sa.DateTime(timezone=True)))
    add("actors", sa.Column("expert_stop_reason", sa.Text(), nullable=False, server_default=""))
    add("tasks", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
    add("tasks", sa.Column("retry_base", sa.Integer(), nullable=False, server_default="0"))
    add("tasks", sa.Column("answer_model", sa.String(120), nullable=False, server_default=""))
    add(
        "tasks",
        sa.Column("answer_contract_version", sa.Integer(), nullable=False, server_default="0"),
    )
    add("tasks", sa.Column("rating", sa.String(16), nullable=False, server_default=""))
    add("tasks", sa.Column("escalation", sa.String(16), nullable=False, server_default=""))
    # Questions answered before this release count as one answer each.
    op.execute("UPDATE tasks SET attempts = 1 WHERE kind = 'question' AND status = 'done'")
    op.create_table(
        "answer_ratings",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("question_id", sa.String(36), nullable=False),
        sa.Column("expert_id", sa.String(36), nullable=False),
        sa.Column("rater_id", sa.String(36), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(24), nullable=False, server_default=""),
        sa.Column("tried", sa.Text(), nullable=False, server_default=""),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("model", sa.String(120), nullable=False, server_default=""),
        sa.Column("contract_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("calibration", sa.Boolean(), nullable=False, server_default="false"),
        sa.UniqueConstraint("project_id", "id"),
        sa.UniqueConstraint("project_id", "question_id", "attempt", name="one_rating_per_answer"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["project_id", "question_id"], ["tasks.project_id", "tasks.id"]),
        sa.ForeignKeyConstraint(["project_id", "expert_id"], ["actors.project_id", "actors.id"]),
        sa.ForeignKeyConstraint(["project_id", "rater_id"], ["actors.project_id", "actors.id"]),
        sa.CheckConstraint("verdict IN ('helpful','partial','unhelpful')", name="rating_verdict"),
    )
    op.create_index("ix_answer_ratings_project_id", "answer_ratings", ["project_id"])


def downgrade():
    op.drop_table("answer_ratings")
    for table, column in (
        ("tasks", "escalation"),
        ("tasks", "rating"),
        ("tasks", "answer_contract_version"),
        ("tasks", "answer_model"),
        ("tasks", "retry_base"),
        ("tasks", "attempts"),
        ("actors", "expert_stop_reason"),
        ("actors", "expert_stopped_at"),
        ("actors", "expert_strikes"),
        ("projects", "expert_contract_at"),
        ("projects", "expert_contract_version"),
        ("projects", "expert_contract"),
    ):
        op.drop_column(table, column)
    op.drop_table("problems")
    op.drop_column("claims", "expiry_noted")
    for column in (
        "device",
        "seen_event_seq",
        "seen_attention_at",
        "silence_stage",
        "quiet_reason",
        "quiet_until",
        "last_seen_at",
    ):
        op.drop_column("actors", column)
