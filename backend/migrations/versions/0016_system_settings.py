"""G4T-108: system settings and append-only configuration audit."""

from alembic import op
import sqlalchemy as sa

revision = "g4t108_system_settings"
down_revision = "g4t55_entity_scoped_hash"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "system_settings",
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("value", sa.JSON(), nullable=False),
        sa.Column("updated_by", sa.String(128), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )

    op.create_table(
        "system_setting_audit_logs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("setting_key", sa.String(100), nullable=False),
        sa.Column("old_value", sa.JSON(), nullable=True),
        sa.Column("new_value", sa.JSON(), nullable=False),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("correlation_id", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.func.now(), nullable=False),
    )

    op.create_index(
        "ix_system_setting_audit_created",
        "system_setting_audit_logs",
        ["created_at"],
    )

    dialect = op.get_bind().dialect.name

    if dialect == "postgresql":
        op.execute("""
            CREATE FUNCTION reject_system_setting_audit_mutation()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION
                    'system_setting_audit_logs is append-only';
            END;
            $$
        """)

        op.execute("""
            CREATE TRIGGER system_setting_audit_append_only
            BEFORE UPDATE OR DELETE OR TRUNCATE
            ON system_setting_audit_logs
            FOR EACH STATEMENT
            EXECUTE FUNCTION reject_system_setting_audit_mutation()
        """)

    elif dialect == "sqlite":
        for operation in ("UPDATE", "DELETE"):
            op.execute(f"""
                CREATE TRIGGER system_setting_audit_no_{operation.lower()}
                BEFORE {operation} ON system_setting_audit_logs
                BEGIN
                    SELECT RAISE(ABORT,
                        'system_setting_audit_logs is append-only');
                END
            """)
    else:
        raise RuntimeError("Unsupported audit dialect")


def downgrade():
    dialect = op.get_bind().dialect.name

    if dialect == "postgresql":
        op.execute("""
            DROP TRIGGER system_setting_audit_append_only
            ON system_setting_audit_logs
        """)
        op.execute("""
            DROP FUNCTION reject_system_setting_audit_mutation()
        """)
    elif dialect == "sqlite":
        for operation in ("update", "delete"):
            op.execute(
                f"DROP TRIGGER system_setting_audit_no_{operation}"
            )

    op.drop_index(
        "ix_system_setting_audit_created",
        table_name="system_setting_audit_logs",
    )
    op.drop_table("system_setting_audit_logs")
    op.drop_table("system_settings")
