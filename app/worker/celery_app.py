"""
app/worker/celery_app.py
─────────────────────────
Celery instance configured with Redis broker.

CELERY_TASK_ALWAYS_EAGER=true (set in docker-compose app service) makes
all tasks execute synchronously inline — used during pytest so tests never
depend on a worker process or queue.
"""
import os
from celery import Celery
from app.config import settings

celery_app = Celery(
    "neuraldock",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.worker.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_routes={
        "app.worker.tasks.analyse_document": {"queue": "analysis"},
    },
    task_annotations={
        "app.worker.tasks.analyse_document": {
            "rate_limit": "10/m",
        }
    },
)

# When CELERY_TASK_ALWAYS_EAGER=true, tasks run synchronously inline.
# This is set on the app container so pytest never waits for the worker.
if os.environ.get("CELERY_TASK_ALWAYS_EAGER", "").lower() in ("true", "1", "yes"):
    celery_app.conf.update(
        task_always_eager=True,
        task_eager_propagates=True,  # propagate exceptions so test failures are visible
    )
