"""Merge the manager-approval and review/audit migration heads.

This is a graph-only Alembic merge revision. The two parent migrations
create their own schema changes; this revision intentionally performs no
additional DDL.
"""
revision = "merge_approval_audit_heads"
down_revision = ("merge_review_audit_heads", "g4t33_batch_approvals")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
