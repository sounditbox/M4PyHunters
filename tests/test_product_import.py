from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select
from starlette.testclient import TestClient

from app.celery import import_products
from app.core.config import Settings
from app.main import create_app
from app.models import Product, User


@pytest.fixture
def import_client(database_url, migrate_database, monkeypatch):
    migrate_database(database_url)
    settings = Settings(
        _env_file=None, debug=True, database_url=database_url,
        secret_key="x" * 64, admin_password="admin-pass", user_password="user-pass",
        mongodb_url=None, redis_url=None, rabbitmq_url=None,
    )
    monkeypatch.setattr("app.celery.settings", settings)
    with TestClient(create_app(settings)) as client:
        yield client


@pytest.fixture
def import_admin_id(import_client):
    with Session(import_client.app.state.engine) as db:
        return db.exec(select(User).where(User.username == "admin")).one().id


def auth_headers(client, username="admin"):
    response = client.post(
        "/auth/obtain_token",
        data={"username": username, "password": f"{username}-pass"},
    )
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_import_requires_admin_and_publishes_author(import_client, import_admin_id, monkeypatch):
    task_id = str(uuid4())
    publish = MagicMock(return_value=SimpleNamespace(id=task_id))
    monkeypatch.setattr(import_products, "delay", publish)
    items = [{"name": "Import Keyboard", "category": "electronics", "price": 49.9}]
    assert import_client.post("/products/imports", json={"items": items}).status_code == 401
    response = import_client.post(
        "/products/imports", json={"items": items},
        headers=auth_headers(import_client, "user"),
    )
    assert response.status_code == 403
    publish.assert_not_called()
    response = import_client.post(
        "/products/imports", json={"items": items}, headers=auth_headers(import_client),
    )
    assert response.status_code == 202
    assert response.json() == {"task_id": task_id}
    publish.assert_called_once_with(items, import_admin_id)


def test_invalid_import_envelope_is_not_published(import_client, monkeypatch):
    publish = MagicMock()
    monkeypatch.setattr(import_products, "delay", publish)
    headers = auth_headers(import_client)
    row = {"name": "Import Keyboard", "category": "electronics", "price": 49.9}
    for body in ({}, {"items": []}, {"items": [row] * 101}, {"items": ["not an object"]}):
        assert import_client.post("/products/imports", json=body, headers=headers).status_code == 422
    publish.assert_not_called()


def test_import_saves_valid_rows_and_reports_rejected_row(import_client, import_admin_id):
    result = import_products.run([
        {"name": '  Клавиатура,   "Тихая"  ', "category": "ELECTRONICS", "price": 49.9,
         "stock_count": 3, "specs": {"weight_grams": 20}},
        {"name": "Broken Mouse", "category": "electronics", "price": -10},
        {"name": "Desk Lamp", "category": "home", "price": 25},
    ], import_admin_id)
    assert result == {
        "created": 2, "rejected": 1,
        "errors": [{"row": 2, "reason": "Input should be greater than 0"}],
    }
    with Session(import_client.app.state.engine) as db:
        products = db.exec(select(Product).order_by(Product.id)).all()
        assert [p.name for p in products] == ['Клавиатура, "Тихая"', "Desk Lamp"]
        assert all(p.created_by_id == import_admin_id for p in products)
        assert products[0].category == "electronics"
        assert products[0].stock_count == 3
        assert products[0].specs["weight_grams"] == 20


def test_import_rejects_invalid_and_server_managed_fields(import_client, import_admin_id):
    row = {"name": "Import Keyboard", "category": "electronics", "price": 49.9}
    items = [
        {**row, "name": "test"},
        {**row, "sale_price": 49.9},
        {**row, "id": 123},
        {**row, "created_by_id": 999},
        {**row, "specs": {"weight_grams": -1}},
    ]
    result = import_products.run(items, import_admin_id)
    assert result["created"] == 0 and result["rejected"] == len(items)
    assert [error["row"] for error in result["errors"]] == list(range(1, len(items) + 1))
    assert all(error["reason"] for error in result["errors"])
    with Session(import_client.app.state.engine) as db:
        assert db.exec(select(Product)).all() == []


def test_import_rolls_back_on_sql_failure_and_disposes_engine(
    import_client, import_admin_id, monkeypatch,
):
    engine = import_client.app.state.engine
    monkeypatch.setattr("app.celery.create_database_engine", lambda _: engine)
    dispose = MagicMock(wraps=engine.dispose)
    monkeypatch.setattr(engine, "dispose", dispose)

    def fail_commit(connection):
        raise SQLAlchemyError("commit failed")

    event.listen(engine, "commit", fail_commit)
    try:
        with pytest.raises(SQLAlchemyError, match="commit failed"):
            import_products.run([
                {"name": "Keyboard", "category": "electronics", "price": 49.9},
                {"name": "Desk Lamp", "category": "home", "price": 25},
            ], import_admin_id)
    finally:
        event.remove(engine, "commit", fail_commit)
    dispose.assert_called_once()
    with Session(engine) as db:
        assert db.exec(select(Product)).all() == []
