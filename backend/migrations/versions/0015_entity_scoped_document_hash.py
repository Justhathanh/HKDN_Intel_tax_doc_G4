"""Scope original-file deduplication to the assigned legal entity and engagement."""
from alembic import op

revision = "g4t55_entity_scoped_hash"
down_revision = "g4t98_reviewer_done"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("documents") as batch:
        batch.drop_constraint("uq_documents_client_sha256", type_="unique")
        batch.create_unique_constraint(
            "uq_documents_client_entity_engagement_sha256",
            ["client_id", "entity_id", "engagement_id", "sha256"],
        )


def downgrade() -> None:
    # Downgrade can fail if the upgraded database already contains identical
    # bytes under two TaxEntities of the same Client; those are now valid rows.
    with op.batch_alter_table("documents") as batch:
        batch.drop_constraint("uq_documents_client_entity_engagement_sha256", type_="unique")
        batch.create_unique_constraint(
            "uq_documents_client_sha256",
            ["client_id", "sha256"],
        )
