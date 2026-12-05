"""Draft G4T-65: engagement registry and scoped grants."""

import sqlalchemy as sa
from alembic import op

revision = "g4t65_engagement_roles"
down_revision = "d83358b75ff4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "engagements",
        sa.Column("client_id", sa.String(36), sa.ForeignKey("clients.id"), primary_key=True),
        sa.Column("code", sa.String(64), primary_key=True),
    )
    op.execute(sa.text(
        "INSERT INTO engagements (client_id, code) "
        "SELECT DISTINCT client_id, engagement_id FROM batches"
    ))
    op.create_table(
        "user_engagement_roles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("client_id", sa.String(36), nullable=False),
        sa.Column("engagement_id", sa.String(64), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("granted_by", sa.String(128), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["client_id", "engagement_id"], ["engagements.client_id", "engagements.code"],
            name="fk_engagement_roles_engagement",
        ),
        sa.CheckConstraint(
            "role IN ('requester', 'reviewer', 'engagement_manager')",
            name="ck_engagement_roles_role",
        ),
    )
    op.create_index(
        "uq_engagement_role_active",
        "user_engagement_roles",
        ["user_id", "client_id", "engagement_id", "role"],
        unique=True,
        sqlite_where=sa.text("revoked_at IS NULL"),
        postgresql_where=sa.text("revoked_at IS NULL"),
    )


    op.create_table(
        "user_system_roles",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("granted_by", sa.String(128), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("role = 'administrator'", name="ck_system_roles_role"),
    )
    op.create_index(
        "uq_system_role_active", "user_system_roles", ["user_id", "role"],
        unique=True,
        sqlite_where=sa.text("revoked_at IS NULL"),
        postgresql_where=sa.text("revoked_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_table("user_system_roles")
    op.drop_table("user_engagement_roles")
    op.drop_table("engagements")
