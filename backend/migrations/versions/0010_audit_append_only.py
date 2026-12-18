"""G4T-37: append-only guard for audit records, including direct SQL."""
from alembic import op

revision = "g4t37_audit_append_only"
down_revision = "g4t95_user_credentials"
branch_labels = None
depends_on = None


def upgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("""CREATE FUNCTION reject_audit_mutation() RETURNS trigger
        LANGUAGE plpgsql AS $$ BEGIN
            RAISE EXCEPTION 'audit_logs is append-only';
        END; $$""")
        op.execute("""CREATE TRIGGER audit_logs_append_only
        BEFORE UPDATE OR DELETE OR TRUNCATE ON audit_logs
        FOR EACH STATEMENT EXECUTE FUNCTION reject_audit_mutation()""")
    elif op.get_bind().dialect.name == "sqlite":
        for operation in ("UPDATE", "DELETE"):
            op.execute(f"""CREATE TRIGGER audit_logs_no_{operation.lower()}
            BEFORE {operation} ON audit_logs BEGIN
            SELECT RAISE(ABORT, 'audit_logs is append-only'); END""")
    else:
        raise RuntimeError("Unsupported audit dialect")


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER audit_logs_append_only ON audit_logs")
        op.execute("DROP FUNCTION reject_audit_mutation()")
    elif op.get_bind().dialect.name == "sqlite":
        for operation in ("update", "delete"):
            op.execute(f"DROP TRIGGER audit_logs_no_{operation}")
