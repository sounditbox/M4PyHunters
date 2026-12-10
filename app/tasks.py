import time

from celery.exceptions import Reject
from pydantic import ValidationError
from sqlalchemy import func
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select

from app.celery import DLQ, celery_app
from app.core.config import get_settings
from app.db.database import create_database_engine
from app.models import Product
from app.schemas.product_import import ImportProduct

settings = get_settings()


class TemporarySummaryError(Exception):
    pass


@celery_app.task
def process_dlq(max_messages: int = 100) -> dict:
    """Notify the developer about rejected tasks without executing them again."""
    if max_messages <= 0:
        raise ValueError("max_messages must be positive")

    processed = 0
    with celery_app.connection_for_read() as connection:
        with connection.channel() as channel:
            queue = DLQ(channel)
            queue.declare()
            for _ in range(max_messages):
                message = queue.get(no_ack=False, accept=["json"])
                if message is None:
                    break
                try:
                    headers = message.headers
                    print(
                        "[DLQ] Developer notification: "
                        f"task={headers.get('task')}, id={headers.get('id')}, "
                        f"x-death={headers.get('x-death', [])!r}, "
                        f"payload={message.payload!r}",
                        flush=True,
                    )
                except Exception:
                    message.reject(requeue=True)
                    raise
                message.ack()
                processed += 1
    return {"processed": processed}


@celery_app.task
def import_products(items: list[dict], created_by_id: int) -> dict:
    created = 0
    errors = []
    engine = create_database_engine(settings.database_url)
    try:
        with Session(engine) as db:
            for number, item in enumerate(items, start=1):
                try:
                    product = ImportProduct.model_validate(item)
                except ValidationError as exc:
                    errors.append({
                        "row": number, "reason": exc.errors()[0]["msg"],
                    })
                    continue
                db.add(Product(**product.model_dump(),
                               created_by_id=created_by_id))
                created += 1
            db.commit()
        return {"created": created, "rejected": len(errors), "errors": errors}
    finally:
        engine.dispose()


@celery_app.task(
    bind=True,
    autoretry_for=(OperationalError, TemporarySummaryError),
    max_retries=3,
    retry_backoff=2,
    retry_backoff_max=30,
    acks_late=True,
    acks_on_failure=False,
)
def build_catalog_summary(self, simulate_failures: int = 0) -> dict:
    time.sleep(3)
    if simulate_failures < 0:
        raise Reject("simulate_failures must be non-negative", requeue=False)
    if self.request.retries < simulate_failures:
        raise TemporarySummaryError("Database is temporarily unavailable")
    engine = create_database_engine(settings.database_url)
    try:
        statement = select(
            func.count(Product.id),
            func.count(Product.id).filter(Product.stock_count == 0),
        )
        with Session(engine) as db:
            total, out_of_stock = db.exec(statement).one()
        return {"total": total, "out_of_stock": out_of_stock}
    finally:
        engine.dispose()


# Accept messages published before the tasks moved to this module.
celery_app.tasks["app.celery.import_products"] = (
    celery_app.tasks[import_products.name]
)
celery_app.tasks["app.celery.build_catalog_summary"] = (
    celery_app.tasks[build_catalog_summary.name]
)
