from asyncio import timeout
from contextlib import asynccontextmanager

import aio_pika
from aiormq import AMQPException, ChannelInvalidStateError

from app.schemas.export import ExportJob

EXPORT_QUEUE = "product_exports"
BROKER_TIMEOUT = 3


class ExportPublishError(Exception):
    pass


@asynccontextmanager
async def open_export_channel(url: str):
    connection = await aio_pika.connect_robust(url, timeout=BROKER_TIMEOUT)
    async with connection:
        channel = await connection.channel(
            publisher_confirms=True, on_return_raises=True,
        )
        await channel.declare_queue(
            EXPORT_QUEUE, durable=True, timeout=BROKER_TIMEOUT,
        )
        yield channel


async def publish_export(channel, job: ExportJob) -> None:
    if channel is None:
        raise ExportPublishError("RabbitMQ is not configured")
    message = aio_pika.Message(
        body=job.model_dump_json().encode("utf-8"),
        content_type="application/json",
        delivery_mode=aio_pika.DeliveryMode.PERSISTENT,
        message_id=str(job.export_id),
    )
    try:
        async with timeout(BROKER_TIMEOUT):
            await channel.default_exchange.publish(
                message, routing_key=EXPORT_QUEUE,
                mandatory=True, timeout=BROKER_TIMEOUT,
            )
    except (AMQPException, ChannelInvalidStateError, OSError, TimeoutError) as exc:
        raise ExportPublishError from exc