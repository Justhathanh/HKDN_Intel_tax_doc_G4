"""G4T-109: restore append-only guards for audit tables."""

from alembic import op

revision = "g4t109_audit_guards"
down_revision = "merge_g4t103_107_108"
branch_labels = None
depends_on = None


def upgrade():
    dialect = op.get_bind().dialect.name

    tables = (
        "audit_logs",
        "system_audit_logs",
        "system_setting_audit_logs",
    )

    if dialect == "postgresql":
        for table in tables:
            op.execute(f"""
                DO $$
                BEGIN
                    IF to_regclass('public.{table}') IS NULL THEN
                        RAISE EXCEPTION 'Required audit table missing: {table}';
                    END IF;
                END;
                $$;
            """)

        op.execute("""
            CREATE OR REPLACE FUNCTION reject_audit_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION 'audit logs are append-only';
            END;
            $$;
        """)

        op.execute("""
            CREATE OR REPLACE FUNCTION reject_system_setting_audit_mutation()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            BEGIN
                RAISE EXCEPTION 'system_setting_audit_logs is append-only';
            END;
            $$;
        """)

        for table, trigger in (
            ("audit_logs", "audit_logs_append_only"),
            ("system_audit_logs", "system_audit_logs_append_only"),
        ):
            op.execute(f"""
                DROP TRIGGER IF EXISTS {trigger} ON {table};
            """)
            op.execute(f"""
                CREATE TRIGGER {trigger}
                BEFORE UPDATE OR DELETE OR TRUNCATE ON {table}
                FOR EACH STATEMENT
                EXECUTE FUNCTION reject_audit_mutation();
            """)

        op.execute("""
            DROP TRIGGER IF EXISTS system_setting_audit_append_only
            ON system_setting_audit_logs;
        """)
        op.execute("""
            CREATE TRIGGER system_setting_audit_append_only
            BEFORE UPDATE OR DELETE OR TRUNCATE
            ON system_setting_audit_logs
            FOR EACH STATEMENT
            EXECUTE FUNCTION reject_system_setting_audit_mutation();
        """)

    elif dialect == "sqlite":
        for table in tables:
            for operation in ("UPDATE", "DELETE"):
                trigger = f"{table}_no_{operation.lower()}"
                op.execute(f"""
                    DROP TRIGGER IF EXISTS {trigger};
                """)
                op.execute(f"""
                    CREATE TRIGGER {trigger}
                    BEFORE {operation} ON {table}
                    BEGIN
                        SELECT RAISE(ABORT, '{table} is append-only');
                    END;
                """)
    else:
        raise RuntimeError(f"Unsupported audit dialect: {dialect}")


def downgrade():
    raise RuntimeError(
        "Downgrade blocked: removing audit append-only protection "
        "is not permitted automatically."
    )
