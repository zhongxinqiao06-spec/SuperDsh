"""真实升级检查。旧的项目、个人素材请求可与新对话共享操作号，跨账号引用受数据库拒绝。"""

import pytest
from conftest import upgrade_database
from sqlalchemy import insert, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine

from app.infrastructure.configuration import Settings
from app.modules.identity.entity.do.models import UserRow
from app.modules.studio.entity.do.asset_do import EntityVersion, StudioEntity
from app.modules.studio.entity.do.models import StudioProject


@pytest.mark.parametrize("platform_configuration", ["0df6e43b177a"], indirect=True)
async def test_chat_render_upgrade(platform_configuration: Settings) -> None:
    engine = create_async_engine(platform_configuration.database_url)
    try:
        async with engine.begin() as conn:
            for name in ("owner", "other"):
                await conn.execute(
                    insert(UserRow).values(
                        id=name, username=name, password_hash="synthetic", roles=["admin"]
                    )
                )
            await conn.execute(
                insert(StudioProject).values(id="p", owner="owner", title="旧工程", revision=1)
            )
            await conn.execute(
                insert(StudioEntity).values(
                    id="e", owner_id="owner", kind="prop", name="个人道具", current_version_id="v"
                )
            )
            await conn.execute(
                insert(EntityVersion).values(id="v", entity_id="e", version_no=1, name="道具")
            )
            await conn.execute(
                text(
                    "INSERT INTO studio_chat_threads(id,owner,title,revision,version,lifecycle,updated) VALUES ('s','owner','对话',0,0,'active',now())"
                )
            )
            await conn.execute(
                text("""INSERT INTO studio_media_jobs(id,project,owner,library_entity,request_key,subject,kind,revision,state,payload)
              VALUES ('a','p','owner',NULL,'key','render','video',1,'ready','{}'),
              ('b',NULL,'owner','e','key','render','image',1,'ready','{}')""")
            )
        await upgrade_database(platform_configuration.database_url)
        async with engine.begin() as conn:
            assert (
                await conn.execute(
                    text("SELECT id,state,chat_thread_id FROM studio_media_jobs ORDER BY id")
                )
            ).all() == [("a", "ready", None), ("b", "ready", None)]
            query = text("""INSERT INTO studio_media_jobs(id,project,owner,chat_thread_id,request_key,subject,kind,revision,state,payload)
                VALUES (:id,:project,:owner,'s',:key,'render',:kind,1,'queued','{}')""")
            valid = {
                "id": "new",
                "project": None,
                "owner": "owner",
                "kind": "chat_render",
                "key": "key",
            }
            await conn.execute(query, valid)
            for invalid in (
                {"key": "key"},
                {"project": "p"},
                {"owner": "other"},
                {"kind": "video"},
            ):
                with pytest.raises(IntegrityError):
                    async with conn.begin_nested():
                        await conn.execute(query, {**valid, "id": "bad", "key": "other", **invalid})
    finally:
        await engine.dispose()
