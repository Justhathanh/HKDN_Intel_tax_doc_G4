"""G4T-105: EM Reject, Requester gửi lại hoặc thay hồ sơ bị trả (SUPERSEDED)."""
import sqlalchemy as sa
from alembic import op

revision = "g4t105_reject_resubmit"
down_revision = "g4t106_engagement_lifecycle"
branch_labels = None
depends_on = None

_OLD_STATUSES = ("'IN_REVIEW', 'DONE', 'WAITING_MANAGER_APPROVAL', 'NEEDS_RESUBMISSION', 'PROCESSING_RETRY', "
                 "'MANUAL_INVESTIGATION', 'APPROVED', 'RETURNED'")


def upgrade() -> None:
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("superseded_by", sa.String(36), nullable=True))
        batch.drop_constraint("ck_documents_review_status", type_="check")
        batch.create_check_constraint(
            "ck_documents_review_status",
            f"review_status IS NULL OR review_status IN ({_OLD_STATUSES}, 'SUPERSEDED')",
        )
    with op.batch_alter_table("batch_approvals") as batch:
        batch.drop_constraint("ck_batch_approvals_decision", type_="check")
        batch.create_check_constraint("ck_batch_approvals_decision", "decision IN ('approved', 'returned', 'rejected')")


def downgrade() -> None:
    with op.batch_alter_table("batch_approvals") as batch:
        batch.drop_constraint("ck_batch_approvals_decision", type_="check")
        batch.create_check_constraint("ck_batch_approvals_decision", "decision IN ('approved', 'returned')")
    with op.batch_alter_table("documents") as batch:
        batch.drop_constraint("ck_documents_review_status", type_="check")
        batch.create_check_constraint("ck_documents_review_status",
                                      f"review_status IS NULL OR review_status IN ({_OLD_STATUSES})")
        batch.drop_column("superseded_by")
