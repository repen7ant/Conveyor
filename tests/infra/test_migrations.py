import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from conveyor.infra.db.migrate import upgrade

INSERT_JOB = text(
    "INSERT INTO jobs (id, key_id, type, source_format, target_format, status,"
    " trace_id, source_object, size_bytes)"
    " VALUES (:id, :key_id, 'image', 'jpg', 'webp', :status, :trace_id, 'sources/x', 1)"
)


async def test_tables_exist(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
        )
        tables = {row[0] for row in rows}

    assert {"api_keys", "jobs"} <= tables


async def test_upgrade_idempotent(engine: AsyncEngine) -> None:
    await upgrade(engine)


async def test_status_check(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        key_id = (
            await conn.execute(
                text(
                    "INSERT INTO api_keys (id, name, prefix, hash, webhook_secret)"
                    " VALUES (gen_random_uuid(), 'status-check', 'a1b2c3d4', 'h', 's')"
                    " RETURNING id"
                )
            )
        ).scalar_one()
        job = {"key_id": key_id, "trace_id": "1" * 32}
        await conn.execute(INSERT_JOB, {**job, "id": uuid.uuid4(), "status": "queued"})

        with pytest.raises(IntegrityError):
            await conn.execute(INSERT_JOB, {**job, "id": uuid.uuid4(), "status": "bogus"})
        await conn.rollback()
