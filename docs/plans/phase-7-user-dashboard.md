# Phase 7 — User Dashboard + Onboarding: plan

## Context
Phase 6 gave admins a dashboard at `:3000`. Everything under `/` is behind `RequireAdmin`; an
approved non-admin who signs in gets a "no access" message. A regular user can only reach the
bot, and the one web step they need (a link code) is API-only (`POST /me/link-codes`).
Gmail, Calendar and GitHub are all per-user Composio connections made from the chat (`/connect`).
Google Drive is org-level only (demo, one OAuth account, or a Workspace service account).

**Done when:** a newly approved non-admin goes through onboarding, links Telegram, connects Drive,
Gmail and Calendar, gets an answer that uses their own Drive file and mail, and sees that message
in their usage graph and traces, without seeing any admin page or another user's data.

How the work runs:
1. This file is the brief. Steps run in order **in one session, no subagents**.
2. No commits until you review each step.

## Decisions (agreed 2026-10-26)
| Topic | Decision |
| --- | --- |
| One dashboard | The same app serves both roles. Navigation and routes are filtered by role; admin pages stay behind `RequireAdmin`, and every new user endpoint lives under `/me/*` and takes the user from the token only (never a `user_id` parameter). |
| Admin-only | LLM keys and models, provider enablement and credentials, channels, policies, tool policies, users, services, audit, org-wide usage and traces. |
| User pages | **Home** (usage summary + 30-day graph), **Connections** (channels and providers), **My traces**, **Profile** (role, department, level, allowed toolkits; read-only). |
| Provider levels | **User-level:** Google Drive, Gmail, Google Calendar; each user connects their own account. **Org-level:** GitHub; one shared account the admin connects. The level lives in a code registry (`cb_common/providers.py`), so moving a provider later is a one-line change. |
| Required vs optional | **Always optional.** Every onboarding step can be skipped; with fewer connections the bot simply has less personal context. |
| User Drive | Indexed into the **shared brain**. The existing Drive-ACL filter decides who can find a file, so a colleague it's shared with can find it too. A file connected by several users is **stored once**. |
| GitHub (org-level) | Runs as the shared account. **Tool policies** (role/department → read or write) decide who may use it; the audit log records which user asked; writes still need that user's own Approve. |
| Usage for users | Per day: messages, LLM calls, tool calls, tokens and **$ cost**, with a 30-day graph. Covers the user's own chat traffic. Ingestion (embedding their Drive) is shared work and stays in the admin's org view. |
| WhatsApp | **Design only.** Link codes, the Connections page and onboarding take a channel list; WhatsApp shows as "coming soon". Built later as a second `ChannelAdapter`. |

## Architecture
```
Browser ─► dashboard (:3000)
             ├─ admin view: existing pages
             └─ user view: /home /connections /my-traces /profile /welcome
                  │ /api/me/*
                  ▼
           control-plane ──► control: users.onboarded_at, user_drive_connections, vault (drive tokens)
             │   │        └─► cb_obs.spend_logs (WHERE user_id = me) + obs.trace_spans (WHERE user_id = me)
             │   └─ Google OAuth web flow (drive.readonly) ─► vault  user.<id>.drive_token
             └─ /internal/v1/tools/*  ─►  agent (owns Composio)
                                            ├─ user session  (entity = user id): gmail, googlecalendar
                                            └─ org session   (entity = "org"):   github
brain-scheduler ─ per connected user: Drive changes feed ─► jobs on the shared "User Drives" source
brain-worker    ─ fetch with any working fetcher's token (GET /internal/v1/drive-credentials/{user})
```

## Step 0 — contracts
- **Control migration `0006_user_portal.py`:**
  - `control.users.onboarded_at timestamptz null`.
  - `control.user_drive_connections(user_id PK, google_email, status connected|error|revoked,
    last_error, connected_at, updated_at)`. The token itself is a vault secret
    `user.<user_id>.drive_token`.
- **Brain migration `0005_user_drives.py`:**
  - A seeded source of type `google_drive_users` ("User Drives").
  - `brain.document_fetchers(document_id, user_id, PK both)`: which connected users can read a
    document; used to pick credentials and to delete a document when nobody can fetch it.
  - `brain.user_drive_cursors(user_id PK, page_token, updated_at)`.
- **`cb_common`:**
  - `providers.py`: registry `{id, label, level user|org, kind drive|composio, toolkit}` for
    `google_drive`, `gmail`, `googlecalendar` (user) and `github` (org). `channels.py`: `telegram`
    (available), `whatsapp` (coming soon).
  - `config_keys.py`: `providers.enabled` (list, default all), `drive.user_connect_enabled`
    (bool, default false).
- **Control-plane wiring:** stub routers `me_usage`, `me_traces`, `me_access`, `me_connections`,
  `onboarding`; route-guard tests list each `/me/*` route as "any active user" and assert every
  `/admin/*` route still returns 403 for a non-admin.
- **Env:** `AGENT_INTERNAL_TOKEN` (generated by `setup.sh`). The Drive OAuth web flow reuses the
  OIDC client; register the extra redirect URI
  `DASHBOARD_URL/api/me/connections/google_drive/callback`.

## Step 1 — user view and read-only pages
- **API:**
  - `GET /me/usage/summary?days=30` and `GET /me/usage/daily?from&to`: per day messages
    (`agent.message` spans), tool calls (`tool.read` + `tool.write` spans), LLM calls, prompt and
    completion tokens and cost (`cb_obs.spend_logs`), all filtered to the caller.
  - `GET /me/traces` and `GET /me/traces/{trace_id}`: the existing trace queries with a forced
    `user_id = me`; a trace of another user returns 404, not 403.
  - `GET /me/access`: role, department, level and `control.user_toolkit_access(me)`.
- **Dashboard:**
  - `Shell` takes the role: admins see today's nav plus a "My view" group; users see Home,
    Connections, My traces, Profile. `/` redirects admins to `/users` and users to `/home`.
  - `RequireActive` guard for user pages (pending → `/pending`).
  - **Home:** four stat tiles (messages, LLM calls, tool calls, cost for 30 days) and one recharts
    graph: daily stacked bars for messages / LLM calls / tool calls, with cost as a line on a
    second axis. Empty state points to Connections.
  - **My traces:** reuses the trace list and waterfall components with the `/me` endpoints.
  - **Profile:** read-only access summary.

## Step 2 — channel linking from the web
- Connections page, "Chat channels" card: **Link Telegram** calls `POST /me/link-codes`, shows
  the code, its expiry and a `https://t.me/<bot>?start=<CODE>` button. The bot username comes
  from Telegram `getMe`, cached by the channel-gateway and served via `GET /me/channels`.
- channel-gateway: `/start <CODE>` behaves like `/link <CODE>`.
- `GET /me/channels` lists each channel with `available` and `linked`; **Unlink** calls a new
  `DELETE /me/identities/{channel}`. WhatsApp renders as "coming soon".
- `LinkCodeCreate.channel` becomes the `channels.py` list (only available channels accepted).

## Step 3 — Gmail and Calendar (user-level) and GitHub (org-level)
- **Agent internal API** (port 8004, bearer `AGENT_INTERNAL_TOKEN`):
  `GET /internal/v1/tools/{user_id}/connections`, `POST …/connect/{toolkit}` (returns the
  Composio redirect URL), `DELETE …/connections/{toolkit}`, plus the same under `org` for
  org-level toolkits. Wraps the existing `connect`, `connections`, `disconnect` methods.
- **Control plane:** `GET /me/connections` (Drive from its own table, Composio via the agent),
  `POST /me/connections/{provider}/connect`, `DELETE /me/connections/{provider}`; only user-level,
  enabled providers. Admin: `GET/POST/DELETE /admin/org-connections/{provider}` for org-level.
- **Agent:** split the Composio session in two. User-level toolkits use the user's session;
  org-level toolkits use one org session (entity `org`). Tool policies still filter per user.
  Audit and spans record the requesting user for org calls.
- **Planner context:** the system prompt lists the providers the user has connected, so the model
  knows it can look at their mail or calendar.
- `COMPOSIO_CALLBACK_URL` defaults to `DASHBOARD_URL/connections?connected=<toolkit>`.
- Fake mode keeps working: connect is instant, data is fictional.

## Step 4 — per-user Google Drive
- **Connect:** `POST /me/connections/google_drive/connect` starts a Google OAuth **web** flow
  (scope `drive.readonly`, `access_type=offline`, `prompt=consent`, state bound to the session).
  The callback stores the refresh token in the vault, upserts `user_drive_connections` and
  enqueues a backfill for that user. Off unless `drive.user_connect_enabled`.
- **Credentials to workers:** `GET /internal/v1/drive-credentials/{user_id}` (brain config token)
  returns the decrypted token; workers keep it in memory only.
- **Scheduler:** for each connected user, poll their Drive changes feed with their cursor and
  enqueue document jobs on the shared "User Drives" source, recording the user as a fetcher.
  Reconcile per user every `RECONCILE_INTERVAL_HOURS`.
- **Worker:** documents keep `UNIQUE(source_id, external_id)`, so a shared file is fetched,
  chunked and embedded once. Fetch tries fetchers in turn; a 401/403 marks that connection
  `error`. ACLs come from the Drive permissions exactly as today.
- **Disconnect:** revoke at Google, delete the vault secret and cursor, remove the user's fetcher
  rows; documents with no fetchers left go through the existing delete path.
- **Fake mode:** `GOOGLE_DRIVE_MODE=fake` gives each connecting demo persona a slice of the demo
  corpus, so the whole flow runs offline.

## Step 5 — onboarding
- After approval, an active user with `onboarded_at IS NULL` is sent to `/welcome`:
  1. Link a chat channel (the Step 2 card).
  2. Connect providers: one card per enabled user-level provider, each with Connect and Skip.
  3. Done: summary of what is connected, link to Home.
- `POST /me/onboarding/complete` sets `onboarded_at`. Every step can be skipped and later done from
  Connections. Admins skip the wizard.

## Step 6 — admin additions
- Users page: per-user connections column (channels linked, providers connected) and a link to
  that user's usage.
- Connectors page: a "Providers" card to enable/disable each provider, the org GitHub connection,
  and the `drive.user_connect_enabled` switch with the redirect URI to register.

## Verification
- `make lint test test-access test-agent test-integration smoke test-dashboard` all green.
- **Access suite additions:**
  - a file from alice's connected Drive shared only with alice never reaches bob's search;
  - a file shared with both is stored once and found by both;
  - after alice disconnects, a file only she could fetch is deleted.
- **Isolation tests:** bob gets 404 on alice's trace, sees only his own usage, and gets 403 on
  every `/admin/*` route; no `/me/*` route accepts a `user_id`.
- **Secrets:** Drive tokens never appear in any API response or log.
- **Smoke (fake modes):** sign up a user → approve → log in → `/welcome` → link via code → connect
  Drive, Gmail, Calendar → `make chat` a question → the answer cites the user's Drive file →
  `/me/usage/daily` shows 1 message and `/me/traces` shows the trace.
- **Manual:** walk both views in the browser pane: admin and a regular user.

## Risks
- **Google restricted scopes.** `drive.readonly` and Gmail are restricted. An External OAuth app
  in Testing is limited to 100 test users and 7-day refresh tokens; production needs Google
  verification, or an Internal app on a Workspace domain (no review).
- **Org Drive and user Drives together.** If a Workspace service-account source also indexes a
  file, it is stored once per source. Search collapses results by Drive file id; storage
  duplication is accepted for now.
- **Shared GitHub identity.** Actions appear on GitHub as the shared account. Our audit log is the
  only record of which user asked.
- **Cost attribution.** Users see only their chat cost; embedding their Drive is shared cost.
