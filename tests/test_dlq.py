from uuid import uuid4
from unittest.mock import MagicMock

import pytest
from billiard.einfo import ExceptionInfo
from celery.exceptions import Reject
from celery.worker.request import Request
from kombu import Connection, Exchange, Producer, Queue
from kombu.message import Message

from app.celery import celery_app
from app.tasks import TemporarySummaryError, build_catalog_summary, process_dlq


@pytest.fixture
def dlq(monkeypatch):
    name = f"test-dlq-{uuid4().hex}"
    queue = Queue(name, exchange=Exchange(name), routing_key="failed")
    monkeypatch.setattr("app.tasks.DLQ", queue)
    monkeypatch.setattr(
        celery_app, "connection_for_read", lambda: Connection("memory://"),
    )
    with Connection("memory://") as connection:
        with connection.channel() as channel:
            bound_queue = queue(channel)
            bound_queue.declare()
            producer = Producer(channel, exchange=queue.exchange, routing_key="failed")
            try:
                yield producer, bound_queue
            finally:
                bound_queue.delete()


def publish_rejected_task(producer, task_id):
    producer.publish(
        [[], {"simulate_failures": -1}, {}],
        serializer="json",
        headers={
            "task": "app.tasks.build_catalog_summary",
            "id": task_id,
            "x-death": [{"queue": "catalog_summary", "reason": "rejected", "count": 1}],
        },
    )


def test_empty_dlq_returns_without_notification(dlq, capsys):
    assert process_dlq.run() == {"processed": 0}
    assert capsys.readouterr().out == ""


def test_dlq_notifies_once_per_message_and_limits_batch(dlq, capsys):
    producer, queue = dlq
    publish_rejected_task(producer, "failed-task-1")
    publish_rejected_task(producer, "failed-task-2")

    assert process_dlq.run(max_messages=1) == {"processed": 1}
    notification = capsys.readouterr().out
    for expected in (
        "Developer notification", "app.tasks.build_catalog_summary",
        "failed-task-1", "catalog_summary", "rejected", "simulate_failures",
    ):
        assert expected in notification
    assert "failed-task-2" not in notification
    assert queue.queue_declare(passive=True).message_count == 1

    assert process_dlq.run() == {"processed": 1}
    assert "failed-task-2" in capsys.readouterr().out
    assert process_dlq.run() == {"processed": 0}
    assert capsys.readouterr().out == ""


def test_notification_failure_returns_message_to_dlq(dlq, monkeypatch, capsys):
    producer, queue = dlq
    publish_rejected_task(producer, "failed-task")

    def fail_notification(*args, **kwargs):
        raise OSError("console unavailable")

    with monkeypatch.context() as patch:
        patch.setattr("builtins.print", fail_notification)
        with pytest.raises(OSError, match="console unavailable"):
            process_dlq.run()

    assert queue.queue_declare(passive=True).message_count == 1
    assert process_dlq.run() == {"processed": 1}
    assert "failed-task" in capsys.readouterr().out


@pytest.mark.parametrize("max_messages", [0, -1])
def test_dlq_rejects_invalid_batch_size(max_messages):
    with pytest.raises(ValueError, match="max_messages must be positive"):
        process_dlq.run(max_messages=max_messages)


@pytest.mark.parametrize("error", [
    TemporarySummaryError("Retries exhausted"),
    Reject("Invalid argument", requeue=False),
])
def test_worker_rejects_final_summary_failure_without_requeue(monkeypatch, error):
    backend = MagicMock()
    monkeypatch.setattr(build_catalog_summary, "_backend", backend)
    acknowledge = MagicMock()
    reject = MagicMock()
    message = Message(
        body=([], {}, {}),
        headers={"id": str(uuid4()), "task": build_catalog_summary.name, "retries": 3},
    )
    request = Request(
        message, app=celery_app, decoded=True,
        on_ack=acknowledge, on_reject=reject,
    )
    try:
        raise error
    except Exception:
        request.on_failure(ExceptionInfo(), send_failed_event=False)

    acknowledge.assert_not_called()
    reject.assert_called_once()
    assert reject.call_args.args[-1] is False
    backend.mark_as_failure.assert_called_once()


@pytest.mark.parametrize("name", [
    "app.celery.import_products", "app.celery.build_catalog_summary",
])
def test_worker_accepts_task_names_from_before_module_move(name):
    message = Message(body=([], {}, {}), headers={"id": str(uuid4()), "task": name})
    request = Request(message, app=celery_app, decoded=True)
    assert request.task.name == name.replace("app.celery.", "app.tasks.")
