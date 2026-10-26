#!/usr/bin/env bash
# Print `export TEST_*=...` lines for integration tests, built from .env and the loopback ports
# published by docker-compose.test.yml. Usage: eval "$(scripts/test_env.sh)"
set -euo pipefail
cd "$(dirname "$0")/.."
set -a; . ./.env; set +a
db="${POSTGRES_DB}"
cat <<OUT
export TEST_DATABASE_URL='postgresql+asyncpg://control_plane:${CONTROL_PLANE_DB_PASSWORD}@127.0.0.1:5432/${db}'
export TEST_MIGRATIONS_DATABASE_URL='postgresql+asyncpg://cb_migrator:${MIGRATOR_DB_PASSWORD}@127.0.0.1:5432/${db}'
export TEST_SUPERUSER_DATABASE_URL='postgresql+asyncpg://${POSTGRES_USER}:${POSTGRES_PASSWORD}@127.0.0.1:5432/${db}'
export TEST_BRAIN_DATABASE_URL='postgresql+asyncpg://brain_worker:${BRAIN_WORKER_DB_PASSWORD}@127.0.0.1:5432/${db}'
export TEST_BRAIN_SEARCH_DATABASE_URL='postgresql+asyncpg://brain_search:${BRAIN_SEARCH_DB_PASSWORD}@127.0.0.1:5432/${db}'
export TEST_AGENT_DATABASE_URL='postgresql+asyncpg://agent_service:${AGENT_DB_PASSWORD}@127.0.0.1:5432/${db}'
export TEST_OBS_DATABASE_URL='postgresql+asyncpg://obs_reader:${OBS_READER_DB_PASSWORD}@127.0.0.1:5432/litellm'
export TEST_BRAIN_API_TOKEN='${BRAIN_API_TOKEN}'
export TEST_EVENT_RECEIVER_DATABASE_URL='postgresql+asyncpg://event_receiver:${EVENT_RECEIVER_DB_PASSWORD}@127.0.0.1:5432/${db}'
export TEST_RABBITMQ_URL='amqp://${RABBITMQ_USER}:${RABBITMQ_PASSWORD}@127.0.0.1:55672/'
export TEST_MINIO_ENDPOINT='127.0.0.1:59000'
export TEST_MINIO_ACCESS_KEY='${MINIO_ROOT_USER}'
export TEST_MINIO_SECRET_KEY='${MINIO_ROOT_PASSWORD}'
export TEST_MINIO_BUCKET='${MINIO_BUCKET}'
OUT
