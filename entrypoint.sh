#!/bin/sh
# entrypoint.sh
# H2 fix: --reload removed. Production uses multiple workers via gunicorn/uvicorn.
set -e

if [ "$SERVICE_TYPE" = "app" ]; then
    echo "[entrypoint] Running database migrations..."
    alembic upgrade head
    echo "[entrypoint] Seeding admin user..."
    python -m app.scripts.seed_admin
    echo "[entrypoint] Starting FastAPI (workers=${UVICORN_WORKERS:-2})..."
    exec uvicorn app.main:app \
        --host 0.0.0.0 \
        --port 8000 \
        --workers "${UVICORN_WORKERS:-2}" \
        --log-level "${LOG_LEVEL:-info}" \
        --access-log
fi

if [ "$SERVICE_TYPE" = "worker" ]; then
    echo "[entrypoint] Starting Celery worker..."
    exec celery -A app.worker.celery_app worker \
        --loglevel="${LOG_LEVEL:-info}" \
        --concurrency="${CELERY_CONCURRENCY:-4}" \
        --queues=analysis,default
fi

echo "ERROR: SERVICE_TYPE must be 'app' or 'worker'"
exit 1
