"""G4T-106: vòng đời engagement (thông tin, trạng thái, người tạo / sửa / đóng)."""
import sqlalchemy as sa
from alembic import op

revision = "g4t106_engagement_lifecycle"
down_revision = "g4t55_entity_scoped_hash"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("engagements") as batch:
        batch.add_column(sa.Column("name", sa.String(255), nullable=True))
        batch.add_column(sa.Column("description", sa.Text(), nullable=True))
        batch.add_column(sa.Column("fiscal_year", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("status", sa.String(16), nullable=False, server_default="active"))
        batch.add_column(sa.Column("created_by", sa.String(128), nullable=True))
        batch.add_column(sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                                   server_default=sa.text("CURRENT_TIMESTAMP")))
        batch.add_column(sa.Column("updated_by", sa.String(128), nullable=True))
        batch.add_column(sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("closed_by", sa.String(128), nullable=True))
        batch.add_column(sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("close_reason", sa.Text(), nullable=True))
        batch.create_check_constraint("ck_engagements_status", "status IN ('active', 'closed')")


def downgrade() -> None:
    with op.batch_alter_table("engagements") as batch:
        batch.drop_constraint("ck_engagements_status", type_="check")
        for column in ("close_reason", "closed_at", "closed_by", "updated_at", "updated_by", "created_at",
                       "created_by", "status", "fiscal_year", "description", "name"):
            batch.drop_column(column)
