"""Research repository: head, record index and verified shared tools."""

import sqlalchemy as sa
from alembic import op

revision = "a1d4f7c2e9b3"
down_revision = "f3c9a1d2b7e4"
branch_labels = None
depends_on = None


def scoped():
    return (
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("project_id", sa.String(36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_id", "id"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
    )


def upgrade():
    op.create_table(
        "repo_states",
        sa.Column("project_id", sa.String(36), primary_key=True),
        sa.Column("head", sa.String(40), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
    )
    op.create_table(
        "repo_records",
        *scoped(),
        sa.Column("path", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("record_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("status", sa.String(32), nullable=False, server_default=""),
        sa.Column("severity", sa.String(16), nullable=False, server_default=""),
        sa.Column("based_on", sa.JSON(), nullable=False),
        sa.Column("refutes", sa.JSON(), nullable=False),
        sa.Column("author_id", sa.String(36)),
        sa.Column("commit", sa.String(40), nullable=False, server_default=""),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_id", "path"),
    )
    op.create_index("ix_repo_records_project_id", "repo_records", ["project_id"])
    op.create_index("ix_repo_records_kind", "repo_records", ["project_id", "kind"])
    op.create_table(
        "repo_tools",
        *scoped(),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("tree", sa.String(40), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("decided_by_id", sa.String(36), nullable=False),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id", "decided_by_id"], ["actors.project_id", "actors.id"]
        ),
        sa.UniqueConstraint("project_id", "name"),
        sa.CheckConstraint("status IN ('verified','rejected')", name="repo_tool_status"),
    )
    op.create_index("ix_repo_tools_project_id", "repo_tools", ["project_id"])


def downgrade():
    op.drop_table("repo_tools")
    op.drop_table("repo_records")
    op.drop_table("repo_states")
