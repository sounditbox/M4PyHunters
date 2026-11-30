import asyncio

from aio_pika import IncomingMessage
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.rabbitmq import EXPORT_QUEUE, open_export_channel
from app.db.database import create_database_engine
from app.schemas.export import ExportJob
from app.services.export import export_products


async def process_export(message: IncomingMessage, engine) -> None:
    try:
        job = ExportJob.model_validate_json(message.body)
    except ValidationError:
        print("Некорректная заявка:", message.message_id, flush=True)
        await message.reject(requeue=False)
        return

    async with message.process(requeue=True):
        path = await asyncio.to_thread(export_products, job, engine)
        print("Готова выгрузка:", path.resolve(), flush=True)


async def main() -> None:
    settings = get_settings()
    if settings.rabbitmq_url is None:
        raise SystemExit("Set RABBITMQ_URL before starting the export worker")
    engine = create_database_engine(settings.database_url)
    try:
        async with open_export_channel(settings.rabbitmq_url) as channel:
            await channel.set_qos(prefetch_count=1)
            queue = await channel.get_queue(EXPORT_QUEUE)
            print("Ожидаю заявки:", EXPORT_QUEUE, flush=True)
            async with queue.iterator() as messages:
                async for message in messages:
                    await process_export(message, engine)
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
