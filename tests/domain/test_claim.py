import asyncio
import uuid

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conveyor.domain.jobs import CancelResult, cancel_job, claim_job, finish_job
from tests.jobs import add_job, add_key, job_row

Sessions = async_sessionmaker[AsyncSession]


async def test_claim(sessionmaker: Sessions) -> None:
    key_id = await add_key(sessionmaker)
    queued = await add_job(sessionmaker, key_id)
    cancelled = await add_job(sessionmaker, key_id, status="cancelled")
    done = await add_job(sessionmaker, key_id, status="done")

    async with sessionmaker() as session:
        first = await claim_job(session, queued)
        assert first is not None
        assert (first.status, first.attempts) == ("processing", 1)
        assert first.started_at is not None
    async with sessionmaker() as session:
        second = await claim_job(session, queued)
        assert second is not None
        assert second.attempts == 2
    async with sessionmaker() as session:
        assert await claim_job(session, cancelled) is None
        assert await claim_job(session, done) is None
        assert await claim_job(session, uuid.uuid4()) is None


async def test_finish_job(sessionmaker: Sessions) -> None:
    key_id = await add_key(sessionmaker)
    processing = await add_job(sessionmaker, key_id, status="processing")
    cancelled = await add_job(sessionmaker, key_id, status="cancelled")

    async with sessionmaker() as session:
        await finish_job(session, processing, status="done", result_object="results/x.webp")
        await finish_job(session, cancelled, status="failed", error_code="internal", error="x")

    done = await job_row(sessionmaker, processing)
    assert (done.status, done.result_object) == ("done", "results/x.webp")
    assert done.finished_at is not None
    untouched = await job_row(sessionmaker, cancelled)
    assert (untouched.status, untouched.error_code) == ("cancelled", None)


async def test_cancel_vs_claim_race(sessionmaker: Sessions) -> None:
    key_id = await add_key(sessionmaker)
    outcomes = []
    for attempt in range(200):
        job_id = await add_job(sessionmaker, key_id)
        async with sessionmaker() as claimer, sessionmaker() as canceller:
            claim = claim_job(claimer, job_id)
            cancel = cancel_job(canceller, job_id, key_id)
            if attempt % 2:
                cancelled, claimed = await asyncio.gather(cancel, claim)
            else:
                claimed, cancelled = await asyncio.gather(claim, cancel)
        outcomes.append((claimed is not None, cancelled is CancelResult.CANCELLED))

    assert all(claimed != cancelled for claimed, cancelled in outcomes)
