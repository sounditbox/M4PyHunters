from celery import Celery
from kombu import Exchange, Queue

from app.core.config import get_settings

settings = get_settings()

celery_app = Celery(
    "products", broker=settings.rabbitmq_url, backend=settings.redis_url,
    include=["app.tasks"],
)

DLX = Exchange("dlx", type="direct", durable=True)
DLQ = Queue(
    "dlq",
    exchange=DLX,
    routing_key="failed",
    durable=True,
)
summary_queue = Queue(
    "catalog_summary",
    exchange=Exchange("catalog_summary", type="direct", durable=True),
    routing_key="catalog_summary",
    durable=True,
    queue_arguments={
        "x-dead-letter-exchange": "dlx",
        "x-dead-letter-routing-key": "failed",
    },
)

celery_app.conf.task_default_queue = "celery_imports"

celery_app.conf.task_queues = (Queue("celery_imports"), summary_queue)

celery_app.conf.task_routes = {
    "app.tasks.build_catalog_summary": {
        "queue": "catalog_summary",
        "declare": (summary_queue, DLQ),
    },
}
celery_app.conf.beat_schedule = {
    "catalog-summary": {
        "task": "app.tasks.build_catalog_summary",
        "schedule": 60.0,
    },
}
