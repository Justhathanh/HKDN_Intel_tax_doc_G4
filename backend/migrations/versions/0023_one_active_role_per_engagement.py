"""G4T-112: one active business role per user and engagement."""
from alembic import op
import sqlalchemy as sa

revision = "g4t112_one_role_per_engagement"
down_revision = "g4t111_remove_global_business_role"
branch_labels = None
depends_on = None

INDEX = "uq_engagement_role_active"


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    indexes = {item["name"] for item in inspector.get_indexes("user_engagement_roles")}
    conflicts = bind.execute(sa.text("""
        SELECT user_id, client_id, engagement_id, COUNT(*) AS active_roles
        FROM user_engagement_roles
        WHERE revoked_at IS NULL
        GROUP BY user_id, client_id, engagement_id
        HAVING COUNT(*) > 1
    """)).mappings().all()
    if conflicts:
        sample = ", ".join(
            f"{row['user_id']}@{row['client_id']}/{row['engagement_id']}"
            for row in conflicts[:10]
        )
        raise RuntimeError(
            "Cannot enforce one active role per engagement; resolve duplicate assignments: "
            + sample
        )

    if INDEX in indexes:
        op.drop_index(INDEX, table_name="user_engagement_roles")
    op.create_index(
        INDEX,
        "user_engagement_roles",
        ["user_id", "client_id", "engagement_id"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
        sqlite_where=sa.text("revoked_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(INDEX, table_name="user_engagement_roles")
    op.create_index(
        INDEX,
        "user_engagement_roles",
        ["user_id", "client_id", "engagement_id", "role"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
        sqlite_where=sa.text("revoked_at IS NULL"),
    )
