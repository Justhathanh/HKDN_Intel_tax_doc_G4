from alembic import op
import sqlalchemy as sa


revision = "g4t116_system_notifications"
down_revision = "g4t115_force_password_change"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "UPDATE password_reset_requests "
        "SET status = 'expired', token_hash = NULL, token_expires_at = NULL "
        "WHERE status IN ('pending', 'approved')"
    )
    op.create_table(
        "system_notifications",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("recipient_user_id", sa.String(length=128), nullable=False),
        sa.Column("notification_type", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["recipient_user_id"],
            ["user_accounts.user_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_system_notifications_recipient_read_created",
        "system_notifications",
        ["recipient_user_id", "read_at", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_system_notifications_recipient_read_created",
        table_name="system_notifications",
    )
    op.drop_table("system_notifications")
