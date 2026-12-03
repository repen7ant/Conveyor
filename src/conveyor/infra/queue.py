from datetime import datetime
from uuid import UUID

import aio_pika
from aio_pika.abc import AbstractChannel, AbstractRobustConnection
from aio_pika.exceptions import AMQPError, ChannelInvalidStateError
from pydantic import BaseModel

from conveyor.core.config import Settings
from conveyor.core.formats import TYPES

PUBLISH_TIMEOUT_S = 5


class JobMessage(BaseModel):
    job_id: UUID
    type: str
    attempt: int
    enqueued_at: datetime


class QueueUnavailable(Exception):
    pass


async def connect(settings: Settings) -> AbstractRobustConnection:
    return await aio_pika.connect_robust(
        host=settings.rabbitmq_host,
        port=settings.rabbitmq_port,
        login=settings.rabbitmq_default_user,
        password=settings.rabbitmq_default_pass.get_secret_value(),
    )


async def open_channel(connection: AbstractRobustConnection) -> AbstractChannel:
    return await connection.channel(publisher_confirms=True, on_return_raises=True)


async def declare_topology(channel: AbstractChannel) -> None:
    for job_type in TYPES.values():
        await channel.declare_queue(job_type.queue, durable=True)


async def publish_job(channel: AbstractChannel, message: JobMessage, traceparent: str) -> None:
    amqp_message = aio_pika.Message(
        body=message.model_dump_json().encode(),
        content_type="application/json",
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        message_id=str(message.job_id),
        headers={"traceparent": traceparent},
    )
    try:
        await channel.default_exchange.publish(
            amqp_message,
            routing_key=f"jobs.{message.type}",
            mandatory=True,
            timeout=PUBLISH_TIMEOUT_S,
        )
    except (AMQPError, ChannelInvalidStateError, ConnectionError, TimeoutError) as error:
        raise QueueUnavailable(str(error)) from error
