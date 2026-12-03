from enum import StrEnum
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from conveyor.infra.db.models import Job, JobStatus


class CancelResult(StrEnum):
    CANCELLED = "cancelled"
    NOT_FOUND = "not_found"
    NOT_QUEUED = "not_queued"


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


async def get_job(session: AsyncSession, job_id: UUID, key_id: UUID) -> Job | None:
    return await session.scalar(select(Job).where(Job.id == job_id, Job.key_id == key_id))


async def cancel_job(session: AsyncSession, job_id: UUID, key_id: UUID) -> CancelResult:
    cancelled = await session.scalar(
        update(Job)
        .where(Job.id == job_id, Job.key_id == key_id, Job.status == JobStatus.QUEUED)
        .values(status=JobStatus.CANCELLED, finished_at=func.now())
        .returning(Job.id)
    )
    await session.commit()
    if cancelled is not None:
        return CancelResult.CANCELLED
    if await get_job(session, job_id, key_id) is None:
        return CancelResult.NOT_FOUND
    return CancelResult.NOT_QUEUED


async def claim_job(session: AsyncSession, job_id: UUID) -> Job | None:
    job = await session.scalar(
        update(Job)
        .where(Job.id == job_id, Job.status.in_([JobStatus.QUEUED, JobStatus.PROCESSING]))
        .values(status=JobStatus.PROCESSING, attempts=Job.attempts + 1, started_at=func.now())
        .returning(Job)
    )
    await session.commit()
    return job


async def finish_job(
    session: AsyncSession,
    job_id: UUID,
    *,
    status: Literal["done", "failed"],
    result_object: str | None = None,
    error_code: str | None = None,
    error: str | None = None,
) -> None:
    await session.execute(
        update(Job)
        .where(Job.id == job_id, Job.status == JobStatus.PROCESSING)
        .values(
            status=status,
            finished_at=func.now(),
            result_object=result_object,
            error_code=error_code,
            error=error,
        )
    )
    await session.commit()
