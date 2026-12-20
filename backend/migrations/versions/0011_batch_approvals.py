"""G4T-33: bảng batch_approvals ghi mỗi lần Manager duyệt / trả hồ sơ trong lô."""
import sqlalchemy as sa
from alembic import op

revision = "g4t33_batch_approvals"
down_revision = "g4t98_review_workflow"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "batch_approvals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("client_id", sa.String(36), sa.ForeignKey("clients.id"), nullable=False),
        sa.Column("batch_id", sa.String(36), nullable=False),
        sa.Column("engagement_id", sa.String(64), nullable=False),
        sa.Column("decision", sa.String(16), nullable=False),
        sa.Column("document_ids", sa.JSON(), nullable=False),
        sa.Column("excluded", sa.JSON(), nullable=False),
        sa.Column("returned_to", sa.String(16), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("correlation_id", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "client_id"], ["batches.id", "batches.client_id"],
                                name="fk_batch_approvals_batch_client"),
        sa.CheckConstraint("decision IN ('approved', 'returned')", name="ck_batch_approvals_decision"),
    )
    op.create_index("ix_batch_approvals_client_id", "batch_approvals", ["client_id"])
    op.create_index("ix_batch_approvals_batch_created", "batch_approvals", ["batch_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_batch_approvals_batch_created", table_name="batch_approvals")
    op.drop_index("ix_batch_approvals_client_id", table_name="batch_approvals")
    op.drop_table("batch_approvals")
