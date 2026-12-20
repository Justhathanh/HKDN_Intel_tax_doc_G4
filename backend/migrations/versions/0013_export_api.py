"""G4T-60: phạm vi và manifest cho export_jobs (engagement, lô, checksum, manifest)."""
import sqlalchemy as sa
from alembic import op

revision = "g4t60_export_api"
down_revision = "merge_approval_audit_heads"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("export_jobs") as batch:
        batch.add_column(sa.Column("engagement_id", sa.String(64), nullable=True))
        batch.add_column(sa.Column("batch_id", sa.String(36), nullable=True))
        batch.add_column(sa.Column("checksum", sa.String(64), nullable=True))
        batch.add_column(sa.Column("manifest", sa.JSON(), nullable=True))
        batch.create_index("ix_export_jobs_batch_id", ["batch_id"])


def downgrade() -> None:
    with op.batch_alter_table("export_jobs") as batch:
        batch.drop_index("ix_export_jobs_batch_id")
        batch.drop_column("manifest")
        batch.drop_column("checksum")
        batch.drop_column("batch_id")
        batch.drop_column("engagement_id")
