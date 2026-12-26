"""G4T-107: account profiles and append-only system administration audit."""
import sqlalchemy as sa
from alembic import op

revision = "g4t107_admin_accounts"
down_revision = "g4t55_entity_scoped_hash"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "user_accounts",
        sa.Column("user_id", sa.String(128), primary_key=True),
        sa.Column("display_name", sa.String(255)),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("token_version", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("oidc_invalid_before", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "system_audit_logs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("target_user_id", sa.String(128), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("outcome", sa.String(32), nullable=False),
        sa.Column("correlation_id", sa.String(64), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_system_audit_logs_created_at", "system_audit_logs", ["created_at"])
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute("""CREATE TRIGGER system_audit_logs_append_only
            BEFORE UPDATE OR DELETE OR TRUNCATE ON system_audit_logs
            FOR EACH STATEMENT EXECUTE FUNCTION reject_audit_mutation()""")
    elif dialect == "sqlite":
        for operation in ("UPDATE", "DELETE"):
            op.execute(f"""CREATE TRIGGER system_audit_logs_no_{operation.lower()}
                BEFORE {operation} ON system_audit_logs BEGIN
                SELECT RAISE(ABORT, 'system_audit_logs is append-only'); END""")
    else:
        raise RuntimeError("Unsupported audit dialect")


def downgrade():
    op.drop_table("system_audit_logs")
    op.drop_table("user_accounts")
