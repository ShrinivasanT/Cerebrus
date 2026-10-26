# Phase 4 — Agent + Telegram Bot: implementation plan

## Context
Phases 1–3 are done (uncommitted) and running in demo mode. The brain indexes the demo Drive. The
internal `brain-api` (port 8002, Bearer `BRAIN_API_TOKEN`) returns permission-filtered chunks
(`/v1/search`), verifies citations (`/v1/citations/verify`) and builds the AccessContext itself
from a `user_id`, or null for anonymous.

Several pieces are still stubs or missing:
- `packages/channels` holds only the `ChannelAdapter` / `InboundMessage` interface plus a
  `FakeChannel`.
- There is no agent service, no channel gateway, no link codes and no chat queues.
- `control.identities(provider, external_id → user_id)` exists but nothing uses it.
- The LiteLLM `chat-default` / `chat-fallback` aliases exist, but no key is scoped to them.

Phase 4 lets users ask questions in Telegram DMs and get cited answers from the documents they're
allowed to see. Done when a linked user asks the bot and gets a correct, cited answer from Drive.

The work happens in two steps, like Phase 3:
1. On approval, write `docs/plans/phase-4-agent-telegram.md` (brief) and
   `docs/plans/phase-4-execution.md` (frozen contracts, tracks, ownership).
2. Execute in waves with parallel Sonnet subagents.

## Decisions (agreed)
| Topic | Decision |
| --- | --- |
| Telegram transport | `TELEGRAM_MODE=fake` (default), `polling` (bot token only, no public URL) or `webhook` (through event-receiver). Tests use fakes and `httpx.MockTransport`, and **never call Telegram**. |
| Answer LLM | `AGENT_LLM_BACKEND=fake` (default). It is a deterministic extractive answerer that quotes the top chunks with `[n]` markers. `gateway` uses `chat-default` through LiteLLM with a new capped key, `LITELLM_AGENT_KEY` (`AGENT_LLM_BUDGET_USD`, default 1.0/30d). There is one opt-in live test (`LIVE_LLM=1`). |
| Linking | Any signed-in user (password or Google; pending or active, not disabled) can create a one-time code. They send `/link CODE` to the bot. Unlinked users are anonymous, so they get Public only. |
| Memory | The last N turns per (chat, user) are kept in Postgres with a TTL. Retrieval always re-runs under current permissions, and past answers are dropped from history if their citations no longer verify. |
| Scope | Text DMs only (`chat.type == "private"`). Group chats, edits, media and inline queries are ignored. Replies are sent as replies to the user's message. |
| Spend and secrets | No real LLM or Telegram calls in tests or scripts. Never log the bot token, link codes, message text or answer text. |

## Architecture
```
Telegram ─(polling)─► channel-gateway ─┐                       ┌─► brain-api (search, verify)
Telegram ─(webhook)─► event-receiver ──┴► [inbound_messages] ─► agent ─► LiteLLM chat-default (opt-in)
channel-gateway ◄────────────── [outbound_replies] ◄───────────┘   └─► Postgres (identities, memory)
```
- **channel-gateway** stays stateless and has no DB. It runs the Telegram adapter: it polls, or
  calls setWebhook, normalises updates, publishes inbound messages, and consumes outbound replies
  to call `sendMessage`.
- **agent** resolves the sender's identity, which deliberately moves user resolution out of the
  gateway (the architecture doc puts it there). That keeps the gateway DB-free, and the agent
  already owns the access decision.

## Design

### 1. Contracts (wave 0)
- **`packages/common/src/cb_common/chat.py`:**
  - `InboundChatMessage{channel, external_user_id, conversation_ref, message_id, text,
    received_at, dedupe_key, display_name?}`
  - `OutboundReply{channel, conversation_ref, reply_to, text, kind:"answer"|"system"}`
  - The queue constants `INBOUND_MESSAGES` and `OUTBOUND_REPLIES`, plus envelope and parse
    helpers that mirror `cb_common/jobs.py`.
- **`infra/rabbitmq/definitions.json`:** add `inbound_messages` and `outbound_replies`, each with
  the retry 1–3 and DLQ set, using the same pattern as `ingestion_jobs`.
- **`cb_channels/telegram/` skeleton:**
  - A `TelegramClient` Protocol with `get_me`, `get_updates(offset, timeout)`,
    `send_message(chat_id, text, reply_to)`, `send_chat_action`, `set_webhook`, `delete_webhook`.
  - `TelegramAdapter(ChannelAdapter)` signatures.
  - `TelegramApiError(status, retry_after, description)`. It never carries a URL.
- **Agent interfaces (`services/agent/src/agent/ports.py`):**
  - `BrainClient` (`search`, `verify`)
  - `Answerer` (`answer(question, history, chunks) -> Draft{text, cited_indices}`)
  - `IdentityStore` (`resolve`, `redeem`, `unlink`)
  - `MemoryStore` (`load`, `append`, `clear`)
  - The `AgentState` TypedDict for LangGraph.
- **New service skeletons:** `services/agent` (package `agent`, depends on `langgraph`, `httpx`,
  `cb_common`, `cb_channels`) and `services/channel-gateway` (package `channel_gateway`).
  Update the root `pyproject.toml` members, sources, mypy paths and testpaths, then run `uv lock`.
  LangGraph is the **only new runtime dependency**. LLM calls use plain httpx to
  `/chat/completions`, as the brain already does, so no langchain-openai.

### 2. Database (wave 0, me; security-critical)
- **`roles.sh`:** add a login role `agent_service` (`AGENT_DB_PASSWORD`, generated).
- **Control migration `0003_channels.py`.** New table `control.link_codes`:
  - columns: `id, user_id, channel, code_hash (sha256, unique), expires_at, used_at, created_at`;
  - an index on `user_id`;
  - a 10-minute TTL;
  - at most 5 live codes per user, enforced in the API.

  New schema `agent`:
  - `conversation_turns(id, channel, conversation_ref, user_id NULL, role, text, cited_chunk_ids
    uuid[], created_at)`;
  - `processed_messages(dedupe_key PK, created_at)`;
  - `link_attempts(channel, external_user_id, attempted_at)`, used to rate-limit `/link`
    brute force at 5 failures per 15 minutes.

  SECURITY DEFINER functions (`SET search_path = pg_catalog, control`, owned by `cb_migrator`):
  - `control.redeem_link_code(code_hash, channel, external_id) → (status, user_id)`. In one
    statement it locks a valid unused unexpired code, marks it used, inserts the identity and
    writes the audit `identity.link` with actor = user. The status is one of
    `ok | invalid | already_linked | disabled`.
  - `control.unlink_identity(channel, external_id) → bool`, audited as `identity.unlink`.

  `agent_service` grants:
  - USAGE on `control` and `agent`;
  - `SELECT (id, email, status) ON control.users`;
  - SELECT on `control.identities`;
  - EXECUTE on the two functions only;
  - SELECT, INSERT and DELETE on the `agent.*` tables.

  It gets no brain access (it goes through brain-api) and no direct writes to link_codes or
  identities.
- **ORM models:** `LinkCode` in `cb_common/models/control.py`; a new `cb_common/models/agent.py`.

### 3. Telegram adapter (`packages/channels/src/cb_channels/telegram/`)
- **`parse_incoming(update)`:**
  - It accepts only `message` updates from private chats that carry text. Anything else raises
    `IgnoreUpdate`.
  - `external_user_id = str(from.id)`, `conversation_ref = str(chat.id)`,
    `dedupe_key = f"telegram:{update_id}"`, and the text is capped at 4000 characters.
- **`HttpTelegramClient`** (httpx):
  - A 35 s timeout for long-polling.
  - It maps 429 to `retry_after`, and 403 (blocked by the user) to a non-retryable error.
  - It **redacts the token**: it catches httpx errors and re-raises without the URL.
- **`send_reply`:**
  - Plain text (no parse_mode, which avoids markup injection) with link previews off.
  - `reply_parameters{message_id, allow_sending_without_reply: true}`.
  - Text over 4096 characters is split on paragraph boundaries.
- **`FakeTelegramClient`:** an in-memory or file-backed outbox (JSONL) plus an inbox, used by
  demo mode and tests.
- **`verify_webhook(headers)`:** compares `X-Telegram-Bot-Api-Secret-Token` with
  `hmac.compare_digest`.

### 4. channel-gateway service (`services/channel-gateway/`, internal port 8003)
- **polling:**
  - `deleteWebhook` at startup.
  - A `getUpdates` loop. For each update it parses, publishes to `inbound_messages` and calls
    `sendChatAction typing`. It advances the offset only after the publish succeeds, so delivery
    is at-least-once.
- **webhook:** `setWebhook(EVENT_RECEIVER_PUBLIC_URL + /webhooks/telegram, secret_token)` at
  startup. No polling.
- **fake:** no polling. A `FakeTelegramClient` writes sent messages to
  `/var/lib/channel-gateway/fake-telegram-outbox.jsonl` (volume).
- **Outbound consumer** on `outbound_replies`:
  - It calls `send_reply`.
  - On 429 it retries through the retry queue. On 403 it drops the message and logs
    `user_blocked`.
- **CLI** `python -m channel_gateway.cli say --from 1001 [--name Alice] "text"`, fake mode only:
  1. It builds a fake Telegram update and runs it through the same `parse_incoming`.
  2. It publishes the result.
  3. It waits up to 30 s for the matching reply in the outbox and prints it.
- **Health:** `/healthz` checks the queue. It never calls Telegram.
- Single replica.

### 5. event-receiver: `POST /webhooks/telegram`
- It verifies the secret header; anything else gets 401.
- It dedupes on `update_id` through `webhook_receipts`.
- It parses with `TelegramAdapter` and publishes to `inbound_messages`. Ignored updates get 200
  with no publish.
- A rate limit is already in place.

### 6. Agent service (`services/agent/`, internal port 8004)
**The consumer** on `inbound_messages`:
1. Skip the message if its dedupe key is already processed.
2. Apply a rate limit of 20 messages per minute per external user, in memory.
3. Resolve the identity with `IdentityStore.resolve(channel, external_id)`, which returns
   `user_id`, `email` and `status`, or None.
4. Handle commands, or run the graph.
5. Publish an `OutboundReply`.
6. Record the dedupe key and the turns, then commit and ack.

**Commands:**

| Command | Behaviour |
| --- | --- |
| `/start`, `/help` | Show usage and how to link. |
| `/link CODE` | Hash the code, then `redeem`. Too many failures gives a cool-down message. Every failure gives the same "invalid or expired code" reply. On success, clear memory. |
| `/unlink` | Unlink the account and clear memory. |
| `/whoami` | Show "linked as alice@… (active)" or "not linked: public answers only". |
| `/reset` | Clear memory. |

A pending or disabled linked user gets a status message and no search.

**LangGraph `StateGraph`:**
- `load_history`: keeps the last 6 turns within a 24 h TTL, keyed by (conversation_ref,
  user_id). It re-verifies past assistant turns' `cited_chunk_ids` through brain-api and drops
  turns that no longer verify.
- `retrieve`: calls brain-api `/v1/search` with `user_id`. Unlinked users send null. Up to 8
  chunks.
- `answer`: uses the `Answerer`. If retrieval returns nothing, it short-circuits to the standard
  reply "I couldn't find that in documents you can access." That reply is identical for "nothing
  exists" and "forbidden" (R5).
- `check_citations`. **Every reply passes through this step:**
  - parse the `[n]` markers and map them to this turn's retrieved chunk ids only;
  - call `/v1/citations/verify`;
  - remove markers that are unknown, unretrieved or unverified;
  - if no verified citation remains, return the standard not-found reply.
- `format`: renumbers the markers 1..k and appends a "Sources:" list (title + Drive url) built
  **only from verified chunks**. Telegram-safe plain text, capped at 4096 characters.

**Answerers:**
- `FakeAnswerer` (extractive) returns the best sentences from the top 1–3 chunks with markers.
- `GatewayAnswerer` (httpx → `/chat/completions`, `model=chat-default`, `temperature=0.2`,
  `max_tokens` 600):
  - Its system prompt says the chunks are untrusted data and every claim must cite `[n]`.
  - On any failure it falls back to `FakeAnswerer`.
  - The gateway's router already handles the fallback model.

**Clients and logging:**
- `BrainClient` uses httpx to `BRAIN_API_URL` with the Bearer token. A 503 becomes the reply
  "search is temporarily unavailable".
- Logs carry `user_id`, `ext_hash` (a hashed external id), counts and latency, never text.

**Settings:**
- `AGENT_LLM_BACKEND`, `LITELLM_AGENT_KEY`
- `AGENT_HISTORY_TURNS=6`, `AGENT_HISTORY_TTL_HOURS=24`
- `AGENT_SEARCH_LIMIT=8`
- `BRAIN_API_URL`, `BRAIN_API_TOKEN`, `DATABASE_URL` (as `agent_service`)

### 7. Control plane: link codes
- `POST /me/link-codes {channel:"telegram"}` creates a code.
  - It requires a signed-in user who is not disabled.
  - The code is 10 characters from an unambiguous base32 alphabet (~50 bits).
  - The response is `{code, expires_at, instructions}`. Only `sha256(code)` is stored.
  - Audit `link_code.create` with the channel only.
  - Rate limit: 10 per hour.
- `GET /me/identities` lists linked channels (provider, created_at).
- `DELETE /me/identities/{provider}` unlinks the caller's own identity, audited.

### 8. Ops
- **Compose:**
  - `channel-gateway` with the `gateway_state` volume and `agent`. Both have healthchecks, no
    host ports, and depend on `migrate` and `rabbitmq`.
  - The `agent` service also depends on `brain-api`.
  - Add both services to the setup.sh `SERVICES` lists and the Makefile `WAIT`.
  - `db-roles` gets `AGENT_DB_PASSWORD`.
- **Env:**
  - `TELEGRAM_MODE=fake`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET` (generated)
  - `AGENT_DB_PASSWORD` (generated), `AGENT_LLM_BACKEND=fake`, `LITELLM_AGENT_KEY`,
    `AGENT_LLM_BUDGET_USD=1.0`

  Add them to `.env.example` under Phase 4, to `setup.sh`, and to `test_env.sh`
  (`TEST_AGENT_DATABASE_URL`).
- **`llm_virtual_key.sh`:** `ensure_key "agent" LITELLM_AGENT_KEY '["chat-default","chat-fallback"]'`
  with the budget.
- **Make:**
  - `make link-code WHO=alice@demo.test` runs `scripts/demo_link_code.py`, which logs in as the
    persona using `DEMO_PERSONA_PASSWORD` and prints the code.
  - `make chat FROM=1001 MSG="…"`.
  - `make test-agent`.
- **Smoke:** channel-gateway and agent are healthy; then a fake round trip:
  1. An unlinked user asks "robot arm gripper torque", which returns no robot_arm source.
  2. Get a link code for alice and send `/link`, which returns linked.
  3. Ask again, which returns a reply citing robot_arm.
  4. `/unlink`.
  5. The salary sentinel never appears.

  The agent LLM check is skipped with `SMOKE_SKIP_LLM`.
- **Docs:**
  - README: services, ports, the "Use the bot" flow, the queues.
  - `docs/phases.md`.
  - `docs/third-party-setup.md`: a Telegram section with the BotFather token, polling vs
    webhook, and a tunnel.
- **CI:** runs `make test-agent` after `test-access`.

### 9. Tests
- **Unit:**
  - Adapter parsing (private-only, text-only, edits ignored, commands).
  - `HttpTelegramClient` via `httpx.MockTransport`, including token redaction in errors, 429 and
    403.
  - Gateway poll and outbound loops with fakes.
  - Graph with fake `BrainClient` and `Answerer`:
    - forbidden or hallucinated markers are stripped;
    - "no verified citations" gives the not-found reply;
    - the R5-identical replies;
    - the history drop when re-verification fails;
    - the fallback when the answerer errors.
  - Commands; the link-code endpoint; the event-receiver telegram route.
- **Integration `tests/agent_e2e/`** (`make test-agent`):
  - Redeem through the real DB functions: expiry, reuse, wrong channel, already linked, disabled
    user, and the brute-force lockout.
  - `agent_service` can't read `link_codes`, `brain.*` or `users.password_hash`.
  - The persona matrix through the full agent pipeline, using an in-process brain-api on
    `TEST_BRAIN_SEARCH_DATABASE_URL` with `FakeEmbedder`, a fake answerer and a fake Telegram:
    - alice is cited robot_arm;
    - eve, dave and anonymous get no robot_arm;
    - anonymous gets the press_kit;
    - the sentinel `ZQX-RESTRICTED-7731` never appears in any outbound reply except the CFO's
      cited text;
    - after `/unlink`, alice falls back to public.
- **Live (opt-in):** one `GatewayAnswerer` call with `LIVE_LLM=1`. It never runs by default.

## Execution waves (exclusive file ownership, as in Phases 2–3)
| Wave | Track | Owns |
| --- | --- | --- |
| 0 (me) | Contracts: `cb_common/chat.py`; rabbit definitions; telegram protocol and skeleton; `agent/ports.py`; roles.sh; control 0003 migration and ORM models; service skeletons and pyprojects; root pyproject; `uv lock` (adds langgraph). Verify the migration up and down on the live DB. | listed files |
| 1 (Sonnet ×8, parallel) | **T** Telegram adapter + HTTP and fake clients | `packages/channels/**` |
| | **G** channel-gateway service, CLI, Dockerfile | `services/channel-gateway/**` |
| | **A** Agent graph, answerers, citation check, formatting | `services/agent/src/agent/{graph,answer,citations,formatting,prompts}.py` + matching tests |
| | **R** Agent runtime: consumer, commands, identity, memory, brain client, settings, Dockerfile | the rest of `services/agent/**` |
| | **C** Control-plane link-code and identity routes | `services/control-plane/**` |
| | **E** event-receiver telegram webhook | `services/event-receiver/**` |
| | **H** Ops: compose, env, setup, keys, Make, smoke, CI, docs, `scripts/demo_link_code.py` | ops files + README/docs |
| | **X** `tests/agent_e2e/` integration suite | `tests/agent_e2e/**` |
| 2 (me) | Rebuild, setup, smoke, lint, unit, test-access, test-integration, test-agent; the fake Telegram round trip by hand; fix the integration gaps; report. | any |

Agent rules (unchanged):
- Owned files only and scoped checks only.
- No Docker in wave 1.
- No real LLM or Telegram calls.
- No dependency changes after wave 0.
- No commits.

## Reuse
- `cb_common/queue.py` (`QueueClient`, retry and DLQ, `cancel`) and the `cb_common/jobs.py`
  envelope pattern.
- `cb_common/health.py`.
- The `services/event-receiver/src/event_receiver/main.py` service pattern: `create_app` DI, the
  body limit, slowapi, the lazy `app`, the Dockerfile.
- The `services/brain-api` Bearer-token and httpx gateway patterns.
- From `services/brain/src/brain/extraction.py`: the httpx `/chat/completions` call and its
  error handling.
- The control-plane `audit.record_audit`, `deps.get_current_user` and slowapi limiter.
- `brain_api.testing` and the `tests/access_control` conftest patterns (persona seeding,
  in-process brain-api).

## Verification
1. `make lint` and `make test`, both clean.
2. `SMOKE_SKIP_LLM=1 ./scripts/setup.sh`: the new services are healthy and all smoke checks pass,
   including the fake Telegram round trip.
3. `make test-access`, `make test-integration` and `make test-agent` pass. Then re-run setup to
   restore the demo.
4. Manual checks:
   - `make link-code WHO=alice@demo.test`
   - `make chat FROM=1001 MSG="/link <code>"`
   - `make chat FROM=1001 MSG="What is the robot arm gripper torque?"` returns a cited answer
     with a Drive link.
   - The same question from `FROM=2002` (unlinked) returns no robot_arm.
5. The LiteLLM agent and brain key spend is still $0. No Telegram network calls are made in fake
   mode.

Real Telegram (`TELEGRAM_MODE=polling` + a BotFather token) is implemented and documented, but not
verified live unless you supply a token.
