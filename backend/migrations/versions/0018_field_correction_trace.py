"""G4T-103: lý do sửa theo từng trường và ghi chú của Requester theo từng trường."""
import sqlalchemy as sa
from alembic import op

revision = "g4t103_field_correction_trace"
down_revision = "g4t105_reject_resubmit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("extracted_fields") as batch:
        batch.add_column(sa.Column("correction_reason", sa.Text(), nullable=True))
    with op.batch_alter_table("documents") as batch:
        batch.add_column(sa.Column("triage_field_issues", sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("documents") as batch:
        batch.drop_column("triage_field_issues")
    with op.batch_alter_table("extracted_fields") as batch:
        batch.drop_column("correction_reason")
