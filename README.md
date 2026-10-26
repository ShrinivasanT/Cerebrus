<div align="center">

# 🧠 Company Brain

**Your company's knowledge, one message away.**

A self-hosted assistant that indexes your company's documents and answers questions in chat,
with sources, using only what the person asking is allowed to open.

[Quick start](#quick-start) · [How it works](#how-it-works) · [Screenshots](#screenshots) · [User portal](#user-portal) · [Development](#development) · [Docs](#docs)

<img src="docs/images/sign-in.jpg" alt="Company Brain sign-in screen" width="820" />

</div>

---

## Why

- **Self-hosted.** One `docker compose up` on your own infrastructure; your documents never leave it.
- **Permission-aware.** Every answer is filtered by the source's own sharing *and* your admin policies, before anything reaches the LLM.
- **Your own context.** Each person can connect their own Google Drive, Gmail and Calendar; GitHub runs through one shared company account.
- **Safe actions.** Anything that changes something (send an email, create an issue) shows the exact action with **Approve** / **Reject** first.
- **Transparent.** Everyone sees their own usage, cost and a step-by-step trace of every answer; admins see the whole organisation.
- **Bring your own LLM keys.** OpenAI, Anthropic or Gemini, routed through one gateway with budgets.
- **Plug and play.** Data sources and chat channels are plug-ins you switch on in the dashboard.

**v1 scope:** Google Drive as the data source and Telegram as the chat channel; Gmail, Google Calendar and GitHub as tools. Slack, Teams and WhatsApp come later as plug-ins.

> **Status: early development.** Phases 1-3 are done. Phase 4 (agent + Telegram bot) works in fake mode, Phases 5 (tools) and 6 (admin dashboard) are in progress, and Phase 7 (user dashboard + onboarding) is built and in review. See [docs/phases.md](docs/phases.md).

---

## Screenshots

<table>
  <tr>
    <td width="50%"><img src="docs/images/onboarding.jpg" alt="Onboarding: link Telegram with a one-time code" /></td>
    <td width="50%"><img src="docs/images/connect-accounts.jpg" alt="Onboarding: connect your own accounts" /></td>
  </tr>
  <tr>
    <td><b>Onboarding, step 1.</b> A newly approved user links Telegram with a one-time code or an <i>Open in Telegram</i> link.</td>
    <td><b>Onboarding, step 2.</b> Connect your own Drive, Gmail and Calendar. Every step is optional.</td>
  </tr>
  <tr>
    <td><img src="docs/images/home.jpg" alt="A user's home page with usage tiles and setup checklist" /></td>
    <td><img src="docs/images/connections.jpg" alt="Connections: chat channels and accounts" /></td>
  </tr>
  <tr>
    <td><b>Home.</b> Your messages, LLM calls, tool calls and cost for 30 days, with a daily graph.</td>
    <td><b>Connections.</b> Link chat apps and manage your own accounts any time.</td>
  </tr>
  <tr>
    <td><img src="docs/images/profile.jpg" alt="Profile: roles, document levels and tool access" /></td>
    <td><img src="docs/images/admin-providers.jpg" alt="Admin: providers and the shared GitHub account" /></td>
  </tr>
  <tr>
    <td><b>Profile.</b> What the brain lets you see: document levels per source and tool access, read-only.</td>
    <td><b>Admin: Connectors.</b> Turn providers on or off, connect the shared GitHub account, allow personal Drives.</td>
  </tr>
  <tr>
    <td><img src="docs/images/admin-users.jpg" alt="Admin: users with their connections" /></td>
    <td><img src="docs/images/trace.jpg" alt="Trace waterfall of an ingestion job" /></td>
  </tr>
  <tr>
    <td><b>Admin: Users.</b> Approve signups, set roles and departments, and see what each person connected.</td>
    <td><b>Traces.</b> A step-by-step waterfall for every chat answer (search, tools, LLM calls with tokens and cost) and every ingestion job; shown here, the demo Drive being indexed.</td>
  </tr>
</table>

The dashboard follows your system's light or dark mode and works down to phone width.

---

## How it works

```
Telegram ──► Event Receiver ──► RabbitMQ ──► Agent Service ──► Company Brain ──► Postgres + pgvector
                                                 │                  ▲
                                                 ▼                  │
Google Drive ──► Event Receiver ──► RabbitMQ ──► Brain workers ─────┘──► MinIO (raw files)
                                                 │
                                    LLM Gateway (LiteLLM) ──► OpenAI / Anthropic / Gemini
```

1. **Ingestion.** When a file changes in Google Drive, the brain workers fetch it along with its permissions and store the raw file. They then chunk it, embed it, and save the chunks with their access rules.
2. **Query.** A user messages the Telegram bot. The Policy Module builds that user's access context, so search only returns chunks the user is allowed to see.
3. **Answer.** The agent reasons over those chunks through the LLM gateway. It checks that every citation is in the allowed set, then replies.

### Access rules

| | Rule |
| --- | --- |
| R1 | Access requires both the source ACL and the admin policy to allow it. |
| R2 | Automation can only tighten access. Widening it needs an explicit admin rule. |
| R3 | Filtering happens before retrieval, so restricted data never enters the LLM context. |
| R4 | User-level tools (Gmail, Calendar) act with the user's own credentials. Org-level tools (GitHub) use one shared account the admin connects; tool policies decide who may use it, the user approves every write, and the audit log records who asked. |
| R5 | The system never reveals that restricted content exists. |

### How access is decided

A chunk is returned only if **both** the Drive ACL and the admin policy allow it (R1). The user's
access context is built by the brain itself from their identity (never supplied by a caller):
their user, every group they belong to (nested), their email domain and `anyone`, plus the
classification levels their roles and departments allow per source type. No matching policy
means no access, and pending or disabled users get nothing.

Two independent layers enforce it (R3), so a bug in one still fails closed:

1. **SQL predicates** in every search, graph and citation query filter on the context.
2. **Row-level security**, driven by transaction-local settings, applies to the read-only
   `brain_search` database role. With no settings it sees zero rows.

Other rules: unlinked or anonymous callers are `anyone` at `public` level, and only if an "everyone"
policy allows it. There is **no admin bypass**: admins see what Drive plus policy allow, like
anyone else. Automation only tightens access (R2), and responses never reveal that hidden
content exists (R5). `make test-access` must pass before any merge.

---

## User portal

The same dashboard serves two kinds of people. **Admins** get the admin console plus a "My view" group. **Everyone else** sees only their own pages, and every API behind them (`/me/*`) takes the user from the login token, never from a parameter, so nobody can ask for someone else's data.

| Page | What it shows |
| --- | --- |
| **Home** | Your messages, LLM calls, tool calls, tokens and cost over 30 days, with a daily graph and a setup checklist |
| **Connections** | Link Telegram (WhatsApp shows "coming soon"), connect or disconnect Google Drive, Gmail and Calendar |
| **My traces** | Each conversation step by step: search, tools and LLM calls, with timings |
| **Profile** | Your roles and departments, the highest document level you can read per source, and your tool access (read-only) |

**Onboarding.** After an admin approves a new account, the first sign-in opens a short wizard: link a chat app, connect your accounts, done. Every step can be skipped and done later from Connections. Admins skip the wizard.

**Two kinds of provider** (`packages/common/src/cb_common/providers.py`; moving one is a one-line change):

| Level | Providers | Whose account |
| --- | --- | --- |
| User | Google Drive, Gmail, Google Calendar | Each person connects their own |
| Org | GitHub | One shared account the admin connects under **Connectors**; tool policies decide who may read or write |

**Your own Google Drive** is indexed into the shared brain. Drive sharing still decides who can find each file, so a colleague the file is shared with finds it too and nobody else does. A file several people connect is stored once. When the last person who can read a file disconnects, it is deleted. Admins switch personal Drives on under **Connectors → Providers**; for real Google accounts, first add `DASHBOARD_URL/api/me/connections/google_drive/callback` as an authorised redirect URI on the OAuth client. In demo mode (`GOOGLE_DRIVE_MODE=fake`) each demo persona gets the files shared with them by name.

**Usage** counts each person's own chat traffic. Embedding a connected Drive is shared work and shows only in the admin's organisation-wide view.

### Try the happy path

1. Sign up at http://localhost:3000/signup with an address on `SIGNUP_ALLOWED_DOMAINS` (default `GOOGLE_WORKSPACE_DOMAIN`).
2. As the admin, approve the user under **Users** and give them the `member` role and a department.
3. Give them a demo file of their own: `make demo-drive ARGS="share slides_q3_roadmap user THEIR_EMAIL"`.
4. Sign in as the new user. The wizard opens: link Telegram, connect Google Drive, finish.
5. Ask the bot *"What is on the Q3 roadmap?"*. The answer cites the file, and **Home** and **My traces** show the message.

With fake chat, tools and answers (`TELEGRAM_MODE=fake`, `COMPOSIO_MODE=fake`, `AGENT_LLM_BACKEND=fake`), `make smoke` runs this whole flow for you, including a check that another user gets a 404 on the trace.

---

## Repository layout

```
.
├── apps/
│   └── dashboard/            # React + Vite dashboard (admin console + user portal), served by nginx
├── services/
│   ├── control-plane/        # Auth, users, roles, policies, secrets vault, audit (REST API) + control migrations
│   ├── event-receiver/       # Public webhook endpoint: verify, dedupe, publish to RabbitMQ (live, port 8080)
│   ├── channel-gateway/      # Runs channel adapters, sends replies (Phase 4, port 8003, internal)
│   ├── agent/                # Answers chat messages with cited search results (Phase 4, port 8004, internal); runs approved tool actions (Phase 5)
│   ├── brain/                # Ingestion worker + scheduler, CLI (Phase 2); permission-aware search (Phase 3)
│   ├── brain-api/            # Internal search API: access context + secure search (Phase 3, port 8002)
│   └── llm-gateway/          # LiteLLM proxy config rendered from env
├── packages/
│   ├── policy/               # Policy Module: access context types (logic in Phase 3)
│   ├── connectors/           # Connector interface + registry; google_drive/ (real and fake Drive clients)
│   ├── channels/             # ChannelAdapter interface + registry (telegram/ in Phase 4)
│   └── common/               # Settings, logging, DB + models, queue client, health
├── infra/
│   ├── postgres/             # init/ (fresh volume), bootstrap/roles.sh (roles + grants), migrations/brain/
│   ├── rabbitmq/             # Queues, dead-letter and retry definitions
│   └── demo/drive/           # Fake "Acme Robotics" Drive corpus for demo mode
├── docs/
│   ├── images/               # README screenshots
│   ├── architecture.html
│   ├── phases.md
│   ├── third-party-setup.md  # Google, LLM, Telegram and Composio setup, step by step
│   └── plans/                # Phase plans (phase-2-ingestion.md, phase-5-tools.md)
├── scripts/
│   ├── setup.sh              # One-shot setup: .env, secrets, start, migrate, smoke test
│   ├── smoke_test.py
│   ├── llm_virtual_key.sh    # Creates the control-plane, brain and agent LiteLLM keys
│   ├── demo_link_code.py     # Prints a bot link code for a demo persona (make link-code)
│   ├── google_oauth_dev.py   # One-time OAuth for your own Drive (make oauth-dev)
│   └── demo_drive.py         # Edit/share/trash files in the fake Drive (make demo-drive)
├── docker-compose.yml
├── docker-compose.test.yml   # Test overlay: AMQP and MinIO on 127.0.0.1 for integration tests
├── Makefile
├── pyproject.toml            # uv workspace root
└── .env.example
```

Python 3.12, managed as one [uv](https://docs.astral.sh/uv/) workspace. Postgres keeps two schemas: `control` (migrations in `services/control-plane/migrations/`) and `brain` (migrations in `infra/postgres/migrations/brain/`), each with its own Alembic history.

---

## Quick start

### Requirements

- Docker and Docker Compose v2
- [uv](https://docs.astral.sh/uv/) (installs Python 3.12 for you) and `openssl`
- An API key from at least one LLM provider (only needed for chat; demo mode ingests without one)
- Optional, to index real files: a Google account (free) for your own Drive, or a Google Workspace admin for production
- Optional, for Drive push notifications: a public HTTPS URL (in development, a tunnel such as ngrok or Cloudflare Tunnel)

### Run

```bash
git clone <repo-url> company-brain
cd company-brain
./scripts/setup.sh
```

`setup.sh` creates `.env` from `.env.example`, generates every random secret that is still empty, checks that an LLM provider key and `DEFAULT_CHAT_MODEL` are set, starts the stack, creates the LiteLLM keys (control plane, brain and agent), runs migrations, creates the demo Drive source and runs the smoke test. It is safe to run again: it never overwrites values you already have. On the first run it stops at the LLM check; add your provider key to `.env` and run it again.

**Demo mode is the default.** With `GOOGLE_DRIVE_MODE=fake` the brain indexes a built-in fictional company Drive, using fake embeddings, so it costs nothing and needs no Google account. Try it:

```bash
make brain-status                                   # 7 documents indexed, 2 skipped
make demo-drive ARGS="edit doc_robot_arm 'New text'"  # simulate a change in Drive
```

To index your own Drive instead, see [docs/third-party-setup.md](docs/third-party-setup.md).

Open the dashboard at http://localhost:3000 (see [Dashboard](#dashboard)). The API is also at http://localhost:8000 (interactive docs at `/docs` when `APP_ENV=development`); scripts can sign in with `POST /auth/login`.

### Dashboard

The dashboard (http://localhost:3000, `DASHBOARD_URL`) is where admins manage the system without editing config files, and where every user manages their own connections (see [User portal](#user-portal)). For admins it covers users and signup approvals, roles, departments, levels and document policies, tool policies, LLM keys and models, Google Drive and Telegram settings, service status, usage and cost, traces and the audit log. nginx serves it and proxies `/api/*` to the control plane, so both share one origin.

**First login.** Sign in with `BOOTSTRAP_ADMIN_EMAIL` and the `BOOTSTRAP_ADMIN_PASSWORD` stored in `.env`. New users can sign up with email and password (limited to `SIGNUP_ALLOWED_DOMAINS`, default `GOOGLE_WORKSPACE_DOMAIN`) or with Google; either way they wait as **pending** until an admin approves them under Users.

**Configuration precedence: dashboard over `.env`.** A setting saved in the dashboard wins; `.env` is only the fallback for a setting that has never been saved (and for what the dashboard does not manage, such as `EMBEDDINGS_BACKEND` and database settings). Secrets such as provider keys, the Telegram bot token and Drive credentials are encrypted in the secrets vault and never shown again, only a "set" flag and the last four characters.

**What hot-reloads.** Each service polls the control plane every `CONFIG_POLL_SECONDS` (30 s) with its own `CONFIG_TOKEN_*`. No restart is needed, and the Services page shows applied, pending or error per service:

| Service | On change |
| --- | --- |
| llm-gateway | re-renders its config and restarts LiteLLM (a few seconds of downtime) |
| channel-gateway | stops and rebuilds the Telegram runner (`off`, `fake`, `polling`, `webhook`) |
| event-receiver | reads the Telegram mode and secret on the next request |
| agent | rebuilds the answerer, planner and tool gateway; tool policies apply to the next message |
| brain-worker, brain-scheduler | drop the cached Drive client; the next job rebuilds it |
| control-plane | reads its own settings (login, signup) from the database |

Usage and cost come from read-only views over LiteLLM's database (`obs-init` creates them; they exclude prompt and response text). Traces come from a small span table that stores ids, timings and counts, never message text; spans are kept `OBS_SPAN_RETENTION_DAYS` days (14).

For dashboard development run `make dashboard-dev` (Vite on :3000, proxying `/api` to :8000) and `make test-dashboard`.

### Configure

Step-by-step instructions for each service are in [docs/third-party-setup.md](docs/third-party-setup.md). The minimum for v1:

| What | Variables |
| --- | --- |
| Infrastructure | `POSTGRES_*`, `MINIO_*`, `RABBITMQ_*` |
| Security | `SECRETS_ENCRYPTION_KEY`, `JWT_SECRET` |
| Login | `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` (Google) |
| LLM | `LITELLM_MASTER_KEY`, at least one provider key, `DEFAULT_CHAT_MODEL`, `EMBEDDING_MODEL` |
| Google Drive | `GOOGLE_DRIVE_MODE` (`fake` by default), `GOOGLE_OAUTH_*` (own Drive) or `GOOGLE_SERVICE_ACCOUNT_FILE`, `GOOGLE_ADMIN_EMAIL`, `GOOGLE_WORKSPACE_DOMAIN` (Workspace), `GOOGLE_DRIVE_WEBHOOK_TOKEN` |
| Ingestion cost | `EMBEDDINGS_BACKEND` (`fake` is free; `gateway` spends money, capped by `BRAIN_LLM_BUDGET_USD`), `ENTITY_EXTRACTION_ENABLED` |
| Access and search | `BRAIN_SEARCH_DB_PASSWORD`, `BRAIN_API_TOKEN`, `BRAIN_API_URL`, `DEMO_PERSONA_PASSWORD` (all generated by setup; demo personas in demo mode only) |
| Telegram bot | `TELEGRAM_MODE` (`fake` by default), `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` (generated), `AGENT_DB_PASSWORD` (generated) |
| Agent cost | `AGENT_LLM_BACKEND` (`fake` answers are extractive and free; `gateway` spends money, capped by `AGENT_LLM_BUDGET_USD`), `AGENT_CHAT_MODEL`, `LITELLM_AGENT_KEY` (generated) |
| Tools (Composio) | `COMPOSIO_MODE` (`fake` by default; `live` acts on real accounts), `COMPOSIO_API_KEY`, `COMPOSIO_TOOLKITS`, `COMPOSIO_CALLBACK_URL`, `TOOL_APPROVAL_TTL_MINUTES` |
| Webhooks | `PUBLIC_BASE_URL` |
| Dashboard | `DASHBOARD_URL`, `CONTROL_PLANE_URL`, `CONFIG_POLL_SECONDS`, `CONFIG_TOKEN_*` and `OBS_READER_DB_PASSWORD` (generated), `OBS_SPAN_RETENTION_DAYS`, `SIGNUP_PASSWORD_ENABLED`, `SIGNUP_ALLOWED_DOMAINS` |
| User portal | `AGENT_INTERNAL_TOKEN` (generated), `DRIVE_USER_CONNECT_ENABLED` |

`scripts/setup.sh` generates the random secrets. Back up `SECRETS_ENCRYPTION_KEY`: if you lose it, you can't decrypt anything stored in the secrets vault.

### Services

| Service | Port | Role |
| --- | --- | --- |
| dashboard | 3000 | Admin console and user portal (nginx), proxies `/api` to the control plane |
| control-plane | 8000 | Auth, users, policies, settings, secrets vault, link codes |
| event-receiver | 8080 | Public webhooks (Drive, Telegram) |
| brain-api | 8002 (internal) | Permission-aware search |
| channel-gateway | 8003 (internal) | Runs the Telegram adapter, sends replies |
| agent | 8004 (internal) | Searches as the linked user and answers with citations |
| brain-worker, brain-scheduler | internal | Ingestion |

Internal services have no host port. Chat travels over two RabbitMQ queues: `inbound_messages` (gateway to agent) and `outbound_replies` (agent to gateway), each with retry queues and a DLQ.

### Use the bot

**Fake mode (default, `TELEGRAM_MODE=fake`).** No Telegram account or token needed. `make chat` plays a Telegram user through the real gateway and agent. Unlinked users are anonymous and only see Public content.

```bash
make link-code WHO=alice@demo.test                   # prints "code: XXXXX-XXXXX"
make chat FROM=1001 MSG="/link XXXXX-XXXXX"          # linked as alice
make chat FROM=1001 MSG="robot arm gripper torque"   # cited answer from the Drive
make chat FROM=1001 MSG="/unlink"
```

`FROM` is any fake Telegram user id. Answers are extractive by default (`AGENT_LLM_BACKEND=fake`): the agent quotes the best search results with their sources and spends nothing. Setting `AGENT_LLM_BACKEND=gateway` writes answers with your real chat model and **spends money** (capped by `AGENT_LLM_BUDGET_USD`).

**Real Telegram.** Create a bot with BotFather, put the token in `TELEGRAM_BOT_TOKEN`, set `TELEGRAM_MODE=polling`, and run `docker compose up -d channel-gateway`. Message the bot directly (it only answers DMs), send `/link CODE` with a code from the control plane (`POST /me/link-codes`), then ask questions. Webhook mode and tunnels are covered in [docs/third-party-setup.md](docs/third-party-setup.md).

For real users the flow is: an admin approves the user, the user signs in, and the onboarding wizard (or **Connections**) shows a one-time code with an **Open in Telegram** button, which sends `/start CODE` to the bot (typing `/link CODE` works too). The answer cites only Drive files the user can open.

### Take actions

A linked, active user can ask the bot to act on their own Gmail and Google Calendar, and on GitHub through the company's shared account (R4). Reads (list emails, events, issues, pull requests) run at once. Every write (send or draft an email, create an event, create an issue) first shows you the exact arguments with **Approve** and **Reject** buttons, and nothing runs until you tap Approve. Unlinked and pending users get no tools.

**Fake mode (default, `COMPOSIO_MODE=fake`).** No Composio account. Accounts "connect" instantly, reads return fictional data, and writes only append a line to a log file in the agent container. Tools are reached through `/tool` (the fake planner never picks one on its own).

```bash
# First, as admin: Connectors → Providers → GitHub → "Connect shared account" (instant in fake mode)
make chat FROM=1001 MSG='/tool GITHUB_LIST_REPOSITORY_ISSUES {"owner":"acme","repo":"demo"}'
make chat FROM=1001 MSG='/connect gmail'           # user-level: connects your own account
make chat FROM=1001 MSG='/tool GITHUB_CREATE_AN_ISSUE {"owner":"acme","repo":"demo","title":"Hi"}'
make approve FROM=1001                               # or: make reject FROM=1001
docker compose exec -T agent cat /var/lib/agent/fake-composio.jsonl
```

Commands: `/tool SLUG {json}`, `/connect <toolkit>`, `/connections`, `/disconnect <toolkit>` (toolkits: `gmail`, `googlecalendar`). GitHub is org-level: an admin connects the shared account under **Connectors → Providers** (instant in fake mode), and `/connect github` only explains that. Users can also connect their accounts from the dashboard's **Connections** page. Real Telegram shows the same buttons in the chat.

**Live mode.** Set `COMPOSIO_MODE=live` and `COMPOSIO_API_KEY` (see [docs/third-party-setup.md](docs/third-party-setup.md)). **This acts on real accounts**: an approved write really sends the email or creates the issue. With `AGENT_LLM_BACKEND=gateway`, the model can also pick tools from plain questions; it can only propose writes, never run them.

**Approval model.** The button is bound to the user and chat that asked, expires after `TOOL_APPROVAL_TTL_MINUTES` (default 10), and works once: the action is marked as executing before it runs, so a double tap or a retry cannot repeat it. Tool results are treated as untrusted text, and the audit log records each propose, approve, reject and execute without arguments.

---

## Adding a plug-in

Every data source and chat channel implements one interface.

| Type | Interface | Lives in | Must provide |
| --- | --- | --- | --- |
| Data source | `Connector` | `packages/connectors/<name>/` | Backfill, change feed, fetch, ACL sync, group sync, optional webhook (reconciliation is a brain job) |
| Chat channel | `ChannelAdapter` | `packages/channels/<name>/` | Receive message, send reply, identify user |

To add one:

1. Implement the interface in a new folder.
2. Register it in that package's registry.
3. Add its credentials to `.env.example` and `docs/third-party-setup.md`.
4. Make sure the access-control tests still pass.

Admins then switch it on in the dashboard.

---

## Development

```bash
make up                  # build and start everything, wait until healthy
make logs s=control-plane
make lint                # ruff + format check + mypy (strict)
make test                # unit tests
make test-integration    # integration tests against the running stack
make test-access         # access-control suite (must pass before any merge)
make test-agent          # agent + Telegram end-to-end suite (fake mode)
make search-as WHO=alice@demo.test Q="robot arm"   # search as a persona or `anonymous`
make link-code WHO=alice@demo.test               # one-time bot link code for a persona
make chat FROM=1001 MSG="robot arm"               # talk to the bot in fake mode
make approve FROM=1001                            # tap Approve on the latest action request (fake mode)
make reject FROM=1001                             # tap Reject instead
make migrate             # control + brain migrations
make smoke               # end-to-end smoke test
make brain-status        # per-source ingestion counts
make demo-ingest         # re-run the backfill of the demo source
make demo-drive ARGS="list"   # edit/share/trash files in the fake Drive
make oauth-dev           # Google OAuth for your own Drive (opens a browser)
make dashboard-dev       # dashboard dev server on :3000 (Node 24)
make test-dashboard      # dashboard typecheck and tests
make down
```

Run `uv run pre-commit install` once to lint on every commit.

**Access-control tests must pass before any merge.** They check that restricted content never comes back from search, never appears in a prompt, and is never cited.

### Default ports

| Service | Port |
| --- | --- |
| Dashboard | 3000 |
| Control Plane API | 8000 |
| Event Receiver | 8080 |
| brain-api | 8002 (internal network only, no host port) |
| channel-gateway | 8003 (internal network only, no host port) |
| agent | 8004 (internal network only, no host port) |
| MinIO console | 9001 |
| RabbitMQ management | 15672 |

---

## Docs

- [Architecture](docs/architecture.html)
- [Build phases](docs/phases.md)
- [Third-party setup](docs/third-party-setup.md)
- [Phase 2 plan: ingestion](docs/plans/phase-2-ingestion.md)
- [Phase 5 plan: tools](docs/plans/phase-5-tools.md)
- [Phase 6 plan: dashboard](docs/plans/phase-6-dashboard.md)
- [Phase 7 plan: user dashboard + onboarding](docs/plans/phase-7-user-dashboard.md)
