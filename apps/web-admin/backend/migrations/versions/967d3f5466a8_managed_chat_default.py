"""记录后台对平台默认模型的接管，保留既有选择和修订。"""

import sqlalchemy as sa
from alembic import op

revision = "967d3f5466a8"
down_revision = "e49b3ac2158e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "model_capability_defaults",
        sa.Column("admin_managed", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    # 历史默认项没有来源记录，升级优先保留数据库的实际选择（含主动清空）。
    op.execute(
        "UPDATE model_capability_defaults SET admin_managed = true WHERE capability = 'chat'"
    )


def downgrade() -> None:
    op.drop_column("model_capability_defaults", "admin_managed")
