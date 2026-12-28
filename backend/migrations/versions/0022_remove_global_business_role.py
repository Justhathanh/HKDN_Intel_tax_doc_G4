"""G4T-110: remove the obsolete account-global business role.

The earlier draft of revision g4t110_fixed_business_role added a single role
to UserAccount. Business roles are actually scoped by client + engagement.
This follow-up safely removes the draft column on databases that applied it;
fresh databases (where 0021 is now a no-op) are left unchanged.
"""
from alembic import op
import sqlalchemy as sa

revision = "g4t111_remove_global_business_role"
down_revision = "g4t110_fixed_business_role"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()

    # Every active assignment must resolve to an account profile. The previous
    # draft migration created these rows; preserve that compatibility without
    # assigning any account-global business role.
    bind.execute(sa.text("""
        INSERT INTO user_accounts (
            user_id, is_active, token_version, oidc_invalid_before,
            created_at, updated_at
        )
        SELECT known.user_id, TRUE, 0, 0, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
        FROM (
            SELECT user_id FROM user_engagement_roles
            UNION SELECT user_id FROM user_credentials
            UNION SELECT user_id FROM user_system_roles
        ) AS known
        WHERE NOT EXISTS (
            SELECT 1 FROM user_accounts AS accounts
            WHERE accounts.user_id = known.user_id
        )
    """))

    inspector = sa.inspect(bind)
    columns = {column["name"] for column in inspector.get_columns("user_accounts")}
    if "business_role" not in columns:
        return

    checks = inspector.get_check_constraints("user_accounts")
    has_role_check = any(
        item.get("name") == "ck_user_accounts_business_role"
        for item in checks
    )
    with op.batch_alter_table("user_accounts") as batch:
        if has_role_check:
            batch.drop_constraint("ck_user_accounts_business_role", type_="check")
        batch.drop_column("business_role")


def downgrade() -> None:
    # Deliberately no reverse migration: the removed global role cannot be
    # reconstructed without inventing one role from potentially many grants.
    pass
