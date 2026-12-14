"""将私有对话工程纳入制作任务，由账号和主线联合限定归属。"""

import sqlalchemy as sa
from alembic import op

revision = "e49b3ac2158e"
down_revision = "0df6e43b177a"
branch_labels = None
depends_on = None

JOBS = "studio_media_jobs"
THREADS = "studio_chat_threads"
OLD = "project IS NOT NULL OR (owner IS NOT NULL AND library_entity IS NOT NULL)"


def _personal(predicate: str) -> None:
    op.drop_index("uq_studio_personal_request", table_name=JOBS)
    op.create_index(
        "uq_studio_personal_request",
        JOBS,
        ["owner", "request_key", "subject"],
        unique=True,
        postgresql_where=sa.text(predicate),
    )


def upgrade() -> None:
    """已有两类任务保留原约束，第三类禁止携带供应商及个人库身份。"""
    op.add_column(JOBS, sa.Column("chat_thread_id", sa.String(), nullable=True))
    op.create_unique_constraint("uq_chat_thread_owner", THREADS, ["id", "owner"])
    op.create_foreign_key(
        "fk_media_chat_owner",
        JOBS,
        THREADS,
        ["chat_thread_id", "owner"],
        ["id", "owner"],
        ondelete="CASCADE",
    )
    _personal("project IS NULL AND chat_thread_id IS NULL")
    op.create_index(
        "uq_studio_chat_request",
        JOBS,
        ["owner", "chat_thread_id", "request_key", "subject"],
        unique=True,
        postgresql_where=sa.text("chat_thread_id IS NOT NULL"),
    )
    op.drop_constraint("ck_studio_job_scope", JOBS, type_="check")
    op.create_check_constraint(
        "ck_studio_job_scope",
        JOBS,
        f"(chat_thread_id IS NULL AND kind <> 'chat_render' AND ({OLD})) OR "
        "(chat_thread_id IS NOT NULL AND owner IS NOT NULL AND kind = 'chat_render' "
        "AND project IS NULL AND library_entity IS NULL AND provider_id IS NULL)",
    )


def downgrade() -> None:
    """拒绝在仍有对话任务时丢失归属。"""
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM studio_media_jobs WHERE chat_thread_id IS NOT NULL)")
    ):
        raise RuntimeError("仍有对话制作任务，无法回退归属约束")
    op.drop_constraint("ck_studio_job_scope", JOBS, type_="check")
    op.create_check_constraint("ck_studio_job_scope", JOBS, OLD)
    op.drop_index("uq_studio_chat_request", table_name=JOBS)
    _personal("project IS NULL")
    op.drop_constraint("fk_media_chat_owner", JOBS, type_="foreignkey")
    op.drop_constraint("uq_chat_thread_owner", THREADS, type_="unique")
    op.drop_column(JOBS, "chat_thread_id")
