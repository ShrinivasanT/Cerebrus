#!/bin/sh
# Idempotent role and grant bootstrap, run as the postgres superuser on every `compose up` by the
# db-roles one-shot service (before migrations). Creates missing login roles, re-applies their
# passwords from the environment, and sets schema-level grants and default privileges.
# Table-specific grants for roles other than brain_worker live in the migrations, because the
# tables do not exist yet on a fresh volume.
#
# Env: PGHOST, PGUSER, PGPASSWORD (superuser), POSTGRES_DB, MIGRATOR_DB_PASSWORD,
#      CONTROL_PLANE_DB_PASSWORD, LITELLM_DB_PASSWORD, BRAIN_WORKER_DB_PASSWORD,
#      EVENT_RECEIVER_DB_PASSWORD, BRAIN_SEARCH_DB_PASSWORD, AGENT_DB_PASSWORD,
#      OBS_READER_DB_PASSWORD
set -eu

: "${POSTGRES_DB:?}" "${MIGRATOR_DB_PASSWORD:?}" "${CONTROL_PLANE_DB_PASSWORD:?}"
: "${LITELLM_DB_PASSWORD:?}" "${BRAIN_WORKER_DB_PASSWORD:?}" "${EVENT_RECEIVER_DB_PASSWORD:?}"
: "${BRAIN_SEARCH_DB_PASSWORD:?}" "${AGENT_DB_PASSWORD:?}" "${OBS_READER_DB_PASSWORD:?}"

# Passwords travel as psql variables and are quoted by psql (:'var'), never interpolated by sh.
psql -v ON_ERROR_STOP=1 --dbname "$POSTGRES_DB" \
  -v db="$POSTGRES_DB" \
  -v migrator_pw="$MIGRATOR_DB_PASSWORD" \
  -v cp_pw="$CONTROL_PLANE_DB_PASSWORD" \
  -v litellm_pw="$LITELLM_DB_PASSWORD" \
  -v bw_pw="$BRAIN_WORKER_DB_PASSWORD" \
  -v er_pw="$EVENT_RECEIVER_DB_PASSWORD" \
  -v bs_pw="$BRAIN_SEARCH_DB_PASSWORD" \
  -v ag_pw="$AGENT_DB_PASSWORD" \
  -v obs_pw="$OBS_READER_DB_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN', r)
FROM unnest(ARRAY[
  'cb_migrator', 'control_plane', 'litellm', 'brain_worker', 'event_receiver', 'brain_search',
  'agent_service', 'obs_reader'
]) AS r
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) \gexec

ALTER ROLE cb_migrator PASSWORD :'migrator_pw';
ALTER ROLE control_plane PASSWORD :'cp_pw';
ALTER ROLE litellm PASSWORD :'litellm_pw';
ALTER ROLE brain_worker PASSWORD :'bw_pw';
ALTER ROLE event_receiver PASSWORD :'er_pw';
ALTER ROLE brain_search PASSWORD :'bs_pw';
ALTER ROLE agent_service PASSWORD :'ag_pw';
-- obs_reader: the control plane's read-only login to the litellm database, limited to the
-- cb_obs views (no prompt or response columns). Views and grants: infra/postgres/obs/.
ALTER ROLE obs_reader PASSWORD :'obs_pw';

GRANT CONNECT ON DATABASE :"db"
  TO cb_migrator, control_plane, brain_worker, event_receiver, brain_search, agent_service;

-- agent schema: the agent service's own state (conversation memory, dedupe, link attempts).
-- Created here because init only runs on a fresh volume. Tables and grants: control 0003.
CREATE SCHEMA IF NOT EXISTS agent AUTHORIZATION cb_migrator;
GRANT USAGE ON SCHEMA agent, control TO agent_service;

-- obs schema: trace spans (ids, timings, counts; never text). Tables and grants: control 0005.
CREATE SCHEMA IF NOT EXISTS obs AUTHORIZATION cb_migrator;
GRANT USAGE ON SCHEMA obs TO control_plane, agent_service, brain_search, brain_worker;

-- brain_search: read-only retrieval role. Table grants and RLS policies live in migrations
-- (control 0002, brain 0003); every brain row it sees is filtered by the request's context.
GRANT USAGE ON SCHEMA brain, control TO brain_search;

-- brain_worker: full read/write on the brain schema (RLS policies in migration 0002 let it
-- through the deny-all placeholder). Existing tables now, future tables via default privileges.
GRANT USAGE ON SCHEMA brain TO brain_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA brain TO brain_worker;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA brain TO brain_worker;
ALTER DEFAULT PRIVILEGES FOR ROLE cb_migrator IN SCHEMA brain
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO brain_worker;
ALTER DEFAULT PRIVILEGES FOR ROLE cb_migrator IN SCHEMA brain
  GRANT USAGE, SELECT ON SEQUENCES TO brain_worker;

-- brain_counts: NOLOGIN owner of brain.source_document_counts() (brain 0004). Its own RLS policy
-- lets the function count documents without the migrator (table owner, FORCE RLS) or
-- control_plane ever seeing rows. The migrator may SET ROLE to it (needed to hand over the
-- function) but does NOT inherit it: policies apply to inheriting members too.
SELECT 'CREATE ROLE brain_counts NOLOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'brain_counts') \gexec
GRANT USAGE, CREATE ON SCHEMA brain TO brain_counts;
GRANT brain_counts TO cb_migrator WITH INHERIT FALSE, SET TRUE;
SQL

echo "db-roles: roles and grants are up to date"
