"""G4T-94: mọi lô hồ sơ phải thuộc một engagement đã đăng ký.

Đăng ký các cặp (client_id, engagement_id) của lô tạo sau migration 0007 nhưng chưa có trong `engagements`,
rồi thêm khóa ngoại để từ nay không tạo được lô ở engagement chưa đăng ký (không phân quyền được).
"""
import sqlalchemy as sa
from alembic import op

revision = "g4t94_batch_engagement_fk"
down_revision = "g4t65_engagement_roles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text(
        "INSERT INTO engagements (client_id, code) "
        "SELECT DISTINCT b.client_id, b.engagement_id FROM batches b "
        "WHERE NOT EXISTS (SELECT 1 FROM engagements e "
        "WHERE e.client_id = b.client_id AND e.code = b.engagement_id)"
    ))
    with op.batch_alter_table("batches") as batch:
        batch.create_foreign_key("fk_batches_engagement", "engagements",
                                 ["client_id", "engagement_id"], ["client_id", "code"])


def downgrade() -> None:
    with op.batch_alter_table("batches") as batch:
        batch.drop_constraint("fk_batches_engagement", type_="foreignkey")
