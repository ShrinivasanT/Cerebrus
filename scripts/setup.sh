#!/usr/bin/env bash
# First-time (and repeatable) setup: .env, generated secrets, stack start, LiteLLM keys,
# migrations, demo Drive source, smoke test. Safe to re-run: never overwrites a non-empty .env value and never
# prints secret values.
#
# Env switches: SKIP_LLM_CHECK=1 (don't require a provider key), SKIP_SMOKE=1,
#               SMOKE_SKIP_LLM=1 (smoke test skips the LLM call).
set -euo pipefail

cd "$(dirname "$0")/.."
ENV_FILE=".env"

info() { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() { printf 'error: %s\n' "$*" >&2; exit 1; }

# 1. Prerequisites -----------------------------------------------------------------------------
info "Checking prerequisites"
command -v docker >/dev/null 2>&1 || die "docker not found. Install Docker: https://docs.docker.com/get-docker/"
docker info >/dev/null 2>&1 || die "the Docker daemon is not running. Start Docker and re-run."
docker compose version >/dev/null 2>&1 || die "'docker compose' (v2 plugin) not found. Upgrade Docker or install the compose plugin."
command -v uv >/dev/null 2>&1 || die "uv not found. Install it: https://docs.astral.sh/uv/getting-started/installation/"
command -v openssl >/dev/null 2>&1 || die "openssl not found. Install openssl and re-run."

# 2. .env ----------------------------------------------------------------------------------------
if [ ! -f "$ENV_FILE" ]; then
  [ -f .env.example ] || die ".env.example not found; run from the repository checkout."
  cp .env.example "$ENV_FILE"
  info "Created $ENV_FILE from .env.example"
fi
chmod 600 "$ENV_FILE"

# ./secrets is bind-mounted into the brain containers; create it here so Docker doesn't create
# it root-owned. It is gitignored and holds Google credential files only.
mkdir -p secrets

# Value of VAR in .env ("" if unset or empty). Surrounding quotes are stripped.
env_get() {
  local v
  v="$(grep -E "^$1=" "$ENV_FILE" | head -n1 | cut -d= -f2- || true)"
  v="${v%$'\r'}"
  v="${v#\"}"; v="${v%\"}"
  printf '%s' "$v"
}

# Set VAR=value in place (portable awk rewrite; the value travels via the environment, not argv).
env_set() {
  local tmp
  tmp="$(mktemp)"
  VAL="$2" awk -v k="$1" '
    BEGIN { done = 0 }
    index($0, k "=") == 1 && !done { print k "=" ENVIRON["VAL"]; done = 1; next }
    { print }
    END { if (!done) print k "=" ENVIRON["VAL"] }
  ' "$ENV_FILE" > "$tmp"
  cat "$tmp" > "$ENV_FILE"
  rm -f "$tmp"
}

# Add keys that exist in .env.example but not in an older .env (existing values are untouched).
ensure_keys() {
  local var line
  for var in "$@"; do
    grep -qE "^${var}=" "$ENV_FILE" && continue
    line="$(grep -E "^${var}=" .env.example | head -n1 || true)"
    [ -n "$line" ] || continue
    env_set "$var" "${line#*=}"
    ADDED+=("$var")
  done
}

ADDED=()
ensure_keys BRAIN_WORKER_DB_PASSWORD EVENT_RECEIVER_DB_PASSWORD LITELLM_BRAIN_KEY \
  BRAIN_LLM_BUDGET_USD EMBEDDINGS_BACKEND ENTITY_EXTRACTION_ENABLED ENTITY_MAX_CHUNKS_PER_DOC \
  EXTRACTION_MODEL GOOGLE_DRIVE_MODE DEMO_DRIVE_MANIFEST DEMO_DRIVE_STATE \
  GOOGLE_OAUTH_CLIENT_FILE GOOGLE_OAUTH_TOKEN_FILE GOOGLE_SERVICE_ACCOUNT_FILE GOOGLE_ADMIN_EMAIL \
  GOOGLE_DRIVE_WEBHOOK_TOKEN DRIVE_SYNC_TRIGGER DRIVE_POLL_INTERVAL_SECONDS \
  RECONCILE_INTERVAL_HOURS GROUP_SYNC_INTERVAL_MINUTES MAX_FILE_BYTES CHUNK_TARGET_TOKENS \
  CHUNK_OVERLAP_TOKENS BRAIN_SEARCH_DB_PASSWORD BRAIN_API_TOKEN BRAIN_API_URL DEMO_PERSONA_PASSWORD \
  TELEGRAM_MODE TELEGRAM_BOT_TOKEN TELEGRAM_WEBHOOK_SECRET TELEGRAM_POLL_TIMEOUT AGENT_DB_PASSWORD \
  AGENT_LLM_BACKEND AGENT_CHAT_MODEL LITELLM_AGENT_KEY AGENT_LLM_BUDGET_USD \
  COMPOSIO_MODE COMPOSIO_API_KEY COMPOSIO_TOOLKITS COMPOSIO_CALLBACK_URL TOOL_APPROVAL_TTL_MINUTES \
  DASHBOARD_URL CONTROL_PLANE_URL CONFIG_POLL_SECONDS CONFIG_TOKEN_LLM_GATEWAY \
  CONFIG_TOKEN_CHANNEL_GATEWAY CONFIG_TOKEN_EVENT_RECEIVER CONFIG_TOKEN_AGENT CONFIG_TOKEN_BRAIN \
  OBS_READER_DB_PASSWORD OBS_SPAN_RETENTION_DAYS SIGNUP_PASSWORD_ENABLED SIGNUP_ALLOWED_DOMAINS \
  AGENT_INTERNAL_TOKEN DRIVE_USER_CONNECT_ENABLED
if [ "${#ADDED[@]}" -gt 0 ]; then
  info "Added new keys to $ENV_FILE: ${ADDED[*]}"
fi

# 3. Generated secrets -----------------------------------------------------------------------------
generate_if_empty() { # VAR kind
  local var="$1" kind="$2" value
  [ -z "$(env_get "$var")" ] || return 0
  case "$kind" in
    hex32) value="$(openssl rand -hex 32)" ;;
    hex24) value="$(openssl rand -hex 24)" ;;
    b64) value="$(openssl rand -base64 32)" ;;
    sk) value="sk-$(openssl rand -hex 32)" ;;
    *) die "internal error: unknown kind $kind" ;;
  esac
  env_set "$var" "$value"
  GENERATED+=("$var")
}

GENERATED=()
for v in POSTGRES_PASSWORD MIGRATOR_DB_PASSWORD CONTROL_PLANE_DB_PASSWORD LITELLM_DB_PASSWORD \
  MINIO_ROOT_PASSWORD RABBITMQ_PASSWORD JWT_SECRET BRAIN_WORKER_DB_PASSWORD \
  EVENT_RECEIVER_DB_PASSWORD GOOGLE_DRIVE_WEBHOOK_TOKEN BRAIN_SEARCH_DB_PASSWORD \
  BRAIN_API_TOKEN DEMO_PERSONA_PASSWORD AGENT_DB_PASSWORD TELEGRAM_WEBHOOK_SECRET \
  OBS_READER_DB_PASSWORD CONFIG_TOKEN_LLM_GATEWAY CONFIG_TOKEN_CHANNEL_GATEWAY \
  CONFIG_TOKEN_EVENT_RECEIVER CONFIG_TOKEN_AGENT CONFIG_TOKEN_BRAIN AGENT_INTERNAL_TOKEN; do
  generate_if_empty "$v" hex32
done
generate_if_empty SECRETS_ENCRYPTION_KEY b64
generate_if_empty LITELLM_MASTER_KEY sk
generate_if_empty BOOTSTRAP_ADMIN_PASSWORD hex24

if [ "${#GENERATED[@]}" -gt 0 ]; then
  info "Generated values in $ENV_FILE for: ${GENERATED[*]}"
  echo "    BACK UP SECRETS_ENCRYPTION_KEY: losing it makes every stored secret unreadable."
else
  info "$ENV_FILE already has all generated values; nothing rotated"
fi

# 4. LLM provider -----------------------------------------------------------------------------------
have_provider=0
for v in OPENAI_API_KEY ANTHROPIC_API_KEY GEMINI_API_KEY; do
  [ -z "$(env_get "$v")" ] || have_provider=1
done
llm_problem=""
[ "$have_provider" -eq 1 ] || llm_problem="no provider key set (OPENAI_API_KEY, ANTHROPIC_API_KEY or GEMINI_API_KEY)"
if [ -z "$(env_get DEFAULT_CHAT_MODEL)" ]; then
  llm_problem="${llm_problem:+$llm_problem; }DEFAULT_CHAT_MODEL is empty (e.g. anthropic/claude-sonnet-5-5)"
fi
if [ -n "$llm_problem" ]; then
  if [ "${SKIP_LLM_CHECK:-0}" = "1" ]; then
    warn "LLM not configured ($llm_problem); /admin/llm/test will not work (SKIP_LLM_CHECK=1)"
  else
    die "LLM not configured: $llm_problem. Edit $ENV_FILE and re-run (or set SKIP_LLM_CHECK=1 to continue without)."
  fi
fi

# 5. Start the stack ----------------------------------------------------------------------------------
info "Installing Python dependencies (uv sync)"
uv sync

# Wait on the long-running services only: `up --wait` on every service fails once one-shot
# containers exit. Their one-shot dependencies (db-roles, migrate, minio-init, obs-init) run first.
SERVICES=(control-plane brain-worker brain-scheduler event-receiver brain-api channel-gateway agent dashboard)
info "Starting the stack (this builds the images on first run)"
if ! docker compose up -d --build --wait "${SERVICES[@]}"; then
  docker compose ps -a || true
  die "the stack did not become healthy. Inspect with: docker compose logs <service>"
fi

# 6. LiteLLM virtual keys -------------------------------------------------------------------------------
# One script creates the keys (control plane, brain and agent), each with its own spend cap.
info "Ensuring the LiteLLM virtual keys"
cp_key_before="$(env_get LITELLM_CONTROL_PLANE_KEY)"
brain_key_before="$(env_get LITELLM_BRAIN_KEY)"
agent_key_before="$(env_get LITELLM_AGENT_KEY)"
./scripts/llm_virtual_key.sh
if { [ -z "$cp_key_before" ] && [ -n "$(env_get LITELLM_CONTROL_PLANE_KEY)" ]; } ||
  { [ -z "$brain_key_before" ] && [ -n "$(env_get LITELLM_BRAIN_KEY)" ]; } ||
  { [ -z "$agent_key_before" ] && [ -n "$(env_get LITELLM_AGENT_KEY)" ]; }; then
  info "Recreating control-plane, the brain services and the agent to pick up the new keys"
  docker compose up -d --wait control-plane brain-worker brain-scheduler brain-api agent ||
    { docker compose ps -a || true; die "services did not recover"; }
fi

# 7. Migrations -------------------------------------------------------------------------------------------
info "Running migrations"
docker compose run --rm migrate

# 8. Demo source ------------------------------------------------------------------------------------------
# In fake mode, make sure the "Demo Drive" source exists. Creating it enabled queues the first
# backfill. Credentials travel via the environment of the helper only and are never printed.
drive_mode="$(env_get GOOGLE_DRIVE_MODE)"
demo_mode=0
if [ -z "$drive_mode" ] || [ "$drive_mode" = "fake" ]; then
  demo_mode=1
  info "Ensuring the demo Drive source"
  ADMIN_EMAIL="$(env_get BOOTSTRAP_ADMIN_EMAIL)" ADMIN_PASSWORD="$(env_get BOOTSTRAP_ADMIN_PASSWORD)" \
    API_URL="http://localhost:8000" uv run python - <<'PY' || die "could not create the demo source (see the message above)"
import os
import sys

import httpx

api = os.environ["API_URL"]
config = {
    "default_level": "internal",
    "folder_rules": [
        {"folder_id": "fld_hr", "level": "confidential"},
        {"folder_id": "fld_payroll", "level": "restricted"},
        {"folder_id": "fld_public", "level": "public"},
    ],
}
try:
    with httpx.Client(base_url=api, timeout=30) as client:
        login = client.post(
            "/auth/login",
            json={
                "email": os.environ["ADMIN_EMAIL"],
                "password": os.environ["ADMIN_PASSWORD"],
            },
        )
        login.raise_for_status()
        headers = {"Authorization": "Bearer " + login.json()["access_token"]}
        listing = client.get("/admin/sources", headers=headers)
        listing.raise_for_status()
        body = listing.json()
        rows = body.get("items", []) if isinstance(body, dict) else body
        if any(r.get("type") == "google_drive" and r.get("name") == "Demo Drive" for r in rows):
            print("demo source already exists")
        else:
            created = client.post(
                "/admin/sources",
                headers=headers,
                json={
                    "type": "google_drive",
                    "name": "Demo Drive",
                    "config": config,
                    "enabled": True,
                },
            )
            created.raise_for_status()
            print("demo source created; backfill queued")
except (httpx.HTTPError, KeyError, ValueError) as exc:
    # Only the exception type and HTTP status: never the request, headers or bodies.
    status = getattr(getattr(exc, "response", None), "status_code", "-")
    print(f"error: {type(exc).__name__} (HTTP {status})", file=sys.stderr)
    sys.exit(1)
PY

  info "Ensuring the demo personas and policies"
  ADMIN_EMAIL="$(env_get BOOTSTRAP_ADMIN_EMAIL)" ADMIN_PASSWORD="$(env_get BOOTSTRAP_ADMIN_PASSWORD)" \
    PERSONA_PASSWORD="$(env_get DEMO_PERSONA_PASSWORD)" API_URL="http://localhost:8000" \
    uv run python - <<'PY' || die "could not seed the demo personas and policies (see the message above)"
import os
import sys

import httpx

api = os.environ["API_URL"]
SOURCE_NAME = "Demo Drive"
SOURCE_CONFIG = {
    "default_level": "internal",
    "folder_rules": [
        {"folder_id": "fld_hr", "level": "confidential"},
        {"folder_id": "fld_payroll", "level": "restricted"},
        {"folder_id": "fld_public", "level": "public"},
    ],
}
DEPARTMENTS = ["Engineering", "HR", "Finance"]
# email -> (roles, departments, disabled)
PERSONAS = {
    "alice@demo.test": (["member"], ["Engineering"], False),
    "bob@demo.test": (["member"], ["Engineering"], False),
    "harry@demo.test": (["member"], ["HR"], False),
    "cfo@demo.test": (["member"], ["Finance"], False),
    "dave@demo.test": (["member"], [], False),
    "eve@outside.test": (["member"], [], False),
    "nora@demo.test": ([], [], False),
    "pat@demo.test": (["member"], ["Engineering"], True),
}
# (role name or None, department name or None, max_level)
POLICIES = [
    ("member", None, "internal"),
    (None, "HR", "confidential"),
    (None, "Finance", "restricted"),
    (None, None, "public"),
]
SOURCE_TYPE = "google_drive"


def rows_of(resp):
    body = resp.json()
    return body.get("items", []) if isinstance(body, dict) else body


try:
    persona_password = os.environ["PERSONA_PASSWORD"]
    if not persona_password:
        raise ValueError("DEMO_PERSONA_PASSWORD is empty")
    with httpx.Client(base_url=api, timeout=30) as client:
        login = client.post(
            "/auth/login",
            json={"email": os.environ["ADMIN_EMAIL"], "password": os.environ["ADMIN_PASSWORD"]},
        )
        login.raise_for_status()
        client.headers["Authorization"] = "Bearer " + login.json()["access_token"]

        def get(path, **params):
            r = client.get(path, params=params)
            r.raise_for_status()
            return r

        # a. Demo source config (a change triggers a reclassify in the control plane).
        for row in rows_of(get("/admin/sources")):
            if row.get("type") == SOURCE_TYPE and row.get("name") == SOURCE_NAME:
                if row.get("config") != SOURCE_CONFIG:
                    client.patch(
                        f"/admin/sources/{row['id']}", json={"config": SOURCE_CONFIG}
                    ).raise_for_status()
                break

        # b. Departments.
        dept_ids = {d["name"]: d["id"] for d in get("/admin/departments").json()}
        for name in DEPARTMENTS:
            if name not in dept_ids:
                r = client.post("/admin/departments", json={"name": name})
                r.raise_for_status()
                dept_ids[name] = r.json()["id"]

        # c. Persona users.
        users = {}
        offset = 0
        while True:
            page = get("/admin/users", limit=200, offset=offset).json()
            for u in page["items"]:
                users[u["email"].lower()] = u
            offset += 200
            if offset >= page["total"]:
                break
        for email, (roles, depts, disabled) in PERSONAS.items():
            user = users.get(email)
            if user is None:
                r = client.post(
                    "/admin/users",
                    json={
                        "email": email,
                        "name": email.split("@")[0].capitalize(),
                        "password": persona_password,
                        "roles": roles,
                        "departments": depts,
                    },
                )
                r.raise_for_status()
                user = r.json()
            if sorted(user.get("roles", [])) != sorted(roles):
                client.put(
                    f"/admin/users/{user['id']}/roles", json={"roles": roles}
                ).raise_for_status()
            if sorted(user.get("departments", [])) != sorted(depts):
                client.put(
                    f"/admin/users/{user['id']}/departments", json={"departments": depts}
                ).raise_for_status()
            if disabled and user.get("status") != "disabled":
                client.post(f"/admin/users/{user['id']}/disable").raise_for_status()

        # d. Policies on google_drive, matched by (source_type, role, department).
        roles_by_name = {r["name"]: r["id"] for r in get("/admin/roles").json()}
        if "member" not in roles_by_name:
            raise ValueError("role 'member' not found")
        existing = {
            (p["source_type"], p["role_id"], p["department_id"]): p
            for p in get("/admin/policies").json()
        }
        for role_name, dept_name, level in POLICIES:
            role_id = roles_by_name[role_name] if role_name else None
            dept_id = dept_ids[dept_name] if dept_name else None
            found = existing.get((SOURCE_TYPE, role_id, dept_id))
            if found is None:
                client.post(
                    "/admin/policies",
                    json={
                        "source_type": SOURCE_TYPE,
                        "role_id": role_id,
                        "department_id": dept_id,
                        "max_level": level,
                    },
                ).raise_for_status()
            elif found["max_level"] != level:
                client.patch(
                    f"/admin/policies/{found['id']}", json={"max_level": level}
                ).raise_for_status()
    print("demo personas and policies ready")
except (httpx.HTTPError, KeyError, ValueError) as exc:
    # Only the exception type and HTTP status: never the request, headers or bodies.
    status = getattr(getattr(exc, "response", None), "status_code", "-")
    print(f"error: {type(exc).__name__} (HTTP {status})", file=sys.stderr)
    sys.exit(1)
PY
fi

# 9. Smoke test ---------------------------------------------------------------------------------------------
if [ "${SKIP_SMOKE:-0}" != "1" ]; then
  info "Running the smoke test"
  uv run python scripts/smoke_test.py
fi

app_env="$(env_get APP_ENV)"
base_url="$(env_get PUBLIC_BASE_URL)"
docs_line=""
if [ "${app_env:-development}" = "development" ]; then
  docs_line="  API docs           ${base_url:-http://localhost:8000}/docs"$'\n'
fi
cat <<DONE

Company Brain is up.
  Control plane      ${base_url:-http://localhost:8000}
${docs_line}  MinIO console      http://localhost:9001
  RabbitMQ mgmt      http://localhost:15672
  Admin login        $(env_get BOOTSTRAP_ADMIN_EMAIL)
  Admin password     stored in $ENV_FILE as BOOTSTRAP_ADMIN_PASSWORD
  Event receiver     http://localhost:8080
  Dashboard          $(env_get DASHBOARD_URL)
DONE
if [ "$demo_mode" -eq 1 ]; then
  cat <<DEMO

Demo mode (GOOGLE_DRIVE_MODE=fake): the built-in Acme Robotics Drive is being indexed with fake
embeddings, which costs nothing.
  make brain-status                         ingestion counts
  make demo-drive ARGS="list"               simulate Drive edits and sharing changes
  docs/third-party-setup.md                 connect your own Google Drive
DEMO
fi
