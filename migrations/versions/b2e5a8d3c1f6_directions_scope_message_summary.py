"""Directions (claims), scope approval on projects, summary and refs on messages."""

import sqlalchemy as sa
from alembic import op

revision = "b2e5a8d3c1f6"
down_revision = "a1d4f7c2e9b3"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("scope_approved_by_id", sa.String(36)))
    op.add_column("projects", sa.Column("scope_approved_at", sa.DateTime(timezone=True)))
    op.add_column("projects", sa.Column("scope_note", sa.Text(), nullable=False, server_default=""))
    op.add_column(
        "projects",
        sa.Column("scope_rules_digest", sa.String(64), nullable=False, server_default=""),
    )
    op.add_column(
        "messages", sa.Column("summary", sa.String(200), nullable=False, server_default="")
    )
    op.add_column("messages", sa.Column("refs", sa.JSON(), nullable=False, server_default="[]"))
    op.create_table(
        "claims",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("name_key", sa.String(120), nullable=False),
        sa.Column("holder_id", sa.String(36), nullable=False),
        sa.Column("note", sa.String(300), nullable=False, server_default=""),
        sa.Column("task_id", sa.String(36)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.UniqueConstraint("project_id", "id"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["project_id", "holder_id"], ["actors.project_id", "actors.id"]),
        sa.ForeignKeyConstraint(["project_id", "task_id"], ["tasks.project_id", "tasks.id"]),
    )
    op.create_index("ix_claims_project_id", "claims", ["project_id"])
    op.create_index("ix_claims_name", "claims", ["project_id", "name_key"])


def downgrade():
    op.drop_table("claims")
    op.drop_column("messages", "refs")
    op.drop_column("messages", "summary")
    op.drop_column("projects", "scope_rules_digest")
    op.drop_column("projects", "scope_note")
    op.drop_column("projects", "scope_approved_at")
    op.drop_column("projects", "scope_approved_by_id")
