"""Persist one Google Spreadsheet destination per batch."""

from alembic import op
import sqlalchemy as sa


revision = "g4t109_google_sheets_destination"
down_revision = "merge_g4t103_107_108"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "batch_export_destinations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("batch_id", sa.String(length=36), nullable=False),
        sa.Column("client_id", sa.String(length=36), nullable=False),
        sa.Column("spreadsheet_id", sa.String(length=255), nullable=True),
        sa.Column("spreadsheet_url", sa.Text(), nullable=True),
        sa.Column(
            "worksheet_title",
            sa.String(length=128),
            server_default=sa.text("'THTAX Export'"),
            nullable=False,
        ),
        sa.Column("worksheet_id", sa.Integer(), nullable=True),
        sa.Column("last_checksum", sa.String(length=64), nullable=True),
        sa.Column("last_export_job_id", sa.String(length=36), nullable=True),
        sa.Column("last_exported_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["batch_id", "client_id"],
            ["batches.id", "batches.client_id"],
            name="fk_batch_export_destinations_batch_client",
        ),
        sa.ForeignKeyConstraint(
            ["client_id"],
            ["clients.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "batch_id",
            name="uq_batch_export_destinations_batch",
        ),
    )
    op.create_index(
        "ix_batch_export_destinations_client",
        "batch_export_destinations",
        ["client_id"],
    )


def downgrade():
    op.drop_index(
        "ix_batch_export_destinations_client",
        table_name="batch_export_destinations",
    )
    op.drop_table("batch_export_destinations")
