"""娱乐对话的私有草稿、双文件交付与作品版本。"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0df6e43b177a"
down_revision = "0ce4fa28b065"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """原有项目与系列无需转换。注销标记先清理主线，兼容保留空账号的路径。"""
    op.create_table(
        "studio_chat_threads",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "owner", sa.String(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("work_id", sa.String(), unique=True),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("lifecycle", sa.String(), nullable=False),
        sa.Column("updated", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "lifecycle IN ('active','archived') AND revision >= version AND version >= 0 AND ((work_id IS NULL) = (version=0))"
        ),
    )
    op.create_index(
        "ix_studio_chat_owner", "studio_chat_threads", ["owner", "lifecycle", "updated"]
    )
    op.create_table(
        "studio_chat_deliveries",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "thread",
            sa.String(),
            sa.ForeignKey("studio_chat_threads.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("request_key", sa.String(), nullable=False),
        sa.Column("binding", sa.String(), nullable=False),
        sa.Column("base_revision", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("candidate", JSONB, nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("approval", JSONB, nullable=False),
        sa.Column("outputs", JSONB, nullable=False),
        sa.Column("version", sa.Integer()),
        sa.Column("updated", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("thread", "request_key"),
        sa.UniqueConstraint("thread", "version"),
        sa.CheckConstraint(
            "state IN ('preparing','pending','approved','cancelled','committed') AND ((state='committed')=(version IS NOT NULL))"
        ),
    )
    op.create_index(
        "uq_chat_open_delivery",
        "studio_chat_deliveries",
        ["thread"],
        unique=True,
        postgresql_where=sa.text("state IN ('preparing','pending','approved')"),
    )
    op.execute(
        "CREATE TRIGGER guard_erased_owner BEFORE INSERT OR UPDATE ON studio_chat_threads FOR EACH ROW EXECUTE FUNCTION account_check_owner_write('owner')"
    )
    op.execute("""CREATE FUNCTION erase_studio_chat_threads() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM studio_chat_threads WHERE owner=NEW.owner;
            RETURN NEW;
        END $$""")
    op.execute(
        "CREATE TRIGGER erase_chat AFTER INSERT ON account_erasure_jobs FOR EACH ROW EXECUTE FUNCTION erase_studio_chat_threads()"
    )


def downgrade() -> None:
    """未产生业务数据的部署可回退。"""
    if op.get_bind().scalar(sa.text("SELECT EXISTS(SELECT 1 FROM studio_chat_threads)")):
        raise RuntimeError("对话作品已使用，不能直接删除历史数据")
    op.execute("DROP TRIGGER erase_chat ON account_erasure_jobs")
    op.execute("DROP FUNCTION erase_studio_chat_threads()")
    op.drop_table("studio_chat_deliveries")
    op.drop_table("studio_chat_threads")
