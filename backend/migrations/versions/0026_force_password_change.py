from alembic import op
import sqlalchemy as sa


revision = "g4t115_force_password_change"
down_revision = "g4t114_tax_intelligence"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "user_credentials",
        sa.Column(
            "must_change_password",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("user_credentials", "must_change_password")
