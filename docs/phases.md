# Company Brain — Build Phases

Build in this order. Each phase depends on the one before it.

**v1 scope:** Google Drive is the only data source and Telegram is the only chat channel. Gmail, Google Calendar and GitHub are tools. Every other source and channel (WhatsApp first) plugs in later through the same interfaces.

## Phase 1 — Foundation
Set up the base everything else runs on.
- `docker-compose.yml` with Postgres 18 (pgvector), MinIO, RabbitMQ
- Postgres schemas and tables: users, roles, chunks, ACLs, entities and edges
- LLM Gateway (LiteLLM) with admin-configured API keys
- Control Plane API: login (Google SSO), users, roles, departments, secrets storage
- Plug-in interfaces:
  - `Connector` (backfill, events, ACL sync)
  - `ChannelAdapter` (receive, reply, identify user)
  - Each plug-in is turned on by config alone, with no code changes elsewhere.

**Done when:** `docker compose up` starts everything, and a test LLM call works through the gateway.

## Phase 2 — Ingestion (Google Drive)
**Status: done.** Plan: [plans/phase-2-ingestion.md](plans/phase-2-ingestion.md).

Get company data into the brain.
- Event Receiver (webhooks, signature check, dedupe → RabbitMQ)
- Brain workers:
  - fetch file + ACL, save to MinIO
  - parse, chunk, embed, store in Postgres
  - extract entities and relations into the graph tables
- Google Drive connector, built as the first `Connector`
- Scheduled sync for missed changes, deletes and permission updates

**Done when:** Drive documents are searchable, each with its ACL and level.

## Phase 3 — Access Control + Search
**Status: in progress.** Plan: [plans/phase-3-access-search.md](plans/phase-3-access-search.md).

Make sure users only see what they're allowed to.
- Policy Module: builds each user's access context
- Search that combines vector search and full-text search, filtered in SQL by source ACL + admin policy
- Entities and edges carry the ACL of the chunks they came from
- Tests that prove restricted content never comes back

**Done when:** a user can never retrieve a document they can't open in Drive.

## Phase 4 — Agent + Telegram Bot
**Status: done in fake mode** (real Telegram polling works; webhook mode needs a public tunnel). Plan: [plans/phase-4-agent-telegram.md](plans/phase-4-agent-telegram.md).

Let users ask questions in Telegram.
- Channel Gateway with Telegram adapter, built as the first `ChannelAdapter`
  - Direct messages only
  - Replies are sent as replies to the user's message
- Account linking:
  - The user signs in with Google, gets a one-time code, and sends it to the bot.
  - Unlinked users get Public answers only.
- Agent Service (LangGraph): search the brain, answer with citations
- Citation check before every reply

**Done when:** a linked user asks the bot in Telegram and gets a correct, cited answer from Drive.

## Phase 5 — Tools (Composio)
**Status: in progress.** Plan: [plans/phase-5-tools.md](plans/phase-5-tools.md). Fake mode (`COMPOSIO_MODE=fake`, `make approve`) works end to end; live mode needs a Composio API key.

Let the agent take actions for the user.
- Toolkits: Gmail, Google Calendar and GitHub, using the user's own accounts
- One Composio session per user; the agent executes tools itself after approval (not MCP)
- Every linked, active user may use every enabled toolkit; a hard-coded list marks each tool read or write (admin policy filters come in Phase 6)
- Approval step before any write action (Telegram inline Approve / Reject buttons)

**Done when:** a user can run a tool action with their own account after approving it.

## Phase 6 — Dashboard
**Status: in progress.** Plans: [plans/phase-6-dashboard.md](plans/phase-6-dashboard.md), [plans/phase-6-execution.md](plans/phase-6-execution.md).

Give admins control and visibility.
- Signup with admin approval
- Admin settings: roles, departments, levels, policies, API keys
- Turn connectors and channels on or off, and enter their credentials
- Usage, cost and trace views

**Done when:** an admin can set up users, policies, connectors and channels without touching config files.

## Phase 7 — User Dashboard + Onboarding
**Status: in progress (built, in review).** Plan: [plans/phase-7-user-dashboard.md](plans/phase-7-user-dashboard.md). Fake modes work end to end (`make smoke` covers signup → onboarding → cited answer → own usage and traces); live Drive needs the extra OAuth redirect URI registered, live Gmail/Calendar/GitHub a Composio key.

Give every user their own view of the same dashboard, and a guided way to connect their accounts.
- One dashboard, two views: admins keep everything; a regular user sees only their own data (home with usage graph, connections, traces, profile). LLM keys, providers and policies stay admin-only.
- Onboarding after approval: link a chat channel (Telegram; WhatsApp is designed for but built later), then connect each provider the admin enabled. Every step can be skipped.
- Two kinds of provider:
  - **User-level** (personal context, the user's own account): Google Drive, Gmail, Google Calendar.
  - **Org-level** (one shared account the admin connects): GitHub. Tool policies decide who may read or write.
- A user's own Drive is indexed into the shared brain; the Drive ACL decides who can find each file, and a file shared by several users is stored once.
- Users see their own messages, LLM calls, tool calls, tokens and cost per day, with a 30-day graph.

**Done when:** a newly approved non-admin goes through onboarding, links Telegram, connects Drive, Gmail and Calendar, gets an answer that uses their own Drive file and mail, and sees that message in their usage graph and traces, without seeing any admin page or another user's data.

## Phase 8 — Launch
Finish and ship.
- Security review, backups, setup script, docs
- Pilot with one team, fix issues, release

**Done when:** the pilot team signs off.

## Later — More Plug-ins
Added after launch through the same interfaces:
- Connectors: Slack, GitHub
- Channels: WhatsApp (designed in Phase 7), Slack, Teams
