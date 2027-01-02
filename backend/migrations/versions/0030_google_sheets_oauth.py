from alembic import op
import sqlalchemy as sa

revision = "g4t119_google_sheets_oauth"
down_revision = "g4t118_user_account_trash"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("google_sheets_connections",
        sa.Column("user_id", sa.String(128), sa.ForeignKey("user_accounts.user_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("google_sub", sa.String(255), nullable=False, unique=True),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("encrypted_refresh", sa.Text(), nullable=False))


def downgrade():
    op.drop_table("google_sheets_connections")
