from alembic import op
import sqlalchemy as sa


revision = "g4t118_user_account_trash"
down_revision = "g4t117_trash"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_accounts", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("user_accounts", sa.Column("deleted_by", sa.String(length=128), nullable=True))
    op.add_column("user_accounts", sa.Column("deleted_was_active", sa.Boolean(), nullable=True))
    op.create_index(
        "ix_user_accounts_deleted_at_deleted_by",
        "user_accounts",
        ["deleted_at", "deleted_by"],
    )


def downgrade() -> None:
    op.drop_index("ix_user_accounts_deleted_at_deleted_by", table_name="user_accounts")
    op.drop_column("user_accounts", "deleted_was_active")
    op.drop_column("user_accounts", "deleted_by")
    op.drop_column("user_accounts", "deleted_at")
