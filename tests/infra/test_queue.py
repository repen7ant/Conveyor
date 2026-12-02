import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from aio_pika import DeliveryMode
from aio_pika.abc import AbstractChannel

from conveyor.core.config import Settings
from conveyor.infra.queue import (
    JobMessage,
    QueueUnavailable,
    connect,
    declare_topology,
    open_channel,
    publish_job,
)

TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"


@pytest.fixture
async def channel(settings: Settings) -> AsyncIterator[AbstractChannel]:
    async with await connect(settings) as connection:
        channel = await open_channel(connection)
        await declare_topology(channel)
        yield channel


def job_message(job_type: str = "image") -> JobMessage:
    return JobMessage(job_id=uuid.uuid4(), type=job_type, attempt=1, enqueued_at=datetime.now(UTC))


async def test_publish_job(channel: AbstractChannel) -> None:
    queue = await channel.get_queue("jobs.image")
    await queue.purge()
    message = job_message()

    await publish_job(channel, message, TRACEPARENT)

    incoming = await queue.get(timeout=5)
    await incoming.ack()
    assert JobMessage.model_validate_json(incoming.body) == message
    assert incoming.headers["traceparent"] == TRACEPARENT
    assert incoming.delivery_mode == DeliveryMode.PERSISTENT
    assert incoming.message_id == str(message.job_id)
    assert incoming.content_type == "application/json"


async def test_publish_unroutable(channel: AbstractChannel) -> None:
    with pytest.raises(QueueUnavailable):
        await publish_job(channel, job_message("hologram"), TRACEPARENT)


async def test_publish_closed_channel(settings: Settings) -> None:
    async with await connect(settings) as connection:
        channel = await connection.channel()
        await channel.close()

        with pytest.raises(QueueUnavailable):
            await publish_job(channel, job_message(), TRACEPARENT)
