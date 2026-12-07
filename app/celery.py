from celery import Celery
from pydantic import ValidationError
from sqlalchemy import func
from sqlmodel import Session, select

from app.core.config import get_settings
from app.db.database import create_database_engine
from app.models import Product
from app.schemas.product_import import ImportProduct

settings = get_settings()
celery_app = Celery(
    "products", broker=settings.rabbitmq_url, backend=settings.redis_url,
)
celery_app.conf.task_default_queue = "celery_imports"
celery_app.conf.beat_schedule = {
    "catalog-summary": {
        "task": "app.celery.build_catalog_summary",
        "schedule": 60.0,
    },
}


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
                db.add(Product(**product.model_dump(), created_by_id=created_by_id))
                created += 1
            db.commit()
        return {"created": created, "rejected": len(errors), "errors": errors}
    finally:
        engine.dispose()


@celery_app.task
def build_catalog_summary() -> dict:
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
