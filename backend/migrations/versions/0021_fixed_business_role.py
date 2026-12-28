"""G4T-110 compatibility revision.

Business roles are scoped to UserEngagementRole, never to UserAccount.
This revision is intentionally a no-op. Databases that ran an earlier draft
of this revision are cleaned up by 0022_remove_global_business_role.
"""
from alembic import op
import sqlalchemy as sa

revision = "g4t110_fixed_business_role"
down_revision = "g4t109_audit_guards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
