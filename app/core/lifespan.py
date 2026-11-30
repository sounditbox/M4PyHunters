import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from pymongo import AsyncMongoClient
from redis.asyncio import Redis
from sqlmodel import Session

from app.core.logging_conf import configure_logging
from app.core.rabbitmq import open_export_channel
from app.db.bootstrap import seed_users
from app.db.database import create_database_engine
from app.db.mongodb import ensure_product_attribute_indexes

logger = logging.getLogger("lifespan")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = app.state.settings
    configure_logging()
    logger.info("App starting up...")
    engine = create_database_engine(settings.database_url)
    mongo_client = None
    redis_client = None
    app.state.redis = None
    app.state.engine = engine
    app.state.mongo_database = None
    app.state.export_channel = None
    try:
        if settings.debug:
            with Session(engine) as db:
                seed_users(db, settings)

        if settings.mongodb_url is not None:
            mongo_client = AsyncMongoClient(
                settings.mongodb_url, tz_aware=True,
                serverSelectionTimeoutMS=3000,
            )
            await mongo_client.admin.command("ping")
            database = mongo_client[settings.mongodb_database]
            await ensure_product_attribute_indexes(database)
            app.state.mongo_database = database
        if settings.redis_url is not None:
            redis_client = Redis.from_url(
                settings.redis_url, decode_responses=True,
                socket_connect_timeout=1, socket_timeout=1,
            )
            app.state.redis = redis_client
        if settings.rabbitmq_url is None:
            yield
        else:
            async with open_export_channel(settings.rabbitmq_url) as channel:
                app.state.export_channel = channel
                yield
    finally:
        app.state.export_channel = None
        try:
            if redis_client is not None:
                await redis_client.aclose()
        finally:
            try:
                if mongo_client is not None:
                    await mongo_client.close()
            finally:
                engine.dispose()
                logger.info("App shutting down...")
