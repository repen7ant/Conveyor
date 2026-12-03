import asyncio
import tempfile
from contextlib import AsyncExitStack, suppress
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID

import anyio
import structlog
from aio_pika.abc import AbstractIncomingMessage, AbstractQueue, AbstractRobustConnection
from pydantic import ValidationError
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conveyor.core.config import Settings
from conveyor.core.formats import CONTENT_TYPES, JobType
from conveyor.core.tracing import trace_id_from
from conveyor.domain.jobs import claim_job, finish_job
from conveyor.infra.db.models import Job
from conveyor.infra.db.session import make_engine, make_sessionmaker
from conveyor.infra.queue import JobMessage, connect, declare_topology
from conveyor.infra.storage import Storage, StorageUnavailable

MAX_ATTEMPTS = 3
REQUEUE_DELAY_S = 5.0
HEARTBEAT_PATH = Path("/tmp/heartbeat")  # noqa: S108
HEARTBEAT_INTERVAL_S = 10

BAD_INPUT = "The file is damaged or its content is not supported."
INTERNAL = "Internal error while processing the file."

_TRANSIENT = (StorageUnavailable, OperationalError, InterfaceError, OSError, TimeoutError)

log = structlog.get_logger()


class BadInputError(Exception):
    pass


class ConversionTimeout(Exception):
    pass


class _ConversionFailed(Exception):
    pass


class Converter(Protocol):
    async def __call__(
        self,
        src: Path,
        src_format: str,
        dst: Path,
        dst_format: str,
        params: dict[str, Any],
        timeout_s: float,
    ) -> None: ...


class _Processor:
    def __init__(
        self,
        job_type: JobType,
        converter: Converter,
        sessionmaker: async_sessionmaker[AsyncSession],
        storage: Storage,
        workdir: Path | None,
    ) -> None:
        self._job_type = job_type
        self._converter = converter
        self._sessionmaker = sessionmaker
        self._storage = storage
        self._workdir = workdir
        self._converting = asyncio.Semaphore(1)

    async def handle(self, message: AbstractIncomingMessage) -> None:
        try:
            job_message = JobMessage.model_validate_json(message.body)
        except ValidationError:
            log.warning("message.rejected", message_id=message.message_id)
            await message.reject(requeue=False)
            return
        traceparent = message.headers.get("traceparent")
        with structlog.contextvars.bound_contextvars(
            job_id=str(job_message.job_id),
            trace_id=trace_id_from(traceparent if isinstance(traceparent, str) else None),
        ):
            try:
                await self._run(job_message.job_id)
            except _TRANSIENT as error:
                log.warning("job.requeued", error=str(error))
                await asyncio.sleep(REQUEUE_DELAY_S)
                await message.nack(requeue=True)
                return
            await message.ack()

    async def _run(self, job_id: UUID) -> None:
        async with self._converting:
            await self._process(job_id)

    async def _process(self, job_id: UUID) -> None:
        async with self._sessionmaker() as session:
            job = await claim_job(session, job_id)
        if job is None:
            log.info("job.skipped")
            return
        if job.attempts > MAX_ATTEMPTS:
            await self._fail(job_id, "internal", INTERNAL)
            return
        try:
            result_object = await self._convert(job)
        except BadInputError:
            await self._fail(job_id, "bad_input", BAD_INPUT)
        except ConversionTimeout:
            timeout = f"Processing took longer than {self._job_type.timeout_s} s."
            await self._fail(job_id, "timeout", timeout)
        except _TRANSIENT:
            raise
        except Exception:
            log.exception("job.crashed")
            await self._fail(job_id, "internal", INTERNAL)
        else:
            await self._finish(job_id, "done", result_object=result_object)
            log.info("job.done")

    async def _convert(self, job: Job) -> str:
        result_object = f"results/{job.id}.{job.target_format}"
        with tempfile.TemporaryDirectory(dir=self._workdir) as tmp:
            src, dst = Path(tmp) / "source", Path(tmp) / "result"
            await self._storage.download(job.source_object, src)
            try:
                await self._converter(
                    src,
                    job.source_format,
                    dst,
                    job.target_format,
                    job.params,
                    self._job_type.timeout_s,
                )
            except (BadInputError, ConversionTimeout):
                raise
            except Exception as error:
                raise _ConversionFailed from error
            await self._storage.upload_file(result_object, dst, CONTENT_TYPES[job.target_format])
        return result_object

    async def _fail(self, job_id: UUID, code: str, error: str) -> None:
        await self._finish(job_id, "failed", error_code=code, error=error)
        log.info("job.failed", error_code=code)

    async def _finish(self, job_id: UUID, status: Literal["done", "failed"], **values: str) -> None:
        async with self._sessionmaker() as session:
            await finish_job(session, job_id, status=status, **values)


async def _heartbeat(connection: AbstractRobustConnection) -> None:
    while True:
        if connection.connected.is_set():
            await anyio.Path(HEARTBEAT_PATH).touch()
        await asyncio.sleep(HEARTBEAT_INTERVAL_S)


async def _consume(
    queue: AbstractQueue, processor: _Processor, running: set[asyncio.Task[None]]
) -> None:
    async with queue.iterator() as messages:
        async for message in messages:
            task = asyncio.create_task(processor.handle(message))
            running.add(task)
            task.add_done_callback(running.discard)


async def run_worker(
    job_type: JobType,
    converter: Converter,
    settings: Settings,
    stop: asyncio.Event,
    workdir: Path | None = None,
) -> None:
    engine = make_engine(settings)
    async with AsyncExitStack() as stack:
        stack.push_async_callback(engine.dispose)
        storage = await stack.enter_async_context(Storage.open(settings))
        connection = await connect(settings)
        stack.push_async_callback(connection.close)
        channel = await connection.channel()
        await channel.set_qos(prefetch_count=job_type.prefetch)
        await declare_topology(channel)
        queue = await channel.get_queue(job_type.queue)
        processor = _Processor(job_type, converter, make_sessionmaker(engine), storage, workdir)
        running: set[asyncio.Task[None]] = set()
        consumer = asyncio.create_task(_consume(queue, processor, running))
        heartbeat = asyncio.create_task(_heartbeat(connection))
        try:
            log.info("worker.started", queue=job_type.queue)
            await stop.wait()
        finally:
            for task in (consumer, heartbeat):
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            await asyncio.gather(*running, return_exceptions=True)
        log.info("worker.stopped")
