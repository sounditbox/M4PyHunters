import csv
import json
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from sqlmodel import Session
from starlette.testclient import TestClient

from app.core.config import Settings
from app.core.rabbitmq import ExportPublishError
from app.main import create_app
from app.models import Product
from app.schemas.export import ExportJob
from app.services.export import export_products


@pytest.fixture
def export_client(database_url, migrate_database):
    migrate_database(database_url)
    settings = Settings(
        _env_file=None, debug=True, database_url=database_url,
        secret_key="x" * 64, admin_password="admin-pass", user_password="user-pass",
        mongodb_url=None, redis_url=None, rabbitmq_url=None,
    )
    with TestClient(create_app(settings)) as client:
        yield client


def auth_headers(client, username):
    response = client.post(
        "/auth/obtain_token",
        data={"username": username, "password": f"{username}-pass"},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_export_requires_admin(export_client):
    channel = MagicMock()
    channel.default_exchange.publish = AsyncMock()
    export_client.app.state.export_channel = channel

    assert export_client.post("/products/exports", json={"format": "json"}).status_code == 401
    response = export_client.post(
        "/products/exports", json={"format": "csv"},
        headers=auth_headers(export_client, "user"),
    )
    assert response.status_code == 403
    channel.default_exchange.publish.assert_not_awaited()

    response = export_client.post(
        "/products/exports", json={"format": "csv", "category": "electronics"},
        headers=auth_headers(export_client, "admin"),
    )
    assert response.status_code == 202
    accepted = response.json()
    UUID(accepted["export_id"])
    assert accepted["status"] == "queued"
    assert accepted["filename"] == f"{accepted['export_id']}.csv"
    channel.default_exchange.publish.assert_awaited_once()
    message = channel.default_exchange.publish.call_args.args[0]
    assert json.loads(message.body) == {
        "export_id": accepted["export_id"], "format": "csv", "category": "electronics",
    }


def test_export_without_rabbitmq_returns_503(export_client):
    assert export_client.app.state.export_channel is None
    response = export_client.post(
        "/products/exports", json={"format": "json"},
        headers=auth_headers(export_client, "admin"),
    )
    assert response.status_code == 503


def test_export_publish_failure_returns_503(export_client, monkeypatch):
    publish = AsyncMock(side_effect=ExportPublishError("unavailable"))
    monkeypatch.setattr("app.services.export.publish_export", publish)
    response = export_client.post(
        "/products/exports", json={"format": "json"},
        headers=auth_headers(export_client, "admin"),
    )
    assert response.status_code == 503
    publish.assert_awaited_once()


@pytest.mark.parametrize("format", ["json", "csv"])
def test_export_file_contents_and_repeated_job(export_client, tmp_path, monkeypatch, format):
    monkeypatch.setattr("app.services.export.EXPORT_DIR", tmp_path / "exports")
    engine = export_client.app.state.engine
    name = 'Клавиатура, "Тихая"'
    with Session(engine) as db:
        db.add_all([
            Product(name=name, category="electronics", price=49.9, stock_count=3),
            Product(name="Desk Lamp", category="home", price=12, stock_count=1),
        ])
        db.commit()
    job = ExportJob(export_id=uuid4(), format=format, category="electronics")
    path = export_products(job, engine)
    if format == "json":
        rows = json.loads(path.read_text(encoding="utf-8"))
    else:
        with path.open(encoding="utf-8", newline="") as file:
            rows = list(csv.DictReader(file))
    assert len(rows) == 1
    assert rows[0]["name"] == name
    assert rows[0]["category"] == "electronics"
    assert float(rows[0]["price"]) == 49.9
    assert int(rows[0]["stock_count"]) == 3

    original = path.read_bytes()
    with Session(engine) as db:
        db.add(Product(name="New Mouse", category="electronics", price=10))
        db.commit()
    assert export_products(job, engine) == path
    assert path.read_bytes() == original
