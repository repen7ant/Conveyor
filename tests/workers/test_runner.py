import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import aio_pika
import anyio
import pytest
from aio_pika.abc import AbstractChannel
from botocore.exceptions import ClientError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from types_aiobotocore_s3 import S3Client

from conveyor.core.config import Settings
from conveyor.core.formats import TYPES
from conveyor.core.tracing import make_traceparent, new_trace_id
from conveyor.domain.jobs import CancelResult, cancel_job
from conveyor.infra.queue import JobMessage, connect, declare_topology, open_channel, publish_job
from conveyor.infra.storage import Storage, StorageUnavailable
from conveyor.workers import runner
from conveyor.workers.runner import BadInputError, ConversionTimeout, run_worker
from tests.jobs import add_job, add_key, job_row

BUCKET = "files"
QUEUE = "jobs.image"

pytestmark = pytest.mark.usefixtures("bucket")

Sessions = async_sessionmaker[AsyncSession]


class FakeConverter:
    def __init__(self, error: Exception | None = None, delay: float = 0) -> None:
        self.error = error
        self.delay = delay
        self.calls = 0
        self.active = 0
        self.most_active = 0
        self.started = asyncio.Event()

    async def __call__(
        self,
        src: Path,
        src_format: str,
        dst: Path,
        dst_format: str,
        params: dict[str, Any],
        timeout_s: float,
    ) -> None:
        self.calls += 1
        self.active += 1
        self.most_active = max(self.most_active, self.active)
        self.started.set()
        try:
            await asyncio.sleep(self.delay)
            if self.error is not None:
                raise self.error
            await anyio.Path(dst).write_bytes(b"out")
        finally:
            self.active -= 1


@pytest.fixture(autouse=True)
def heartbeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "heartbeat"
    monkeypatch.setattr(runner, "HEARTBEAT_PATH", path)
    return path


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


@pytest.fixture
async def channel(settings: Settings) -> AsyncIterator[AbstractChannel]:
    async with await connect(settings) as connection:
        channel = await open_channel(connection)
        await declare_topology(channel)
        await (await channel.declare_queue(QUEUE, durable=True)).purge()
        yield channel


@pytest.fixture
async def key_id(sessionmaker: Sessions) -> UUID:
    return await add_key(sessionmaker)


@asynccontextmanager
async def worker(
    settings: Settings, converter: FakeConverter, workdir: Path
) -> AsyncIterator[asyncio.Event]:
    stop = asyncio.Event()
    task = asyncio.create_task(
        run_worker(TYPES["image"], converter, settings, stop, workdir=workdir)
    )
    try:
        yield stop
    finally:
        stop.set()
        await asyncio.wait_for(task, 30)


async def eventually(check: Callable[[], Awaitable[bool]], seconds: float = 10) -> None:
    async with asyncio.timeout(seconds):
        while True:
            if await check():
                return
            await asyncio.sleep(0.05)


async def ready_messages(channel: AbstractChannel) -> int:
    queue = await channel.declare_queue(QUEUE, durable=True)
    assert queue.declaration_result.message_count is not None
    return queue.declaration_result.message_count


async def publish(channel: AbstractChannel, job_id: UUID) -> None:
    message = JobMessage(job_id=job_id, type="image", attempt=1, enqueued_at=datetime.now(UTC))
    await publish_job(channel, message, make_traceparent(new_trace_id()))


async def new_job(sessionmaker: Sessions, s3: S3Client, key_id: UUID, **values: Any) -> UUID:
    job_id = await add_job(sessionmaker, key_id, **values)
    await s3.put_object(Bucket=BUCKET, Key=f"sources/{job_id}", Body=b"src")
    return job_id


async def wait_status(sessionmaker: Sessions, job_id: UUID, status: str) -> None:
    async def reached() -> bool:
        return (await job_row(sessionmaker, job_id)).status == status

    await eventually(reached)


async def read_object(s3: S3Client, key: str) -> bytes:
    response = await s3.get_object(Bucket=BUCKET, Key=key)
    async with response["Body"] as body:
        return await body.read()


async def object_exists(s3: S3Client, key: str) -> bool:
    try:
        await s3.head_object(Bucket=BUCKET, Key=key)
    except ClientError:
        return False
    return True


async def test_worker_done(
    settings: Settings,
    sessionmaker: Sessions,
    s3: S3Client,
    channel: AbstractChannel,
    key_id: UUID,
    workdir: Path,
) -> None:
    job_id = await new_job(sessionmaker, s3, key_id)
    await publish(channel, job_id)

    async with worker(settings, FakeConverter(), workdir):
        await wait_status(sessionmaker, job_id, "done")

    job = await job_row(sessionmaker, job_id)
    assert job.result_object == f"results/{job_id}.webp"
    assert (job.attempts, job.error_code) == (1, None)
    assert job.finished_at is not None
    head = await s3.head_object(Bucket=BUCKET, Key=job.result_object)
    assert head["ContentType"] == "image/webp"
    assert await read_object(s3, job.result_object) == b"out"
    assert await ready_messages(channel) == 0
    assert [path async for path in anyio.Path(workdir).iterdir()] == []


@pytest.mark.parametrize(
    ("error", "code", "message"),
    [
        (BadInputError("bad"), "bad_input", "The file is damaged or its content is not supported."),
        (ConversionTimeout("slow"), "timeout", "Processing took longer than 30 s."),
        (RuntimeError("boom"), "internal", "Internal error while processing the file."),
    ],
    ids=["bad_input", "timeout", "internal"],
)
async def test_worker_failures(
    settings: Settings,
    sessionmaker: Sessions,
    s3: S3Client,
    channel: AbstractChannel,
    key_id: UUID,
    workdir: Path,
    error: Exception,
    code: str,
    message: str,
) -> None:
    job_id = await new_job(sessionmaker, s3, key_id)
    await publish(channel, job_id)

    async with worker(settings, FakeConverter(error), workdir):
        await wait_status(sessionmaker, job_id, "failed")

    job = await job_row(sessionmaker, job_id)
    assert (job.error_code, job.error, job.result_object) == (code, message, None)
    assert not await object_exists(s3, f"results/{job_id}.webp")
    assert await ready_messages(channel) == 0


async def test_worker_skips(
    settings: Settings,
    sessionmaker: Sessions,
    s3: S3Client,
    channel: AbstractChannel,
    key_id: UUID,
    workdir: Path,
) -> None:
    cancelled = await new_job(sessionmaker, s3, key_id, status="cancelled")
    done = await new_job(sessionmaker, s3, key_id, status="done")
    await s3.put_object(Bucket=BUCKET, Key=f"results/{done}.webp", Body=b"old")
    sentinel = await new_job(sessionmaker, s3, key_id)
    for job_id in (cancelled, uuid4(), done, sentinel):
        await publish(channel, job_id)
    converter = FakeConverter()

    async with worker(settings, converter, workdir):
        await wait_status(sessionmaker, sentinel, "done")

        async def drained() -> bool:
            return await ready_messages(channel) == 0

        await eventually(drained)

    assert converter.calls == 1
    assert (await job_row(sessionmaker, cancelled)).status == "cancelled"
    assert not await object_exists(s3, f"results/{cancelled}.webp")
    assert (await job_row(sessionmaker, done)).attempts == 0
    assert await read_object(s3, f"results/{done}.webp") == b"old"
    assert await ready_messages(channel) == 0


async def test_worker_attempts_cap(
    settings: Settings,
    sessionmaker: Sessions,
    s3: S3Client,
    channel: AbstractChannel,
    key_id: UUID,
    workdir: Path,
) -> None:
    job_id = await new_job(sessionmaker, s3, key_id, status="processing", attempts=3)
    await publish(channel, job_id)
    converter = FakeConverter()

    async with worker(settings, converter, workdir):
        await wait_status(sessionmaker, job_id, "failed")

    job = await job_row(sessionmaker, job_id)
    assert (job.error_code, job.attempts) == ("internal", 4)
    assert converter.calls == 0
    assert await ready_messages(channel) == 0


async def test_worker_storage_down(
    settings: Settings,
    sessionmaker: Sessions,
    s3: S3Client,
    channel: AbstractChannel,
    key_id: UUID,
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed = asyncio.Event()

    async def broken_download(self: Storage, key: str, path: Path) -> None:
        failed.set()
        raise StorageUnavailable("storage is down")

    monkeypatch.setattr(Storage, "download", broken_download)
    monkeypatch.setattr(runner, "REQUEUE_DELAY_S", 0.5)
    job_id = await new_job(sessionmaker, s3, key_id)
    await publish(channel, job_id)

    async with worker(settings, FakeConverter(), workdir):
        await asyncio.wait_for(failed.wait(), 10)

    job = await job_row(sessionmaker, job_id)
    assert (job.status, job.attempts) == ("processing", 1)
    assert await ready_messages(channel) == 1


async def test_worker_rejects_garbage(
    settings: Settings, channel: AbstractChannel, workdir: Path
) -> None:
    await channel.default_exchange.publish(aio_pika.Message(b"garbage"), routing_key=QUEUE)

    async with worker(settings, FakeConverter(), workdir):

        async def drained() -> bool:
            return await ready_messages(channel) == 0

        await eventually(drained)

    assert await ready_messages(channel) == 0


async def test_graceful_stop(
    settings: Settings,
    sessionmaker: Sessions,
    s3: S3Client,
    channel: AbstractChannel,
    key_id: UUID,
    workdir: Path,
) -> None:
    job_id = await new_job(sessionmaker, s3, key_id)
    await publish(channel, job_id)
    converter = FakeConverter(delay=1)

    async with worker(settings, converter, workdir) as stop:
        await asyncio.wait_for(converter.started.wait(), 10)
        stop.set()

    assert (await job_row(sessionmaker, job_id)).status == "done"
    assert await ready_messages(channel) == 0


async def test_heartbeat(
    settings: Settings, channel: AbstractChannel, workdir: Path, heartbeat: Path
) -> None:
    async with worker(settings, FakeConverter(), workdir):

        async def beating() -> bool:
            return await anyio.Path(heartbeat).exists()

        await eventually(beating)


async def test_one_conversion_at_a_time(
    settings: Settings,
    sessionmaker: Sessions,
    s3: S3Client,
    channel: AbstractChannel,
    key_id: UUID,
    workdir: Path,
) -> None:
    jobs = [await new_job(sessionmaker, s3, key_id) for _ in range(4)]
    for job_id in jobs:
        await publish(channel, job_id)
    converter = FakeConverter(delay=0.2)

    async with worker(settings, converter, workdir):
        for job_id in jobs:
            await wait_status(sessionmaker, job_id, "done")

    assert (converter.calls, converter.most_active) == (4, 1)


async def test_waiting_job_cancellable(
    settings: Settings,
    sessionmaker: Sessions,
    s3: S3Client,
    channel: AbstractChannel,
    key_id: UUID,
    workdir: Path,
) -> None:
    first = await new_job(sessionmaker, s3, key_id)
    waiting = await new_job(sessionmaker, s3, key_id)
    for job_id in (first, waiting):
        await publish(channel, job_id)
    converter = FakeConverter(delay=1)

    async with worker(settings, converter, workdir):
        await asyncio.wait_for(converter.started.wait(), 10)

        async def delivered() -> bool:
            return await ready_messages(channel) == 0

        await eventually(delivered)
        await asyncio.sleep(0.2)
        async with sessionmaker() as session:
            assert await cancel_job(session, waiting, key_id) is CancelResult.CANCELLED
        await wait_status(sessionmaker, first, "done")

    assert (await job_row(sessionmaker, waiting)).status == "cancelled"
    assert converter.calls == 1
