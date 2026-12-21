"""Add DONE to the Reviewer workflow state constraint."""
import sqlalchemy as sa
from alembic import op

revision = "g4t98_reviewer_done"
down_revision = "g4t60_export_api"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("documents") as batch:
        batch.drop_constraint("ck_documents_review_status", type_="check")
        batch.create_check_constraint(
            "ck_documents_review_status",
            "review_status IS NULL OR review_status IN ('IN_REVIEW', 'DONE', 'WAITING_MANAGER_APPROVAL', "
            "'NEEDS_RESUBMISSION', 'PROCESSING_RETRY', 'MANUAL_INVESTIGATION', 'APPROVED', 'RETURNED')",
        )


def downgrade() -> None:
    with op.batch_alter_table("documents") as batch:
        batch.drop_constraint("ck_documents_review_status", type_="check")
        batch.create_check_constraint(
            "ck_documents_review_status",
            "review_status IS NULL OR review_status IN ('IN_REVIEW', 'WAITING_MANAGER_APPROVAL', "
            "'NEEDS_RESUBMISSION', 'PROCESSING_RETRY', 'MANUAL_INVESTIGATION', 'APPROVED', 'RETURNED')",
        )
