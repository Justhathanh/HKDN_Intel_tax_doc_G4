from alembic import op
import sqlalchemy as sa


revision = "g4t117_trash"
down_revision = "g4t116_system_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("submissions", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("submissions", sa.Column("deleted_by", sa.String(length=128), nullable=True))
    op.create_index(
        "ix_submissions_deleted_at_deleted_by",
        "submissions",
        ["deleted_at", "deleted_by"],
    )


def downgrade() -> None:
    op.drop_index("ix_submissions_deleted_at_deleted_by", table_name="submissions")
    op.drop_column("submissions", "deleted_by")
    op.drop_column("submissions", "deleted_at")
