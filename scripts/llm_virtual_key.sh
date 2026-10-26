#!/usr/bin/env bash
# Create the LiteLLM virtual keys and store them in .env. Idempotent per variable: a key whose
# variable is already set is left alone. Never prints key values.
#
#   control-plane -> LITELLM_CONTROL_PLANE_KEY   (no restrictions)
#   brain         -> LITELLM_BRAIN_KEY           (models embedding + extract, hard budget)
#
#   agent         -> LITELLM_AGENT_KEY           (models chat-default + chat-fallback, hard budget)
#
# The brain budget comes from BRAIN_LLM_BUDGET_USD in .env (default 1.0, must be a positive
# number) and renews every 30 days; the gateway refuses calls once it is spent. The agent budget
# works the same way via AGENT_LLM_BUDGET_USD.
set -euo pipefail

cd "$(dirname "$0")/.."
ENV_FILE=".env"

[ -f "$ENV_FILE" ] || { echo "error: $ENV_FILE not found" >&2; exit 1; }

# Print the value of a variable from .env (empty if unset).
env_value() {
  grep -E "^$1=" "$ENV_FILE" | head -n1 | cut -d= -f2- | tr -d '\r' || true
}

# Set VAR=value in .env, replacing an existing line or appending one.
store_value() {
  local var="$1" value="$2" tmp
  tmp="$(mktemp)"
  awk -v var="$var" -v val="$value" '
    BEGIN { prefix = var "=" }
    index($0, prefix) == 1 { print prefix val; done = 1; next }
    { print }
    END { if (!done) print prefix val }
  ' "$ENV_FILE" > "$tmp"
  cat "$tmp" > "$ENV_FILE"
  rm -f "$tmp"
}

# ensure_key <alias> <env var> <models json array or ""> <max_budget or ""> <budget_duration or "">
ensure_key() {
  local alias="$1" var="$2" models="$3" budget="$4" duration="$5" key
  if [ -n "$(env_value "$var")" ]; then
    echo "$var already set; nothing to do for '$alias'."
    return 0
  fi

  # The gateway port is not published on the host, so call it from inside its own container.
  # LITELLM_MASTER_KEY is read from the container's environment, so it never appears in argv.
  # Only non-secret parameters are passed as arguments.
  key="$(docker compose exec -T llm-gateway python -c '
import json, os, sys, urllib.request
alias, models, budget, duration = sys.argv[1:5]
body = {"key_alias": alias}
if models:
    body["models"] = json.loads(models)
if budget:
    body["max_budget"] = float(budget)
if duration:
    body["budget_duration"] = duration
req = urllib.request.Request(
    "http://127.0.0.1:4000/key/generate",
    data=json.dumps(body).encode(),
    headers={
        "Authorization": "Bearer " + os.environ["LITELLM_MASTER_KEY"],
        "Content-Type": "application/json",
    },
)
print(json.load(urllib.request.urlopen(req, timeout=30))["key"])
' "$alias" "$models" "$budget" "$duration")"
  key="$(printf '%s' "$key" | tr -d '\r\n')"
  case "$key" in sk-*) ;; *) echo "error: gateway did not return a key for '$alias'" >&2; exit 1 ;; esac

  store_value "$var" "$key"
  echo "Created virtual key '$alias' and stored it in $ENV_FILE as $var."
}

# Validate the budgets up front so a typo fails before any key is created.
budget_for() { # <env var> -> validated budget (default 1.0)
  local value
  value="$(env_value "$1")"
  value="${value:-1.0}"
  if ! printf '%s' "$value" | awk '/^[0-9]+(\.[0-9]+)?$/ && $1 + 0 > 0 { ok = 1 } END { exit !ok }'; then
    echo "error: $1 must be a positive number" >&2
    exit 1
  fi
  printf '%s' "$value"
}
budget="$(budget_for BRAIN_LLM_BUDGET_USD)"
agent_budget="$(budget_for AGENT_LLM_BUDGET_USD)"

ensure_key "control-plane" LITELLM_CONTROL_PLANE_KEY "" "" ""
ensure_key "brain" LITELLM_BRAIN_KEY '["embedding","extract"]' "$budget" "30d"
ensure_key "agent" LITELLM_AGENT_KEY '["chat-default","chat-fallback"]' "$agent_budget" "30d"

echo "Recreate dependent services to pick up new keys: docker compose up -d control-plane brain-worker agent"
