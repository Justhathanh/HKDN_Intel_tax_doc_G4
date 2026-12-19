"""G4T-98: cột triage / queue / trạng thái review trên documents, giá trị sửa của Reviewer, lần kiểm tra lại.

`documents.status` vẫn là trạng thái pipeline (G4T-5); workflow review dùng các cột riêng (đã thống nhất với
Thuận ngày 15/12).
"""
import sqlalchemy as sa
from alembic import op

revision = "g4t98_review_workflow"
down_revision = "g4t95_user_credentials"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("triage_decision", sa.String(24), nullable=True))
        batch.add_column(sa.Column("triage_reason", sa.Text(), nullable=True))
        batch.add_column(sa.Column("triage_by", sa.String(128), nullable=True))
        batch.add_column(sa.Column("triage_at", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("review_queue", sa.String(24), nullable=True))
        batch.add_column(sa.Column("review_status", sa.String(32), nullable=True))
        batch.create_check_constraint(
            "ck_documents_triage_decision",
            "triage_decision IS NULL OR triage_decision IN "
            "('ACCEPT', 'DUPLICATE', 'INVALID', 'IRRELEVANT', 'NEEDS_RESUBMISSION')",
        )
        batch.create_check_constraint(
            "ck_documents_review_queue",
            "review_queue IS NULL OR review_queue IN ('READY_FOR_REVIEW', 'NEEDS_CORRECTION', 'PROCESSING_ERROR')",
        )
        batch.create_check_constraint(
            "ck_documents_review_status",
            "review_status IS NULL OR review_status IN ('IN_REVIEW', 'WAITING_MANAGER_APPROVAL', "
            "'NEEDS_RESUBMISSION', 'PROCESSING_RETRY', 'MANUAL_INVESTIGATION', 'APPROVED', 'RETURNED')",
        )
        batch.create_index("ix_documents_review_queue", ["review_queue"])
        batch.create_index("ix_documents_review_status", ["review_status"])

    with op.batch_alter_table("extracted_fields") as batch:
        batch.add_column(sa.Column("corrected_value", sa.Text(), nullable=True))
        batch.add_column(sa.Column("corrected_by", sa.String(128), nullable=True))
        batch.add_column(sa.Column("corrected_at", sa.DateTime(timezone=True), nullable=True))

    with op.batch_alter_table("field_validations") as batch:
        batch.add_column(sa.Column("revision", sa.Integer(), nullable=False, server_default="0"))
    with op.batch_alter_table("document_validations") as batch:
        batch.add_column(sa.Column("revision", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("document_validations") as batch:
        batch.drop_column("revision")
    with op.batch_alter_table("field_validations") as batch:
        batch.drop_column("revision")
    with op.batch_alter_table("extracted_fields") as batch:
        batch.drop_column("corrected_at")
        batch.drop_column("corrected_by")
        batch.drop_column("corrected_value")
    with op.batch_alter_table("documents") as batch:
        batch.drop_index("ix_documents_review_status")
        batch.drop_index("ix_documents_review_queue")
        batch.drop_constraint("ck_documents_review_status", type_="check")
        batch.drop_constraint("ck_documents_review_queue", type_="check")
        batch.drop_constraint("ck_documents_triage_decision", type_="check")
        batch.drop_column("review_status")
        batch.drop_column("review_queue")
        batch.drop_column("triage_at")
        batch.drop_column("triage_by")
        batch.drop_column("triage_reason")
        batch.drop_column("triage_decision")
