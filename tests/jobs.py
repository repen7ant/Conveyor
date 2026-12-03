import uuid
from typing import Any

from cryptography.fernet import Fernet
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conveyor.core.tracing import new_trace_id
from conveyor.domain.jobs import create_job
from conveyor.domain.keys import find_active_key, issue_key
from conveyor.infra.db.models import Job

Sessions = async_sessionmaker[AsyncSession]


async def add_key(sessionmaker: Sessions) -> uuid.UUID:
    async with sessionmaker() as session:
        issued = await issue_key(session, Fernet(Fernet.generate_key()), f"jobs-{uuid.uuid4().hex}")
        key = await find_active_key(session, issued.key)
    assert key is not None
    return key.id


async def add_job(sessionmaker: Sessions, key_id: uuid.UUID, **values: Any) -> uuid.UUID:
    job_id = uuid.uuid4()
    async with sessionmaker() as session:
        await create_job(
            session,
            job_id=job_id,
            key_id=key_id,
            type="image",
            source_format="jpg",
            target_format="webp",
            params={},
            trace_id=new_trace_id(),
            source_object=f"sources/{job_id}",
            size_bytes=3,
        )
        if values:
            await session.execute(update(Job).where(Job.id == job_id).values(**values))
            await session.commit()
    return job_id


async def job_row(sessionmaker: Sessions, job_id: uuid.UUID) -> Job:
    async with sessionmaker() as session:
        job = await session.get(Job, job_id)
    assert job is not None
    return job
