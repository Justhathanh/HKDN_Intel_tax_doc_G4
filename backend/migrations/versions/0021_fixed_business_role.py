"""G4T-110: fixed business role on user accounts."""

import sqlalchemy as sa
from alembic import op

revision = "g4t110_fixed_business_role"
down_revision = "g4t109_audit_guards"
branch_labels = None
depends_on = None

BUSINESS_ROLES = ("requester", "reviewer", "engagement_manager")


def upgrade() -> None:
    bind = op.get_bind()

    op.add_column(
        "user_accounts",
        sa.Column("business_role", sa.String(32), nullable=True),
    )

    # Only one distinct active business role is allowed per user.
    rows = bind.execute(sa.text("""
        SELECT user_id, COUNT(DISTINCT role) AS role_count,
               MIN(role) AS business_role
        FROM user_engagement_roles
        WHERE revoked_at IS NULL
        GROUP BY user_id
        HAVING COUNT(DISTINCT role) > 1
    """)).mappings().all()

    if rows:
        conflicts = ", ".join(
            f"{row['user_id']} ({row['role_count']} roles)" for row in rows
        )
        raise RuntimeError(
            "Cannot migrate: users have multiple active business roles: "
            + conflicts
        )

    # Collect users known by account, engagement grant, credential or system role.
    user_ids = set(bind.execute(sa.text("""
        SELECT user_id FROM user_accounts
        UNION SELECT user_id FROM user_engagement_roles
        UNION SELECT user_id FROM user_credentials
        UNION SELECT user_id FROM user_system_roles
    """)).scalars().all())

    active_roles = dict(bind.execute(sa.text("""
        SELECT user_id, MIN(role)
        FROM user_engagement_roles
        WHERE revoked_at IS NULL
        GROUP BY user_id
    """)).all())

    existing = set(bind.execute(
        sa.text("SELECT user_id FROM user_accounts")
    ).scalars().all())

    for user_id in sorted(user_ids - existing):
        bind.execute(
            sa.text("""
                INSERT INTO user_accounts (
                    user_id, business_role, is_active,
                    token_version, oidc_invalid_before,
                    created_at, updated_at
                )
                VALUES (
                    :user_id, :business_role, TRUE,
                    0, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
            """),
            {
                "user_id": user_id,
                "business_role": active_roles.get(user_id),
            },
        )

    for user_id, role in active_roles.items():
        bind.execute(
            sa.text("""
                UPDATE user_accounts
                SET business_role = :role
                WHERE user_id = :user_id
            """),
            {"user_id": user_id, "role": role},
        )

    op.create_check_constraint(
        "ck_user_accounts_business_role",
        "user_accounts",
        "business_role IS NULL OR business_role IN "
        "('requester', 'reviewer', 'engagement_manager')",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_user_accounts_business_role",
        "user_accounts",
        type_="check",
    )
    op.drop_column("user_accounts", "business_role")
