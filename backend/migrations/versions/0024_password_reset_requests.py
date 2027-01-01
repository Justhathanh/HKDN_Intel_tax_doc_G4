from alembic import op
import sqlalchemy as sa


revision = "g4t113_password_reset"
down_revision = "g4t112_one_role_per_engagement"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("user_accounts", sa.Column("email", sa.String(length=320), nullable=True))
    op.create_index(
        "uq_user_accounts_email",
        "user_accounts",
        ["email"],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
        sqlite_where=sa.text("email IS NOT NULL"),
    )
    op.create_table(
        "password_reset_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column("request_ip_hash", sa.String(length=64), nullable=False),
        sa.Column("reviewed_by", sa.String(length=128), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("token_hash", sa.String(length=64), nullable=True),
        sa.Column("token_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("token_attempts", sa.Integer(), nullable=False),
        sa.Column("token_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'denied', 'completed', 'expired', 'notification_failed')",
            name="ck_password_reset_requests_status",
        ),
        sa.CheckConstraint(
            "token_attempts >= 0 AND token_attempts <= 5",
            name="ck_password_reset_requests_token_attempts",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user_accounts.user_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_password_reset_requests_status_requested",
        "password_reset_requests",
        ["status", "requested_at"],
    )
    op.create_index(
        "ix_password_reset_requests_user_requested",
        "password_reset_requests",
        ["user_id", "requested_at"],
    )
    op.create_index(
        "ix_password_reset_requests_ip_requested",
        "password_reset_requests",
        ["request_ip_hash", "requested_at"],
    )


def downgrade() -> None:
    op.drop_table("password_reset_requests")
    op.drop_index("uq_user_accounts_email", table_name="user_accounts")
    op.drop_column("user_accounts", "email")
