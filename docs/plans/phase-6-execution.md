# Phase 6 — parallel execution: tracks, file ownership and contracts

Companion to [phase-6-dashboard.md](phase-6-dashboard.md). It freezes the interfaces so several
agents can work at once. **If it conflicts with the plan, this file wins.** The Phase 2 rules
apply unchanged:

- edit only the files you own; if you need a change elsewhere, say so in your report;
- no Docker;
- no real LLM, Telegram, Google, Composio or LiteLLM calls (mock HTTP with `httpx.MockTransport`
  or `mockFetch`);
- no dependency changes: no edits to `pyproject.toml`, `uv.lock`, `package.json` or
  `package-lock.json`;
- run only scoped checks:
  - Python: `uv run ruff check <paths>`, `uv run ruff format <paths>`, `uv run mypy <src>`
    (strict), `uv run pytest <tests> -q`;
  - dashboard: `cd apps/dashboard && npx tsc --noEmit && npx vitest run <files>`;
- integration tests may be written (`pytestmark = pytest.mark.integration`) but are run only in
  wave 2;
- no commits;
- **never log or return secrets, setting values, message text, tool arguments or results.**

Match the surrounding code: docstrings, naming, `__all__`, pydantic schemas, plain httpx.

## Waves

| Wave | Track | Files it owns (exclusively) |
| --- | --- | --- |
| 0 | **Contracts (orchestrator), done** — see the list below | listed files |
| 1 | **CA** Auth & users | control-plane `routers/{auth,session,signup,users,me}.py`, `auth_service.py`, `schemas/{auth,users,admin_users,session,signup}.py`, `oidc.py` (new), tests `test_session*.py`, `test_signup*.py`, `test_admin_users_phase6*.py`, `test_google_redirect*.py` |
| 1 | **CB** Config & policies | control-plane `routers/{admin_settings,internal,services,tool_policies,levels,sources,secrets,roles,departments}.py`, `config_service.py`, `schemas/{settings,internal,services,tool_policies,levels,sources}.py`, tests `test_admin_settings*.py`, `test_internal_config*.py`, `test_admin_services*.py`, `test_admin_tool_policies*.py`, `test_admin_levels_phase6*.py`, `test_sources_counts*.py` |
| 1 | **CO** Observability API | control-plane `obs.py`, `routers/{usage,traces}.py`, `schemas/{usage,traces}.py`, tests `test_usage*.py`, `test_traces*.py`, `test_obs*.py` |
| 1 | **S1** Common runtime + channels | `packages/common/src/cb_common/{config_client,span_recorder}.py` (new) and their tests in `packages/common/tests/`; `services/channel-gateway/**`, `services/event-receiver/**` (not pyprojects) |
| 1 | **S2** Agent | `services/agent/**` (not pyproject) |
| 1 | **S3** Brain | `services/brain/**`, `services/brain-api/**`, `packages/connectors/**` (not pyprojects) |
| 1 | **L** LLM gateway | `services/llm-gateway/**` |
| 1 | **D1** Dashboard: people & access | `apps/dashboard/src/auth/**`, `src/pages/{login,signup,pending,users,roles,departments,levels,policies,tool-policies}/**` |
| 1 | **D2** Dashboard: system & insights | `apps/dashboard/src/pages/{llm,connectors,channels,services,usage,traces,audit}/**`, `src/components/**` |
| 1 | **H** Ops & docs | `docker-compose*.yml`, `Makefile`, `.github/**`, `scripts/{setup.sh,smoke_test.py,test_env.sh}`, `infra/nginx/**`, `apps/dashboard/Dockerfile`, `apps/dashboard/README.md`, `README.md`, `docs/{phases,third-party-setup}.md`, `.env.example` (Phase 6 section exists; refine wording only) |
| 1 | **X** E2E | `tests/config_e2e/**` (new), `tests/agent_e2e/test_tool_policies.py` |
| 2 | **Integration (orchestrator)** | anything |

**Wave 0 files (frozen; read them, they are the contract):**
- Migrations:
  - `services/control-plane/migrations/versions/0005_dashboard.py`
  - `infra/postgres/migrations/brain/versions/0004_document_counts.py`
- Database setup: `infra/postgres/bootstrap/roles.sh` (`obs_reader` role, `obs` schema) and
  `infra/postgres/obs/litellm_views.sql` (`cb_obs` views, verified against LiteLLM v1.104.5).
- `packages/common/src/cb_common/`:
  - `config_keys.py` (the settings registry)
  - `remote_config.py` (wire protocol, `RemoteConfig`, `StaticRemoteConfig`)
  - `spans.py` (span names, attribute allowlist, `SpanRecorder`, `NullSpanRecorder`)
  - `http.py` (`add_trace_header`, `trace_headers`, `llm_extras`)
  - `models/{control,obs,base,__init__}.py` (`Setting`, `ConfigRevision`, `ServiceStatus`,
    `ToolPolicy`, `TraceSpan`, `ObsBase`)
- Control plane:
  - `settings.py` (new fields; `config_token(service)`)
  - stub routers `admin_settings`, `internal`, `services`, `tool_policies`, `usage`, `traces`,
    `signup`, `session`, all registered in `main.py`
  - `obs.py` and `config_service.py` stubs (frozen signatures)
  - `tests/test_audit_coverage.py`: `EXPECTED_AUDIT`, `UNAUDITED` and `NOT_DRIVEN` for every
    Phase 6 write route. Two of its unit tests fail until CA and CB add their routes; that is
    expected.
- Env: `.env.example` Phase 6 section; `scripts/setup.sh` generates `CONFIG_TOKEN_*` and
  `OBS_READER_DB_PASSWORD`; `docker-compose.yml` passes `OBS_READER_DB_PASSWORD` to db-roles.
- `apps/dashboard`:
  - setup files: `package.json` and `package-lock.json` (pinned), `vite.config.ts`,
    `tsconfig.json`, `index.html`;
  - shared modules: `src/{main,routes}.tsx`, `src/api/{client,types}.ts`, `src/auth/index.tsx`
    (stub; D1 replaces it but keeps its exports), `src/layout/Shell.tsx`, `src/styles.css`;
  - test helpers: `src/test/{setup.ts,render.tsx}`;
  - placeholder pages.

## Contracts

### Settings registry (`cb_common/config_keys.py`, done)
- Each `ConfigKey` has `key, group, type (str|bool|int|enum|list|json), services, label, help,
  env, secret, choices, default, min, max, pattern, warning`.
- The services that poll are `llm-gateway`, `channel-gateway`, `event-receiver`, `agent` and
  `brain`. `control-plane` reads its own DB.
- Functions:
  - `validate(key, value)` returns the normalised value or raises `ConfigValueError`. The
    message never contains the value.
  - `parse_env(key, raw)` gives the typed env fallback, or None.
  - `resolve(service, db_values, env)` gives the effective dict.
  - `secret_name(key)` is `"config." + key`.
  - `mask(value)` gives `"…abcd"` or `"set"`.
  - `keys_for(service)`.
  - `TOKEN_ENV`.
- Secrets live **only** in the vault, under `secret_name(key)`; non-secrets live in
  `control.settings`. Any write to either bumps `control.config_revision` **in the same
  transaction**.

### Wire protocol (`cb_common/remote_config.py`, done)
- **`GET /internal/v1/config/{service}`**
  - Request headers: `Authorization: Bearer <token>`, optional `If-None-Match: "<revision>"`.
  - Response: `200 ConfigPayload{service, revision, values}` with header `ETag: "<revision>"`, or
    `304` when the revision is unchanged.
  - `values` holds **only stored keys** of that service, with secrets decrypted.
  - Errors: `401` bad or missing token; `404` unknown service; `503` no token configured for
    that service.
- **`POST /internal/v1/status/{service}`**: same bearer token, body `StatusReport{revision, ok,
  error_code}`, returns 204.
- `RemoteConfig` Protocol: `snapshot`, `subscribe(cb)`, `start`, `stop`, `refresh`, `report`.
  `StaticRemoteConfig` is the test and fallback implementation (`push()` simulates a new
  revision).

### Spans and outgoing calls (`cb_common/spans.py`, `http.py`, done)
- `SpanRecorder.span(name, *, user_id=None, **attrs)` is an async context manager yielding
  `SpanHandle.set(**attrs)` / `.fail(code)`.
  - Allowed names are `SPAN_NAMES`. Only `ATTR_KEYS` survive `clean_attrs` (scalars,
    strings ≤64 characters).
  - `current_span_id` handles nesting.
  - An exception escaping the block marks the span `error` (code = exception class name) and
    re-raises.
- `add_trace_header` is an httpx request hook. `llm_extras(service, step, user_id)` must be merged
  into **every** LiteLLM request body. Steps: agent `plan` and `answer`; brain `embed_query`,
  `embed_ingest` and `extract`.

### Database (done)
- **Control `0005`:**
  - `control.settings`, `control.config_revision` (single row), `control.service_status`.
  - `control.tool_policies(toolkit, role_id?, department_id?, access read|write)`, unique
    `NULLS NOT DISTINCT`, role and department FKs `ON DELETE RESTRICT`.
  - `control.user_toolkit_access(user_id) → (toolkit, access)`, with access `none`, `read` or
    `write`. It returns only toolkits that have rules; EXECUTE is granted to `agent_service`.
  - `obs.trace_spans`, with scalar-only `attrs` enforced by a CHECK. INSERT for
    `agent_service`, `brain_search` and `brain_worker`; SELECT and DELETE for `control_plane`.
- **Brain `0004`:** `brain.source_document_counts() → (source_id, status, count)`, EXECUTE for
  `control_plane`.
- **`litellm` DB, as `obs_reader`:**
  - `cb_obs.spend_logs`: `request_id, call_type, key_alias, spend, prompt_tokens,
    completion_tokens, total_tokens, started_at, ended_at, request_duration_ms, model,
    model_group, provider, user_id, status, request_tags, trace_id, cache_hit`.
  - `cb_obs.daily_spend`: `day, key_alias, model_group, provider, prompt_tokens,
    completion_tokens, spend, api_requests, successful_requests, failed_requests,
    total_response_time_ms`.
  - `cb_obs.key_budgets`: `key_alias, spend, max_budget, budget_duration, budget_reset_at,
    models, blocked, expires`.
  - `obs_reader` is refused the raw LiteLLM tables (verified).
- Timestamps in `cb_obs` are `timestamp without time zone` in UTC.

### Control plane: auth and users (CA)
**Session endpoints**
- All require the header `X-CB-Client: dashboard` (otherwise 403, the CSRF guard).
- The cookie is `cb_refresh`: httpOnly, `SameSite=Strict`, `Secure` when `dashboard_url` starts
  with https, `Path=settings.session_cookie_path`, `Max-Age` the refresh TTL.
- `POST /auth/session/login` (body `LoginRequest`): the same rules and rate limits as
  `/auth/login`. Returns 200 `SessionOut{access_token, token_type, expires_in, user: UserOut}`
  and sets the cookie. Audit `auth.login` with `{"via": "session"}`.
- `POST /auth/session/refresh`: rotates the cookie token, returns `SessionOut`, and sets a new
  cookie. Missing or invalid gives 401 and clears the cookie. A replayed revoked token revokes
  all of the user's tokens, audits `auth.refresh_reuse_detected` and returns 401. A disabled
  user gets 403.
- `POST /auth/session/logout`: revokes, clears the cookie, returns 204. Audit `auth.logout`.
- Reuse `auth_service.issue_token_pair` and the refresh logic, refactoring shared code into
  `auth_service.py`.

**Google**
- Redirect URI: `{dashboard_url}/api/auth/google/callback`.
- On success the callback sets the session cookie and returns 302 to `{dashboard_url}/`, or to
  `/pending` for a pending user.
- On failure it returns 302 to `{dashboard_url}/login?error=<code>`, with code `domain`,
  `unverified`, `conflict`, `disabled` or `failed`. It no longer returns tokens as JSON.
- The OIDC client id, secret and workspace domain come from
  `config_service.effective_value(...)` (`oidc.*`). `oidc.py` builds or caches the Authlib
  client and rebuilds it when the values change; 503 when not configured.

**Signup: `POST /auth/signup`**
- Body `SignupRequest{email (3..320), password SecretStr (12..1024), name? (≤200)}`.
- 403 `"signup is disabled"` when `signup.password_enabled` is false.
- 422 `"email domain not allowed"` when the domain is not in `signup.allowed_domains` (empty
  means `oidc.workspace_domain`).
- Otherwise **always 202** `{"status": "received"}`. An existing email changes nothing and writes
  no audit.
- A new email creates a `pending` password user (argon2) and audits `auth.signup` with the actor
  being the new user.
- Rate limit 5/hour per IP.

**Users**
- `POST /admin/users/{id}/reject`: pending → disabled, 409 otherwise. Audit `user.reject`.
- `POST /admin/users/{id}/enable`: disabled → active, 409 otherwise. Audit `user.enable`.
- `PUT /admin/users/{id}/password`: body `{password: SecretStr 12..1024}`, password users only
  (409 for Google), revokes refresh tokens. Audit `user.password.set` without the password.
- `GET /admin/users` gains `q` (case-insensitive email or name substring) and keeps `total`.

**Tests:** unit plus integration for every path above, including the cookie attributes, the
CSRF header, rotation, reuse detection, the signup domain, disabled and existing-email cases,
and the redirect codes.

### Control plane: config and policies (CB)
**`config_service.py`**
- Implements the stub's frozen signatures: `effective_value`, `payload_for`, `bump_revision`.
- Adds:
  - `settings_view(session, cipher, settings, group=None) -> SettingsOut`
  - `put_setting(session, cipher, key, value, actor_id) -> SettingView`, which validates through
    the registry, writes to the vault or the table, bumps the revision and audits
    `setting.update` with `{key, secret}`
  - `delete_setting(...)`, which audits `setting.delete`
  - `invalidate_cache()`
- Env fallback for control-plane keys comes from `os.environ` via `config_keys.parse_env`.

**Admin settings API**
- `GET /admin/settings?group=` returns `SettingsOut{revision, items: [SettingView]}`.
- `SettingView{key, group, type, label, help, choices, min, max, secret, services, warning,
  source: "db"|"env"|"default"|"unset", value, is_set, hint, updated_at, updated_by}`.
  - Secrets: `value` is always null; `is_set` and `hint` come from `mask`. The env fallback of
    a secret shows `source="env"` and `is_set=true` with no hint.
- `PUT /admin/settings/{key}` (body `{value}`) returns `SettingView`. Unknown key gives 404,
  invalid gives 422.
- `DELETE /admin/settings/{key}` returns 204, or 404 when nothing is stored.

**Secrets API:** `PUT` and `DELETE /admin/secrets/{name}` with a `config.` prefix return 409
`"managed by /admin/settings"`.

**Internal API** (no user auth)
- The wire protocol above. Tokens are compared with `hmac.compare_digest`.
- `POST status` upserts `control.service_status`.
- Log `config_served` and `config_status` with service and revision only.

**`GET /admin/services`**
- Returns `[ServiceOut{service, current_revision, applied_revision, ok, error_code,
  reported_at, state: "applied"|"pending"|"error"|"never", healthy: bool|null}]` for each polling
  service, plus `brain-api` and `control-plane` for health only.
- `healthy` comes from concurrent GETs with a 2 s timeout:
  - `http://llm-gateway:4000/health/liveliness`
  - `http://channel-gateway:8003/healthz`
  - `http://event-receiver:8080/healthz`
  - `http://agent:8004/healthz`
  - `http://brain-api:8002/healthz`
  - brain workers: `null`
- The URL map is overridable for tests.

**Tool policies**
- `GET /admin/tool-policies` returns `[ToolPolicyOut{id, toolkit, role_id, department_id,
  access, created_by, created_at}]`.
- `POST` with `{toolkit ∈ composio.toolkits choices, role_id?, department_id?, access}` returns
  201. Unknown references give 422; a duplicate gives 409. Audit `tool_policy.create`.
- `DELETE /{policy_id}` returns 204. Audit `tool_policy.delete`.
- Role and department DELETE return 409 `"in use"` when a tool policy references them.

**Levels**
- `POST /admin/levels` with `{name ^[a-z][a-z0-9_]{0,31}$, rank ≥0}` returns 201. Duplicate name
  or rank gives 409. Audit `level.create`.
- `DELETE /admin/levels/{name}`:
  - the 4 seeded levels give 409 `"built-in"`;
  - a level used by a policy, or by a source config (`default_level` or `folder_rules[].level`),
    gives 409 `"in use"`;
  - otherwise 204, audit `level.delete`.

**Sources:** `SourceOut` gains `document_counts: dict[str, int]` from
`brain.source_document_counts()`.

**Tests:** cover all of the above. Integration tests include revision bumps, the
`ETag`/304 response, token scoping (one service's token cannot read another service), secrets
never returned by any GET, and audit rows for the Phase 6 write routes listed in `NOT_DRIVEN`.

### Control plane: observability (CO)
**`obs.start(app, settings)`**
- Creates `app.state.obs_engine` from `obs_database_url`, or leaves it None.
- Starts an hourly task that runs `DELETE FROM obs.trace_spans WHERE started_at < now() -
  make_interval(days => obs_span_retention_days)` on the main engine.
- `stop` cancels the task and disposes the engine. Neither function ever raises.

**Endpoints**
- Every endpoint is admin-only and answers 503 `"usage data is not configured"` when the obs
  engine is None. Date ranges are inclusive days in UTC, with a maximum of 366.
- `GET /admin/usage/summary?days=30` returns `{days, spend, prompt_tokens, completion_tokens,
  requests, failed, by_service: [{key_alias, spend, requests}], by_model: [{model_group, spend,
  requests}]}`.
- `GET /admin/usage/daily?start=&end=&group_by=service|model` returns `[{day, group, spend,
  prompt_tokens, completion_tokens, requests, failed}]`.
- `GET /admin/usage/users?start=&end=&limit=50` returns `[{user_id, email, spend, requests,
  tokens}]`. The data comes from `spend_logs.user_id`, and emails are looked up in
  `control.users` with a second query.
- `GET /admin/usage/budgets` returns `[{key_alias, spend, max_budget, budget_duration,
  budget_reset_at}]`.
- `GET /admin/traces?since=&until=&root=agent.message|agent.callback|ingest.job&user_id=&status=&limit=50&offset=0`
  returns `TracePage{items: [TraceSummary{trace_id, root_span, service, started_at,
  duration_ms, status, user_id, user_email, outcome, span_count}], limit, offset}`.
  - Root means `parent_id IS NULL`.
- `GET /admin/traces/{trace_id}` returns `TraceOut{trace_id, spans: [SpanOut{span_id,
  parent_id, span, service, started_at, duration_ms, status, user_id, attrs}], llm_calls:
  [{request_id, key_alias, model_group, model, started_at, duration_ms, prompt_tokens,
  completion_tokens, spend, status}]}`, or 404.
  - `llm_calls` is empty when the obs engine is None.

**Tests:** unit tests with fake sessions, plus integration (`TEST_OBS_DATABASE_URL`, skipped when
unset).

### Common runtime and channels (S1)
**`cb_common/config_client.py`**
- `HttpRemoteConfig(service, *, base_url, token, env=os.environ, poll_seconds=30, http=None)`
  implements `RemoteConfig`:
  - It sends `If-None-Match`, keeps the last known good snapshot, and on errors keeps the
    previous snapshot (or env).
  - Network and 5xx errors use jittered backoff.
  - After a new revision it runs the subscribers, then reports ok, or `ok=False` with the
    callback's `error_code` attribute (else `apply_failed`).
  - It logs only service, revision and status.
- `build_remote_config(service, env=os.environ) -> RemoteConfig` reads `CONTROL_PLANE_URL`,
  `TOKEN_ENV[service]` and `CONFIG_POLL_SECONDS`. With no token it returns `StaticRemoteConfig`
  (env only) and logs `remote_config_disabled`.
- `ConfigApplyError(error_code)` is the exception callbacks raise to report a specific code.

**`cb_common/span_recorder.py`**
- `SqlSpanRecorder(session_factory, service)` writes one row per span in its own short
  transaction once the span ends.
- It uses `trace_id_var`; with none set, it creates one and sets it for the block.
- Errors are swallowed (`span_write_failed`, exception class only).

**channel-gateway**
- Settings come from `RemoteConfig` (`telegram.*`); env stays as the fallback.
- New mode `off`: no polling and no webhook (calls `delete_webhook` if a token exists).
  Outbound replies are dropped with `telegram_disabled_drop`.
- On a change it stops the runner, rebuilds the client, adapter and runner, and starts again.
  It raises `ConfigApplyError` with:
  - `telegram_token_missing` for polling or webhook without a token;
  - `telegram_unauthorized` when getMe returns 401;
  - `telegram_webhook_url_missing`.
  In each case it falls back to `off`.
- `cli` keeps working in fake mode.

**event-receiver:** a mutable holder (mode and secret) updated by `RemoteConfig`. The Telegram
route reads it on every request; the Drive webhook token stays in env.

### Agent (S2)
- `build_remote_config("agent")`. On a change it rebuilds the answerer, planner and tool gateway
  and swaps them atomically into the handler, so in-flight messages finish on the old ones.
  - `composio.mode=live` without a key raises `ConfigApplyError("composio_key_missing")`, and
    tools stay off.
  - The env-derived `AgentSettings` remain the fallback.
- **Tool policies:**
  - A new store method returns `toolkit_access(user_id) -> dict[str, "none"|"read"|"write"]`
    via `control.user_toolkit_access`.
  - Effective rules:
    - enabled toolkits minus those with `none`;
    - write tools only where the toolkit has no rules or has `write`;
    - read-only toolkits drop write specs from the planner;
    - `/tool` with a write on a read-only toolkit gives `TOOLS_NOT_ALLOWED_TEXT`;
    - Approve re-checks write access at press time, giving `ACTION_UNAVAILABLE_TEXT` (the same
      as other unavailable cases).
- **LLM:** planner and answerer bodies merge `llm_extras("agent", "plan"|"answer", user_id)`.
  Ports gain an optional `user_id`.
- **Spans** (`SqlSpanRecorder(session_factory, "agent")`):
  - `agent.message` is the root, with `outcome`, `cited`, `linked` and `tools_used`;
  - `agent.callback` has `decision` and `outcome`;
  - `llm.plan` has `rounds`; `llm.answer`;
  - `brain.search` has `side=client` and `result_count`; `brain.verify`;
  - `tool.read` and `tool.write` have `tool_slug`, `toolkit` and `outcome`.
- `HttpBrainClient` uses `add_trace_header`.
- The stdlib loggers in `planner.py`, `answer.py` and `graph.py` move to `cb_common.logging`.

### Brain (S3)
- worker and scheduler use `build_remote_config("brain")`.
- The Drive client is built from the snapshot:
  - `drive.mode`;
  - `drive.oauth_token_json`, via `Credentials.from_authorized_user_info`;
  - `drive.service_account_json`, via `from_service_account_info`, with `drive.admin_email`
    as the subject;
  - when no JSON is stored, it falls back to the existing env file paths.
- On a change, drop the cached client. Missing credentials raise `drive_credentials_missing`;
  jobs for Drive sources then fail as misconfigured, as they do today.
- `packages/connectors` gains `*_from_info` credential builders next to the file ones.
- **LLM:** the `GatewayEmbedder` gets a `step` (`embed_ingest` in worker and scheduler,
  `embed_query` in brain-api). `GatewayExtractor` uses `extract`.
- **Spans:**
  - brain-api: `brain.search` (`side=server`, `result_count`, `query_len`) and `brain.verify`;
  - worker: `ingest.job` as the root (`job_type`, `source_id`) and `ingest.document` (`chunks`,
    `mime_type`, `outcome`).
- The brain-api trace middleware already honours the incoming header; keep it.

### LLM gateway (L)
- `render_config.py` stays the entrypoint, stdlib only. It now does the following:
  - Fetches config with `CONTROL_PLANE_URL` and `CONFIG_TOKEN_LLM_GATEWAY` (urllib, 5 s
    timeout). With no token or an unreachable control plane at boot, it uses env as today.
  - Renders the config. Provider keys come from the payload (else env) and are put in the
    **child's environment**; the file keeps `os.environ/...` references.
  - Spawns `litellm` as a child process.
  - Polls every `CONFIG_POLL_SECONDS`. On a new revision it re-renders and restarts the child
    (SIGTERM, wait ≤20 s, then SIGKILL), then reports status.
  - Forwards SIGTERM and SIGINT and exits with the child's code.
- No depends_on on the control plane, because the control plane's readiness check depends on
  the gateway.
- Tests in `services/llm-gateway/tests` with a fake process and a fake urlopen.

### Dashboard (D1, D2)
- Use `api()` from `src/api/client.ts` for every call (paths without `/api`), TanStack Query for
  data, `errorMessage()` for errors, and the classes in `styles.css`.
- No new dependencies. Charts use `recharts` and live in `src/components/charts/**` (D2).
- Every page has tests using `renderAt` and `mockFetch` from `src/test/render.tsx`.
- **D1 (auth):** replaces `src/auth/index.tsx` and keeps its exports:
  - `AuthProvider`: on mount it calls `POST /auth/session/refresh`, then `configureAuth`. It
    keeps the access token in memory only (never localStorage).
  - `login` calls `POST /auth/session/login`; `logout` calls `/auth/session/logout`.
  - `loginWithGoogle` navigates to `/api/auth/google/start`.
  - `RequireAuth`: anonymous users go to `/login`, pending users to `/pending`.
  - `RequireAdmin`: non-admins see a "no access" message; an admin is someone with the `admin`
    role.
  - All session calls send `X-CB-Client: dashboard`.
- **D1 pages:**
  - login (with `?error=` messages), signup (shows "an admin will review"), pending;
  - users: list with status filter, `q` search and pagination; approve, reject, disable,
    enable, roles and departments editors, reset password; detail shows effective access via
    `GET /admin/users/{id}/access`;
  - CRUD for roles, departments, levels, document policies and tool policies.
- **D2 pages:**
  - **LLM:** provider keys (masked, set or replace or clear), models, the "Test" button calling
    `POST /admin/llm/test`, and the embedding warning.
  - **Connectors:** the Drive `drive.*` settings with JSON file upload (read with FileReader and
    sent as the value), the sources list with enable toggle, sync, reconcile and document
    counts, and a create-source form.
  - **Channels:** the `telegram.*` settings.
  - **Services:** the `GET /admin/services` table, refreshed every 10 s.
  - **Usage:** a days selector, summary tiles, a daily spend chart by service or model, the top
    users table and budget bars.
  - **Traces:** a filtered list, and a detail waterfall of spans with LLM calls inline.
  - **Audit:** filters and "load more".
  - A shared `SettingsForm` component (in `src/components/`) renders `SettingView`s by type, and
    the LLM, Connectors and Channels pages all use it.

### Ops and docs (H)
**Compose**
- `dashboard`:
  - built from `apps/dashboard/Dockerfile`: node 24 alpine runs `npm ci && npm run build`, then
    `nginxinc/nginx-unprivileged` (pinned) serves the result;
  - port `3000:8080`, `depends_on` control-plane healthy, healthcheck.
- `obs-init`, a one-shot:
  - postgres image, depends on `llm-gateway` healthy and `db-roles` completed;
  - runs `psql -d litellm -f /obs/litellm_views.sql` as the superuser, with
    `./infra/postgres/obs` mounted read-only.
- control-plane env:
  - `DASHBOARD_URL` and all five `CONFIG_TOKEN_*`;
  - `OBS_DATABASE_URL=postgresql+asyncpg://obs_reader:${OBS_READER_DB_PASSWORD}@postgres:5432/litellm`;
  - `OBS_SPAN_RETENTION_DAYS`, `SIGNUP_PASSWORD_ENABLED`, `SIGNUP_ALLOWED_DOMAINS`.
- Each polling service gets `CONTROL_PLANE_URL`, its own `CONFIG_TOKEN_*` and
  `CONFIG_POLL_SECONDS`: llm-gateway, channel-gateway, event-receiver, agent, and brain-worker
  plus brain-scheduler (both use `CONFIG_TOKEN_BRAIN`).

**`infra/nginx/dashboard.conf`**
- Listens on 8080 and serves the SPA with an `index.html` fallback.
- `location /api/` proxies to `http://control-plane:8000/` with `X-Forwarded-*` headers.
- `location /api/internal/ { return 404; }`.
- Security headers:
  - CSP `default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'`;
  - `X-Content-Type-Options`, `Referrer-Policy: same-origin`.
- Long cache for `/assets/`, no-cache for `index.html`.

**Scripts**
- `scripts/setup.sh` (keys already added) prints the dashboard URL.
- `test_env.sh` adds `TEST_OBS_DATABASE_URL`.
- `docker-compose.test.yml` publishes whatever the new tests need on loopback.

**Make:** `dashboard-dev` (npm run dev) and `test-dashboard` (`npm ci && npm run typecheck &&
npm test`).

**CI:** a `dashboard` job runs setup-node 24, then `npm ci`, typecheck, test and build. The
integration job keeps fake modes.

**Smoke:** the checks in the plan's Verification section, using API calls. The channel-gateway
revision check waits up to 60 s. Every check restores what it changed.

**Docs**
- README: dashboard, URL, first login, the config precedence "dashboard over .env", and what
  hot-reloads.
- `docs/phases.md`: Phase 6 status.
- `docs/third-party-setup.md`:
  - a note that credentials can now be entered in the dashboard;
  - the new Google redirect URI `DASHBOARD_URL/api/auth/google/callback`.

### E2E (X)
`tests/config_e2e/` (integration, skips without `TEST_*`):
- Settings and internal config:
  - an in-process control-plane app saves a setting; the revision bumps; the internal endpoint
    with the agent token returns it;
  - the llm-gateway key is not in the agent's payload;
  - a wrong token gives 401;
  - `ETag` gives 304.
- A secret setting is never in any admin GET (scan all `GET /admin/*` responses for the
  plaintext).
- `HttpRemoteConfig` against the in-process app (`httpx.ASGITransport`) applies a change and
  reports status, and `/admin/services` shows `applied`.
- Spans: `SqlSpanRecorder` as `agent_service` inserts; a nested `attrs` value is rejected by the
  DB; `agent_service` cannot SELECT.
- `obs_reader` cannot read `public."LiteLLM_SpendLogs"` and can read `cb_obs.spend_logs`
  (skipped without `TEST_OBS_DATABASE_URL`).

`tests/agent_e2e/test_tool_policies.py` (using the agent_e2e rig):
- no rules → alice gets github;
- a rule `github` for role `admin` with `write` → alice (member) gets `TOOLS_NOT_ALLOWED_TEXT`;
- a rule for her department with `read` → reads work, writes are refused, and the approve-time
  re-check fails after the rule changes;
- deleting the rules restores access.
