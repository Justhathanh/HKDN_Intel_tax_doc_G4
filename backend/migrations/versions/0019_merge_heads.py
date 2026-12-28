"""Merge admin, engagement and system settings migration heads."""

revision = "merge_g4t103_107_108"

down_revision = (
    "g4t103_field_correction_trace",
    "g4t107_admin_accounts",
    "g4t108_system_settings",
)

branch_labels = None
depends_on = None


def upgrade():
    pass


def downgrade():
    pass
