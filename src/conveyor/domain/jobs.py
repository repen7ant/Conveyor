from typing import Any
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from conveyor.infra.db.models import Job


async def create_job(
    session: AsyncSession,
    *,
    job_id: UUID,
    key_id: UUID,
    type: str,
    source_format: str,
    target_format: str,
    params: dict[str, Any],
    trace_id: str,
    source_object: str,
    size_bytes: int,
) -> Job:
    job = Job(
        id=job_id,
        key_id=key_id,
        type=type,
        source_format=source_format,
        target_format=target_format,
        params=params,
        trace_id=trace_id,
        source_object=source_object,
        size_bytes=size_bytes,
    )
    session.add(job)
    await session.commit()
    return job


async def delete_job(session: AsyncSession, job_id: UUID) -> None:
    await session.execute(delete(Job).where(Job.id == job_id))
    await session.commit()
