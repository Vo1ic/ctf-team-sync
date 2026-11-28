"""Pinned notice and pause on projects; resource and kind on claims."""

import sqlalchemy as sa
from alembic import op

revision = "c3f6b9e4d2a7"
down_revision = "b2e5a8d3c1f6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "projects", sa.Column("notice_text", sa.Text(), nullable=False, server_default="")
    )
    op.add_column("projects", sa.Column("notice_at", sa.DateTime(timezone=True)))
    op.add_column("projects", sa.Column("notice_by_id", sa.String(36)))
    op.add_column(
        "projects", sa.Column("paused", sa.Boolean(), nullable=False, server_default="false")
    )
    op.add_column(
        "claims", sa.Column("resource", sa.String(120), nullable=False, server_default="")
    )
    op.add_column(
        "claims", sa.Column("kind", sa.String(12), nullable=False, server_default="direction")
    )


def downgrade():
    op.drop_column("claims", "kind")
    op.drop_column("claims", "resource")
    op.drop_column("projects", "paused")
    op.drop_column("projects", "notice_by_id")
    op.drop_column("projects", "notice_at")
    op.drop_column("projects", "notice_text")
