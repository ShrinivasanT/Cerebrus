#!/bin/sh
# Runs once, on first start of an empty data volume, as the postgres superuser.
# Passwords come from the container environment (see docker-compose.yml).
#
# Scope: this script only creates what must exist before anything else can start on a FRESH
# volume: the Phase 1 roles, the litellm database (CREATE DATABASE ... OWNER litellm needs the
# role first, and llm-gateway does not wait for db-roles), the extensions and the schemas
# (AUTHORIZATION cb_migrator needs that role too). Everything added later (brain_worker,
# event_receiver, brain-schema grants) belongs to infra/postgres/bootstrap/roles.sh, which the
# db-roles one-shot runs on every `up` before migrations, on fresh and existing volumes alike.
# Do not add new roles here: init never runs again on an existing volume.
set -eu

: "${POSTGRES_DB:?}" "${MIGRATOR_DB_PASSWORD:?}" "${CONTROL_PLANE_DB_PASSWORD:?}" "${LITELLM_DB_PASSWORD:?}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
  -v db="$POSTGRES_DB" \
  -v migrator_pw="$MIGRATOR_DB_PASSWORD" \
  -v cp_pw="$CONTROL_PLANE_DB_PASSWORD" \
  -v litellm_pw="$LITELLM_DB_PASSWORD" <<'SQL'
CREATE ROLE cb_migrator LOGIN PASSWORD :'migrator_pw';
CREATE ROLE control_plane LOGIN PASSWORD :'cp_pw';
CREATE ROLE litellm LOGIN PASSWORD :'litellm_pw';

GRANT CONNECT ON DATABASE :"db" TO cb_migrator, control_plane;
SELECT format('CREATE DATABASE litellm OWNER litellm') \gexec
SQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS citext;

REVOKE CREATE ON SCHEMA public FROM PUBLIC;

CREATE SCHEMA control AUTHORIZATION cb_migrator;
CREATE SCHEMA brain AUTHORIZATION cb_migrator;

GRANT USAGE ON SCHEMA control TO control_plane;
ALTER DEFAULT PRIVILEGES FOR ROLE cb_migrator IN SCHEMA control
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO control_plane;
ALTER DEFAULT PRIVILEGES FOR ROLE cb_migrator IN SCHEMA control
  GRANT USAGE, SELECT ON SEQUENCES TO control_plane;
-- brain-schema grants for brain_worker / event_receiver come from bootstrap/roles.sh (db-roles).
SQL
