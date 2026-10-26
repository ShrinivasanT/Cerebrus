# Phase 6 — Dashboard: plan

## Context
Phases 1–5 are built (uncommitted). Every connector, channel and LLM setting is an env var that is
read once at startup. The secrets vault (`control.secrets`, AES-GCM in the control plane) exists,
but no service reads it. There is no browser UI: `apps/dashboard/` is a placeholder and Node isn't
used anywhere. Usage and cost data exists only inside LiteLLM's `litellm` database. Trace ids exist
only in stdout logs, and the trace breaks at agent → brain-api and → LiteLLM.

**Done when:** an admin can set up users, policies, connectors and channels **without touching
config files**, and can see usage, cost and traces.

The work runs as in Phase 5:
1. Approved 2026-10-25. This file is the brief; `docs/plans/phase-6-execution.md` holds the
   frozen contracts, tracks and file ownership, and wins on any conflict.
2. Run waves with parallel **Sonnet** subagents. No commits until you review.

## Decisions (agreed)
| Topic | Decision |
| --- | --- |
| Config flow | The **control plane is the config authority.** Settings go in a DB table; credentials go in the vault. Each service polls `GET /internal/v1/config/{service}` every 30 s with its own token and gets only its own keys, decrypted. It hot-reloads (see table below). `.env` stays as the fallback when a key has no DB value. No Docker socket; the encryption key stays in the control plane. |
| Signup | Google first login (exists) **plus** email/password signup. Both create `pending` users; an admin approves or rejects. Password signup is limited to allowed email domains (default: `GOOGLE_WORKSPACE_DOMAIN`) and can be switched off. |
| Observability | Cost, tokens and budgets per service, model, user and day come from LiteLLM's DB through **read-only views** (prompt and response columns excluded). Plus a small `obs.trace_spans` table (ids, timings, counts; **never text**) for message → search → LLM → tools traces. |
| Tool rules | `control.tool_policies(toolkit, role?, department?, access read|write)`. A toolkit with **no rules** keeps today's behaviour (every linked, active user gets read+write). Once a toolkit has any rule, only users who match a rule get it (fail closed). |
| Dashboard | React + Vite + TypeScript, react-router, TanStack Query, plain CSS, recharts. Built in a multi-stage image and served by **nginx on :3000**, which also proxies `/api/*` to the control plane, so the dashboard and API share an origin (no CORS). |
| Browser auth | The access token lives in memory. The refresh token is an **httpOnly, SameSite=Strict cookie** on `/api/auth/session/*`, and those endpoints require the header `X-CB-Client: dashboard` (CSRF guard). The existing JSON token endpoints stay for scripts. The Google callback sets the cookie and redirects to the dashboard. |

### What each service hot-reloads
| Service | Keys (DB value, else env) | On change |
| --- | --- | --- |
| llm-gateway | `openai/anthropic/gemini` API keys (secrets), default, fallback, embedding and extraction models | `render_config.py` becomes a small supervisor: poll, re-render, restart the LiteLLM child (a few seconds of downtime) |
| channel-gateway | `telegram.mode` (`off|fake|polling|webhook`), `telegram.bot_token`*, `telegram.webhook_secret`*, `public_url` | stop the runner, rebuild the client and runner, start again |
| event-receiver | `telegram.mode`, `telegram.webhook_secret`* | settings are read through a mutable holder on each request |
| agent | `agent.llm_backend`, `composio.mode`, `composio.api_key`*, `composio.toolkits`, `composio.callback_url`, `tools.approval_ttl_minutes` | rebuild the answerer, planner and tool gateway and swap them into the handler |
| brain worker + scheduler | `drive.mode`, `drive.oauth_token_json`*, `drive.service_account_json`*, `drive.admin_email` | drop the cached Drive client; the next job rebuilds it |
| control plane | `oidc.client_id`, `oidc.client_secret`*, `signup.*` | read from its own DB per request (short cache) |

\* stored in the vault; never returned by admin APIs (only a "set" flag and a last-4 hint).

Each service reports `POST /internal/v1/status/{service}` with `{revision, ok, error_code}` after it
applies a revision. The dashboard shows "applied / pending / error" per service.
`EMBEDDINGS_BACKEND` and the embedding dimension stay in env, because changing them needs a
re-index.

## Architecture
```
Browser ─► dashboard (nginx :3000) ─/api─► control-plane ──► Postgres control (settings, vault, tool_policies, obs.trace_spans)
                                              │  └──────────► litellm DB (cb_obs.* read-only views)
                                              ▲ GET /internal/v1/config/{svc} (token per service, 30 s poll, revision/ETag)
          llm-gateway · channel-gateway · event-receiver · agent · brain-worker/scheduler
agent / brain-api / brain-worker ──INSERT──► obs.trace_spans ; every LLM call sends user + tags + trace_id
```

## Wave 0 — contracts (done; details in phase-6-execution.md)
- **Control migration `0005_dashboard.py`:**
  - `control.settings(key PK, value jsonb, updated_by, updated_at)`.
  - `control.config_revision` (one bigint row, bumped in the same transaction as any settings or
    vault change).
  - `control.service_status(service PK, revision, ok, error_code, reported_at)`.
  - `control.tool_policies` plus the SECURITY DEFINER function
    `control.user_toolkit_access(user_id) → (toolkit, access)`, granted to `agent_service`.
  - Schema `obs` with `obs.trace_spans(id, trace_id, parent, span, service, started_at,
    duration_ms, status, user_id, attrs jsonb)`. Grants: INSERT for `agent_service`,
    `brain_search` and `brain_worker`; SELECT and DELETE for `control_plane`.
  - A check that `attrs` holds scalars only.
- **Brain migration `0004`:** `brain.source_document_counts()`, a SECURITY DEFINER function that
  returns `(source_id, status, count)`, granted to `control_plane`. This feeds per-status counts
  on the Connectors page.
- **`roles.sh` and `obs-init`:**
  - `roles.sh` adds login role `obs_reader` (`OBS_READER_DB_PASSWORD`).
  - A new one-shot compose service `obs-init` runs after llm-gateway is healthy. With psql it
    creates `cb_obs` views in the `litellm` DB (`spend_logs` without `messages`, `response` or
    `proxy_server_request`, plus `trace_id` extracted from metadata; `daily_spend`; `key_budgets`)
    and grants SELECT on them to `obs_reader`.
  - Column names are checked against the live LiteLLM v1.104.5 tables before they are frozen.
- **`cb_common`:**
  - `config_keys.py`: the **key registry**. Each key has a scope, type, `secret`, `services`,
    `env_fallback`, `hot` and a validator. Both the API and the services use it.
  - `remote_config.py`: `ConfigPayload{service, revision, values}` and the `RemoteConfig` client
    Protocol.
  - `spans.py`: the `SpanRecorder` Protocol and the allowed span names and attribute keys.
  - `http.py`: a trace-header httpx hook (signature only).
- **Control-plane wiring:**
  - New routers registered in `main.py` as stubs: `settings`, `internal`, `services`,
    `tool_policies`, `usage`, `traces`, `signup`, `session`.
  - `EXPECTED_AUDIT` and the route-guard lists in the shared test files are filled in for every
    new route, so tracks don't edit them.
- **Dashboard skeleton:**
  - `apps/dashboard` with `package.json` (versions pinned, each release ≥2 weeks old) and
    `package-lock.json` from `npm install`, plus `vite.config.ts`, `tsconfig`, `vitest`.
  - `src/api/client.ts` (fetch wrapper, typed errors).
  - `src/routes.tsx`, listing every page with placeholder modules each track fills in.
  - A layout shell.
- **Env and docs:** new env names in `.env.example` (`CONFIG_TOKEN_<SERVICE>` ×5,
  `OBS_READER_DB_PASSWORD`, `DASHBOARD_URL`); both docs written.

## Wave 1 — parallel Sonnet tracks (exclusive file ownership)
| Track | Owns | Work |
| --- | --- | --- |
| **CA** Auth & users | control-plane `routers/{auth,session,signup,users,me}.py`, `auth_service.py`, their schemas and tests | Cookie session login/refresh/logout with the CSRF header. Google callback goes to `DASHBOARD_URL/api/auth/google/callback`, sets the cookie, then 302s. `POST /auth/signup` always returns 202 (no enumeration), limited to 5/hour/IP, domain allowlist, pending password user. `POST /admin/users/{id}/reject` (pending → disabled), `/enable`, `PUT /password` (password users only; revokes tokens). OIDC client rebuilt from settings. |
| **CB** Config & policies | control-plane `routers/{settings,internal,services,tool_policies,levels,sources}.py`, `config_service.py`, their schemas and tests | `GET/PUT /admin/settings[/{key}]`: validated by the registry; secrets go to the vault and come back masked; revision bump and audit. `GET /internal/v1/config/{service}`: token check, ETag → 304, returns that service's keys only. `POST /internal/v1/status/{service}`. `GET /admin/services`. Tool-policy CRUD. Level create/delete (only when unused). Sources gain per-status document counts. |
| **CO** Observability API | control-plane `obs.py`, `routers/{usage,traces}.py` and tests | Second engine (`OBS_DATABASE_URL`). `/admin/usage/daily?from&to&group_by=service|model|user`, `/admin/usage/budgets`, `/admin/traces?…` (root spans, paginated), `/admin/traces/{trace_id}` (spans plus LLM calls with model, tokens, cost, duration, status). Hourly span purge (`OBS_SPAN_RETENTION_DAYS=14`). |
| **S1** Common runtime | `packages/common/**` (not contracts), `services/channel-gateway/**`, `services/event-receiver/**` | `RemoteConfig` implementation: httpx poll with ETag, last-known-good, env fallback, subscribers, status report, never logs values. `SpanRecorder` writes to `obs.trace_spans`; failures are swallowed. Trace-header httpx hook. Channel-gateway runner rebuilds on change (including `off`). Event-receiver mutable settings holder. |
| **S2** Agent | `services/agent/**` | Remote config plus hot swap of answerer, planner and tool gateway. Tool-policy filtering through `control.user_toolkit_access` (read-only access hides writes; `/tool` writes refused). LLM calls send `user`, tags `svc:agent`/`step:*` and `trace_id`. Spans: `agent.message`, `llm.plan`, `llm.answer`, `brain.search` (client side), `tool.read`, `tool.write`. Trace header forwarded to brain-api. Stdlib loggers moved to structlog. |
| **S3** Brain | `services/brain/**`, `services/brain-api/**`, `packages/connectors/**` | Drive credentials from config JSON (oauth token or service account) instead of files; the file path stays as fallback. Cached client invalidated on change. LLM tagging (`step:embed_query` vs `step:embed_ingest`, `step:extract`). Spans: `brain.search` (server side), `ingest.job`, `ingest.document`. Incoming trace header honoured. |
| **L** LLM gateway | `services/llm-gateway/**` | Stdlib supervisor: fetch config (env fallback), render, spawn LiteLLM, poll, restart on change, forward signals, report status. Keys stay `os.environ/` refs on the child's env, never written to the file. Unit tests with fake processes. |
| **D1** Dashboard: people & access | `apps/dashboard/src/{auth,pages/{login,signup,pending,users,roles,departments,levels,policies,tool-policies}}/**` | Login (password and Google), signup, waiting-for-approval page, auth context with silent refresh, admin guard. Users (filter by status, approve, reject, enable, roles, departments, reset password, effective access). Roles, departments, levels, policies, tool-policies editors. Vitest and testing-library tests. |
| **D2** Dashboard: system | `apps/dashboard/src/pages/{llm,connectors,channels,services,usage,traces,audit}/**`, `src/components/charts/**` | LLM keys and models (masked secrets, "test" button). Connectors (Drive mode, credential upload, sources, sync/reconcile, counts). Channels (Telegram mode, token, webhook). Services (applied revision and health). Usage and cost charts, budgets. Traces list and waterfall. Audit log with filters. Tests. |
| **H** Ops & docs | compose files, Makefile, CI, `scripts/{setup.sh,smoke_test.py,test_env.sh}`, `infra/nginx/**`, `apps/dashboard/Dockerfile`, README, `docs/{phases,third-party-setup}.md` | Dashboard image (node build → nginx, `/api` proxy, SPA fallback, security headers), port 3000. `obs-init` service. Per-service config tokens and env. `setup.sh` generates the new secrets. Make targets `dashboard-dev` and `test-dashboard`. CI node job (`npm ci`, lint, typecheck, test, build). Smoke checks (below). Docs. |
| **X** E2E | `tests/config_e2e/**`, `tests/agent_e2e/test_tool_policies.py` | Config propagation against the live DB (settings → revision → internal endpoint → masked admin view). Token scoping (agent token can't read the gateway's keys). Tool-policy matrix through the real SQL function and the handler. Spans written with no text columns. `obs_reader` can't see prompt columns. |

Rules for every agent are the same as Phases 2–5: own files only, no Docker, no real external
calls, no dependency changes (npm deps are frozen in wave 0), scoped checks, no commits, never log
secrets or user content.

## Wave 2 — integration (me)
Rebuild, `setup.sh`, then `make lint test test-access test-agent test-integration smoke`, plus
`test-dashboard`. Fix cross-track gaps, then do a quick browser pass of the dashboard in the
built-in browser pane.

## Verification
- All suites green, and `make test-access` unchanged.
- **Smoke (fake modes):**
  - the dashboard serves `/` and `/api/healthz`;
  - an admin logs in via the session cookie;
  - signup of an allowed-domain address gives a pending user → approve → active;
  - `PUT /admin/settings/telegram.mode=off` → the channel-gateway reports the new revision within
    about 40 s, then set it back to `fake`;
  - a vault secret is never returned;
  - a tool policy restricting github to admins means alice gets `TOOLS_NOT_ALLOWED`; deleting the
    policy restores access;
  - `/admin/usage/daily` answers;
  - a chat message produces a trace with `agent.message` and `brain.search` spans.
- **Manual:** open `http://localhost:3000`, then walk through users, policies, connectors,
  channels, usage and traces in the browser pane.
