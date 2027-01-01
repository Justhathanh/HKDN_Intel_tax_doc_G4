from alembic import op
import sqlalchemy as sa


revision = "g4t114_tax_intelligence"
down_revision = "g4t113_password_reset"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tax_rule_versions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("effective_from", sa.Date(), nullable=False),
        sa.Column("source_url", sa.String(length=2048), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("version", name="uq_tax_rule_versions_version"),
        sa.UniqueConstraint("effective_from", name="uq_tax_rule_versions_effective_from"),
    )
    op.create_index(
        "ix_tax_rule_versions_effective_from",
        "tax_rule_versions",
        ["effective_from"],
    )
    op.create_table(
        "tax_reconciliations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("client_id", sa.String(length=36), nullable=False),
        sa.Column("batch_id", sa.String(length=36), nullable=False),
        sa.Column("period", sa.String(length=7), nullable=False),
        sa.Column("rule_version", sa.String(length=64), nullable=False),
        sa.Column("requested_by", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("result", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["batch_id", "client_id"], ["batches.id", "batches.client_id"],
                                name="fk_tax_reconciliations_batch_client"),
        sa.ForeignKeyConstraint(["client_id"], ["clients.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_tax_reconciliations_client_id", "tax_reconciliations", ["client_id"])
    op.create_index("ix_tax_reconciliations_batch_id", "tax_reconciliations", ["batch_id"])
    op.create_index(
        "ix_tax_reconciliations_batch_created",
        "tax_reconciliations",
        ["batch_id", "created_at"],
    )


def downgrade() -> None:
    op.drop_table("tax_reconciliations")
    op.drop_index("ix_tax_rule_versions_effective_from", table_name="tax_rule_versions")
    op.drop_table("tax_rule_versions")
