# Company Brain

A self-hosted company brain. It indexes your company's documents and answers questions in chat, citing its sources. It only uses content the person asking is allowed to open.

- **Self-hosted:** runs with one `docker compose up` on your own infrastructure
- **Permission-aware:** every answer is filtered by the source's own permissions and your admin policies, before anything reaches the LLM
- **Bring your own LLM keys:** OpenAI, Anthropic or Gemini, routed through one gateway
- **Plug and play:** data sources and chat channels are plug-ins that you switch on through config

**v1 scope:** Google Drive as the data source and Telegram as the chat channel. Slack, GitHub and Teams come later as plug-ins.

> Status: early development. See [docs/phases.md](docs/phases.md) for the build plan.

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
| R4 | Tools act with the user's own OAuth credentials, never a shared account. |
| R5 | The system never reveals that restricted content exists. |

---

## Repository layout

```
.
├── apps/
│   └── dashboard/            # React + Vite admin dashboard
├── services/
│   ├── control-plane/        # Auth, users, roles, policies, secrets vault (REST API)
│   ├── event-receiver/       # Public webhook endpoint: verify, dedupe, publish to RabbitMQ
│   ├── channel-gateway/      # Runs channel adapters, sends replies
│   ├── agent/                # LangGraph agent, MCP client for Composio tools
│   ├── brain/                # Search API + ingestion workers
│   └── llm-gateway/          # LiteLLM config
├── packages/
│   ├── policy/               # Policy Module: builds access context (a library, not a service)
│   ├── connectors/           # Connector interface + google_drive/
│   ├── channels/             # ChannelAdapter interface + telegram/
│   └── common/               # Config, logging, queue client, DB models
├── infra/
│   ├── postgres/             # Init scripts and migrations
│   └── rabbitmq/             # Queue definitions
├── docs/
│   ├── architecture.md
│   ├── phases.md
│   └── third-party-setup.md
├── scripts/
│   └── setup.sh
├── docker-compose.yml
└── .env.example
```

---

## Quick start

### Requirements

- Docker and Docker Compose v2
- An API key from at least one LLM provider
- A Google Workspace admin, to approve Drive access
- A public HTTPS URL for webhooks (in development, use a tunnel such as ngrok or Cloudflare Tunnel)

### Run

```bash
git clone <repo-url> company-brain
cd company-brain
cp .env.example .env        # fill in the values, see below
docker compose up -d
```

Open the dashboard at http://localhost:3000 and sign in with `BOOTSTRAP_ADMIN_EMAIL` and `BOOTSTRAP_ADMIN_PASSWORD`.

### Configure

Step-by-step instructions for each service are in [docs/third-party-setup.md](docs/third-party-setup.md). The minimum for v1:

| What | Variables |
| --- | --- |
| Infrastructure | `POSTGRES_*`, `MINIO_*`, `RABBITMQ_*` |
| Security | `SECRETS_ENCRYPTION_KEY`, `JWT_SECRET` |
| Login | `OIDC_ISSUER`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` (Google) |
| LLM | `LITELLM_MASTER_KEY`, at least one provider key, `DEFAULT_CHAT_MODEL`, `EMBEDDING_MODEL` |
| Google Drive | `GOOGLE_SERVICE_ACCOUNT_FILE`, `GOOGLE_ADMIN_EMAIL`, `GOOGLE_WORKSPACE_DOMAIN`, `GOOGLE_DRIVE_WEBHOOK_TOKEN` |
| Telegram | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` |
| Webhooks | `PUBLIC_BASE_URL` |

Generate random secrets with `openssl rand -base64 32`. Back up `SECRETS_ENCRYPTION_KEY`: if you lose it, you can't decrypt anything stored in the secrets vault.

### Use

1. An admin approves the user in the dashboard.
2. The user signs in with Google, copies their one-time link code, and sends it to the Telegram bot.
3. The user asks the bot a question. The answer cites only Drive files the user can open.

---

## Adding a plug-in

Every data source and chat channel implements one interface.

| Type | Interface | Lives in | Must provide |
| --- | --- | --- | --- |
| Data source | `Connector` | `packages/connectors/<name>/` | Backfill, change events, ACL sync, reconciliation |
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
docker compose up -d postgres minio rabbitmq       # start infrastructure only
docker compose logs -f agent brain                 # follow service logs
docker compose run --rm brain pytest               # run a service's tests
```

**Access-control tests must pass before any merge.** They check that restricted content never comes back from search, never appears in a prompt, and is never cited.

### Default ports

| Service | Port |
| --- | --- |
| Dashboard | 3000 |
| Control Plane API | 8000 |
| Event Receiver | 8080 |
| MinIO console | 9001 |
| RabbitMQ management | 15672 |

---

## Docs

- [Architecture](docs/architecture.md)
- [Build phases](docs/phases.md)
- [Third-party setup](docs/third-party-setup.md)
