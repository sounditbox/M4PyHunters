import csv
import json
from pathlib import Path
from uuid import uuid4

from sqlmodel import select, Session

from app.core.rabbitmq import publish_export
from app.models import Product
from app.schemas.export import ExportJob, ExportRequest


def write_json(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8") as file:
        json.dump(rows, file, ensure_ascii=False, indent=2)


def write_csv(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


FIELDS = ["id", "name", "category", "price", "stock_count"]
EXPORT_DIR = Path("exports")
WRITERS = {"json": write_json, "csv": write_csv}


async def make_export(request, data: ExportRequest) -> ExportJob:
    job = ExportJob(export_id=uuid4(), **data.model_dump())
    await publish_export(request.app.state.export_channel, job)
    return job


def load_products(engine, category: str | None) -> list[dict]:
    statement = select(Product).order_by(Product.id)
    if category is not None:
        statement = statement.where(Product.category == category)
    with Session(engine) as db:
        products = db.exec(statement).all()
        return [
            {field: getattr(product, field) for field in FIELDS}
            for product in products
        ]


def export_products(job: ExportJob, engine) -> Path:
    EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    path = EXPORT_DIR / f"{job.export_id}.{job.format}"
    if path.exists():
        return path

    rows = load_products(engine, job.category)
    temporary = path.with_name(f".{job.export_id}-{uuid4().hex}.tmp")
    try:
        WRITERS[job.format](temporary, rows)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return path
