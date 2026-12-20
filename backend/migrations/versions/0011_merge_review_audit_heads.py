"""Merge the G4T-98 review workflow and G4T-37 audit protection heads.

This is a graph-only Alembic revision. The two parent migrations have already
applied their respective schema changes; this revision only joins their history.
"""

revision = "merge_review_audit_heads"
down_revision = ("g4t98_review_workflow", "g4t37_audit_append_only")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
