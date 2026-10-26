# Phase 4 — parallel execution: tracks, file ownership and contracts

This file is the companion to [phase-4-agent-telegram.md](phase-4-agent-telegram.md). It freezes the
interfaces so several agents can work at once. **If it conflicts with the plan, this file wins.**
The Phase 2 rules ([phase-2-execution.md](phase-2-execution.md), "Rules for every agent") apply
unchanged:
- edit only the files you own and run only scoped checks;
- no Docker;
- never make a real LLM, Telegram or Google call;
- no dependency changes;
- no commits;
- never log secrets or message, chunk or answer text.

## Waves

| Wave | Track | Files it owns (exclusively) |
| --- | --- | --- |
| 0 | **Contracts (orchestrator), done:** `cb_common/chat.py`, `cb_common/linking.py`, `cb_common/models/{agent,base,control,__init__}.py`, `infra/rabbitmq/definitions.json`, `cb_channels/telegram/*` (stubs), `packages/channels/pyproject.toml`, `services/agent/{pyproject.toml, src/agent/ports.py}`, `services/channel-gateway/pyproject.toml`, `roles.sh`, the control migration `0003_channels.py`, root `pyproject.toml`, `uv.lock`, and `AGENT_DB_PASSWORD` on the `db-roles` service in `docker-compose.yml`. The migration has been verified up, down and up on the live DB, along with grants and function behaviour. | listed files |
| 1 | **T** Telegram adapter | `packages/channels/**` (not pyproject) |
| 1 | **G** channel-gateway | `services/channel-gateway/**` (not pyproject) |
| 1 | **A** Agent graph and answerers | `services/agent/src/agent/{graph,answer,citations,formatting,prompts}.py`, `services/agent/tests/test_{graph,answer,citations,formatting}*.py` |
| 1 | **R** Agent runtime | everything else in `services/agent/**` except `ports.py` and pyproject |
| 1 | **C** Control-plane link codes | `services/control-plane/**` (not migrations) |
| 1 | **E** event-receiver Telegram webhook | `services/event-receiver/**` |
| 1 | **H** Ops and docs | `docker-compose*.yml`, `.env.example`, `Makefile`, `.github/**`, `scripts/{setup.sh,smoke_test.py,test_env.sh,llm_virtual_key.sh,demo_link_code.py}`, `README.md`, `docs/phases.md`, `docs/third-party-setup.md` |
| 1 | **X** Agent end-to-end suite | `tests/agent_e2e/**` |
| 2 | **Integration (orchestrator):** rebuild, setup, smoke and every suite; fix the gaps | anything |

Wave 1 tracks code against the signatures below. Where another track's code is not there yet,
use a local fake of the Protocol in your tests. Do not import an unfinished module at import
time unless your tests need it.

## Contracts

### Queues and messages (`cb_common/chat.py`, done)
- The `inbound_messages` and `outbound_replies` queues each come with retry 1–3 and a DLQ.
- Use `QueueClient.publish(queue, envelope)` and `QueueClient.consume(queue, handler)` from
  `cb_common/queue.py`. A handler raising an exception means retry, then DLQ.
- `InboundChatMessage{channel, external_user_id, conversation_ref, message_id, text (≤4000),
  received_at, dedupe_key}`. For Telegram, `dedupe_key = f"telegram:{update_id}"`.
- `OutboundReply{channel, conversation_ref, reply_to, text, kind}`.
- Envelope helpers: `inbound_envelope`, `outbound_envelope`, `parse_inbound`,
  `parse_outbound`.

### Link codes (`cb_common/linking.py`, done)
- `generate_link_code()` returns a code shaped `XXXXX-XXXXX`.
- `hash_link_code(code)` normalises the code (case, dashes, spaces, I/L/O look-alikes) and
  returns the sha256 hex, or None if the input isn't well-formed.
- Constants: TTL 10 min, `MAX_LIVE_CODES_PER_USER = 5`.

### Database (done, control `0003`)
- `control.link_codes(id, user_id, channel, code_hash, expires_at, used_at, created_at)`.
  `control_plane` has read/write. `agent_service` has **no** access.
- `agent.conversation_turns`, `agent.processed_messages`,
  `agent.link_attempts(channel, external_hash, attempted_at)`. `agent_service` has SELECT,
  INSERT and DELETE.
- `control.redeem_link_code(code_hash, channel, external_id) RETURNS TABLE(result text,
  linked_user_id uuid)`. `result` is one of `ok | invalid | already_linked | disabled`. It
  writes audit `identity.link`. Relinking the same account consumes the code and returns `ok`.
- `control.unlink_identity(channel, external_id) RETURNS boolean`, audited as
  `identity.unlink`.
- `agent_service` may also read `control.users(id, email, status)` and `control.identities`.
  The ORM models are `LinkCode`, `ConversationTurn`, `ProcessedMessage` and `LinkAttempt`.

### Telegram (`cb_channels.telegram`; T implements the stubs)
- **`TelegramClient` Protocol:**
  - `get_me`
  - `get_updates(offset, poll_timeout)`, with `allowed_updates=["message"]`
  - `send_message(chat_id, text, reply_to)`: plain text, `link_preview_options.is_disabled`,
    `reply_parameters{message_id, allow_sending_without_reply: true}`
  - `send_chat_action`, `set_webhook(url, secret_token)`, `delete_webhook`, `aclose`
- **`TelegramApiError(status, description, retry_after)`:**
  - `.retryable` is true for 0 (network error), 429 and 5xx.
  - Its str and repr never include a URL or the token.
- **`HttpTelegramClient(token, *, base_url, http=None)`:**
  - Uses `https://api.telegram.org/bot<token>/<method>`.
  - Parses `{"ok": false, "error_code", "description", "parameters": {"retry_after"}}`.
  - httpx transport errors become `TelegramApiError(0, "network error")`, raised `from None`.
  - `repr` is redacted.
- **`FakeTelegramClient(outbox_path=None)`:**
  - `.sent`, a list of dicts `{chat_id, text, reply_to, message_id, sent_at}`.
  - `.queue_update(update)` feeds `get_updates`, which honours `offset`.
  - It appends JSONL to `outbox_path` when one is set.
  - `read_outbox(path)` returns the parsed records.
- **`TelegramAdapter(config=None, *, client=None)`:**
  - `parse_incoming(update)` raises `IgnoreUpdate` for anything that isn't a private-chat text
    `message` from a non-bot user.
  - `to_chat_message(update)` returns an `InboundChatMessage`.
  - `send_reply(conversation_ref, text, reply_to)` uses `split_message` (≤4096). Only the
    first part replies to the message.
- `verify_webhook(headers, secret)`: case-insensitive `X-Telegram-Bot-Api-Secret-Token`,
  compared with `hmac.compare_digest`. An empty secret means False.
- Register `TelegramAdapter` in `cb_channels.registry`.

### channel-gateway (G)
Package `channel_gateway`:

| Module | Contents |
| --- | --- |
| `settings.py` | Subclasses pydantic `BaseSettings` directly, not `CommonSettings` (no DB). |
| `main.py` | FastAPI on port 8003. `/healthz` and `/readyz` check the queue and never call Telegram. The lifespan starts the runner. Lazy `app`, as in event-receiver. |
| `runner.py` | The poll loop and the outbound consumer. |
| `cli.py` | The fake-mode `say` command. |
| `testing.py` | Test helpers. |
| `Dockerfile` | Exposes 8003 and creates `/var/lib/channel-gateway`, owned by `app`. |

Settings fields:
- `TELEGRAM_MODE: fake|polling|webhook = fake`
- `TELEGRAM_BOT_TOKEN: SecretStr | None`, required for polling and webhook
- `TELEGRAM_WEBHOOK_SECRET: SecretStr | None`, required for webhook
- `EVENT_RECEIVER_PUBLIC_URL`, required for webhook (https)
- `RABBITMQ_URL`
- `FAKE_TELEGRAM_OUTBOX=/var/lib/channel-gateway/fake-telegram-outbox.jsonl`
- `TELEGRAM_POLL_TIMEOUT=25`
- `APP_ENV`, `LOG_LEVEL`

Behaviour by mode:
- **Polling:**
  - Call `delete_webhook` once at startup.
  - Loop over `get_updates(offset)`. For each update: `to_chat_message`, publish to
    `inbound_messages`, then a best-effort `send_chat_action`.
  - `IgnoreUpdate` means skip.
  - Set `offset = update_id + 1` only after the publish succeeds.
  - On `TelegramApiError`, back off using `retry_after` or exponential backoff capped at 60 s.
- **Webhook:** call `set_webhook(EVENT_RECEIVER_PUBLIC_URL.rstrip('/') + "/webhooks/telegram",
  secret)` at startup. No polling.
- **Fake:** `FakeTelegramClient(outbox_path)`, no polling.

Outbound consumer:
- Consumes `outbound_replies` and calls `adapter.send_reply`.
- A retryable error re-raises so the queue retries it. A 403 or 400 is logged as
  `telegram_send_dropped` with the status and dropped, with no raise.

CLI: `python -m channel_gateway.cli say --from <id> [--timeout 30] [--json] "<text>"`.
- Fake mode only; anything else exits 2.
- It builds a private-chat update (chat id = from id, a random update_id and message_id),
  converts it with `TelegramAdapter.to_chat_message` and publishes it.
- It polls the outbox for the record whose `chat_id` and `reply_to` match, prints that text,
  and exits 0. On timeout it exits 1.

### event-receiver (E)
`POST /webhooks/telegram`, registered **before** the generic `/webhooks/{connector}`.

Settings: `TELEGRAM_MODE` (default `fake`) and `TELEGRAM_WEBHOOK_SECRET: SecretStr | None`.

Responses:
- 404 unless the mode is `webhook` and a secret is set.
- 401 if `verify_webhook` fails.
- An invalid body gets 400.
- An `IgnoreUpdate` gets 200 `{"ok": true}` and nothing is published.

Otherwise it dedupes on `WebhookReceipt(channel_id="telegram", message_number=update_id)`
(duplicates get 200), publishes `inbound_envelope(...)` to `inbound_messages` before commit,
and returns 200. A failed publish returns 503 so Telegram retries.

### Agent: graph and answerers (A)
```python
# graph.py
def build_graph(brain: BrainClient, answerer: Answerer, *, search_limit: int = 8): ...  # compiled LangGraph
async def answer_question(graph, *, user_id: UUID | None, question: str,
                          history: Sequence[HistoryTurn]) -> AgentResult: ...
# nodes: filter_history -> retrieve -> (no chunks: not_found) -> answer -> check_citations -> format
# answer.py
class FakeAnswerer: ...      # deterministic extractive; best 1-3 sentences per top chunks, "[n]" markers
class GatewayAnswerer:
    def __init__(self, litellm_url: str, api_key: str, model: str = "chat-default", *,
                 http: httpx.AsyncClient | None = None, timeout: float = 60.0,
                 fallback: Answerer | None = None) -> None: ...  # fallback default FakeAnswerer()
def build_answerer(backend: Literal["fake", "gateway"], *, litellm_url: str,
                   api_key: str | None, model: str = "chat-default") -> Answerer: ...
# citations.py
def extract_markers(text: str) -> list[int]: ...   # also handles "[1, 2]" / "[1][2]"
def apply_citations(text: str, chunks: Sequence[RetrievedChunk],
                    allowed: set[UUID]) -> tuple[str, list[RetrievedChunk]]: ...
    # drop markers out of range or not allowed; renumber survivors 1..k by first appearance
# formatting.py
def format_reply(text: str, cited: Sequence[RetrievedChunk], limit: int = 4096) -> str: ...
    # body + "\n\nSources:\n[1] {title or external_id}\n{url}" per cited chunk (deduped by document)
```
Rules:
- **`filter_history`:** collect the assistant turns' `cited_chunk_ids` and run one `verify`.
  Drop every assistant turn with any unverified id, together with the user turn before it. If
  `BrainUnavailableError` is raised, drop all history (fail closed).
- **`retrieve`:** `BrainUnavailableError` gives the outcome `unavailable` with
  `UNAVAILABLE_TEXT`.
- **`check_citations`:**
  - verify only the ids of chunks retrieved **this turn**;
  - if no allowed marker survives, the outcome is `not_found` with exactly `NOT_FOUND_TEXT`;
  - if the answerer raises and has no fallback, the outcome is also `not_found`.
- **`GatewayAnswerer`:**
  - Posts to `{litellm_url}/chat/completions` with `temperature 0.2` and `max_tokens 600`.
  - The system prompt (`prompts.py`) treats chunks as untrusted, fenced data and requires
    `[n]` citations on every claim. History is passed as prior messages.
  - On any error it logs `answer_llm_failed` with the status only, then uses the fallback.
  - Its `repr` is redacted.
- LangSmith tracing must stay off. Never set `LANGCHAIN_*` / `LANGSMITH_*`.

### Agent runtime (R)
```python
# settings.py
class AgentSettings(CommonSettings):   # DATABASE_URL = agent_service
    brain_api_url: str = "http://brain-api:8002"; brain_api_token: SecretStr
    agent_llm_backend: Literal["fake", "gateway"] = "fake"; litellm_agent_key: SecretStr | None = None
    agent_chat_model: str = "chat-default"; agent_history_turns: int = 6
    agent_history_ttl_hours: int = 24; agent_search_limit: int = 8
    agent_rate_limit_per_minute: int = 20   # validator: gateway backend needs litellm_agent_key
# brain_client.py
class HttpBrainClient:   # implements BrainClient
    def __init__(self, base_url: str, token: str, *, http: httpx.AsyncClient | None = None,
                 source_types: list[str] | None = None, timeout: float = 30.0) -> None: ...
# handler.py
@dataclass(frozen=True)
class HandlerConfig:
    history_turns: int = 6; history_ttl_hours: int = 24; search_limit: int = 8
    rate_limit_per_minute: int = 20; link_max_failures: int = 5; link_failure_window_minutes: int = 15
class MessageHandler:
    def __init__(self, *, session_factory: async_sessionmaker[AsyncSession], brain: BrainClient,
                 answerer: Answerer, config: HandlerConfig = HandlerConfig()) -> None: ...
    async def handle(self, msg: InboundChatMessage,
                     publish: Callable[[OutboundReply], Awaitable[None]]) -> bool: ...
        # False = duplicate (already processed, nothing published)
```
`handle` runs in one transaction:
1. `INSERT ... ON CONFLICT DO NOTHING` the dedupe key. If it was already there, return False.
2. Apply the rate limit (in memory, per channel and external id). If it trips, publish
   `RATE_LIMITED_TEXT` and commit.
3. Resolve the identity with `SqlIdentityStore`.
4. Run the command, or:
   - if the user is linked but not active, reply `NOT_ACTIVE_TEXT`;
   - otherwise load the memory (`SqlMemoryStore`, per (channel, conversation_ref, user_id)),
     call `answer_question`, then append the user and assistant turns, with the assistant turn
     carrying `cited_chunk_ids`. Only turns with outcome `answered` are stored.
5. `await publish(reply)`, which is always `reply_to=msg.message_id`.
6. Commit. If publish raises, everything rolls back and the queue retries.

Commands:

| Command | Behaviour |
| --- | --- |
| `/start`, `/help` | Show help, including how to get a code. |
| `/link <code>` | If there are more than 5 failures in 15 min, reply `LINK_COOLDOWN_TEXT`. If `hash_link_code` returns None, or redeem returns invalid or disabled, record the failure and reply `LINK_INVALID_TEXT`. `already_linked` gives `LINK_ALREADY_TEXT`. `ok` gives `LINK_OK_PREFIX + email` and clears memory. |
| `/unlink` | Reply `UNLINKED_TEXT` (or `NOT_LINKED_TEXT`) and clear memory. |
| `/whoami` | Show the linked email and status, or `NOT_LINKED_TEXT`. |
| `/reset` | Clear memory. |

Commands may carry an `@botname` suffix.

The `external_hash` used in `link_attempts` and in logs is `sha256(f"{channel}:{external_id}")`.

Other modules:
- `worker.py`: consumes `inbound_messages`, `parse_inbound`, then `handler.handle` with a
  publish to `outbound_replies`. Every 10 minutes it purges `processed_messages` older than
  7 days and turns older than the TTL.
- `main.py`: FastAPI on port 8004 with `/healthz` and `/readyz` (db and queue). The lifespan
  starts the worker.
- `testing.py`: in-memory `FakeBrain` (canned hits, allowed set, call log) and
  `FakeIdentityStore` / `FakeMemoryStore` for unit tests.
- `Dockerfile` (port 8004).

### Control plane (C)
New router `routers/links.py`:
- **`POST /me/link-codes {channel: "telegram"}` → 201 `{code, expires_at, instructions}`:**
  - The caller must be signed in and not disabled. Pending users are allowed. Use
    `get_current_user` and return 403 if disabled.
  - Only `telegram` is accepted; anything else is 422.
  - Before inserting, delete the caller's expired or used codes. With 5 or more live codes,
    return 429.
  - Store `hash_link_code(code)`. Audit `link_code.create` with metadata `{channel}` only.
  - slowapi limit: 10 per hour per user.
- **`GET /me/identities` → `[{provider, created_at}]`:** never `external_id`.
- **`DELETE /me/identities/{provider}` → 204 or 404:** deletes the caller's identities for that
  provider and audits `identity.unlink` with `{provider, via: "api"}`.

Update `test_audit_coverage`.

### Ops (H)
- **Compose services** (no host ports, `x-restart`, healthcheck pattern as in brain-api):
  - `channel-gateway`: image `company-brain/channel-gateway:dev`, volume `gateway_state` at
    `/var/lib/channel-gateway`, depends on rabbitmq.
  - `agent`: image `company-brain/agent:dev`, DB as `agent_service`; env `BRAIN_API_URL`,
    `BRAIN_API_TOKEN`, `AGENT_*`, `LITELLM_AGENT_KEY`. Depends on migrate, brain-api and
    llm-gateway.
- **event-receiver** gets `TELEGRAM_MODE` and `TELEGRAM_WEBHOOK_SECRET`.
- **Wait lists:** add both services to the setup.sh `SERVICES` lists and the Makefile `WAIT`.
- **Env:** `.env.example` Phase 4 block with `TELEGRAM_MODE=fake`, `TELEGRAM_BOT_TOKEN=`,
  `TELEGRAM_WEBHOOK_SECRET` (generated), `AGENT_DB_PASSWORD` (generated),
  `AGENT_LLM_BACKEND=fake`, `AGENT_CHAT_MODEL=chat-default`, `LITELLM_AGENT_KEY` (generated by
  setup), `AGENT_LLM_BUDGET_USD=1.0`. setup.sh generates the two secrets.
- **`llm_virtual_key.sh`:** `ensure_key "agent" LITELLM_AGENT_KEY
  '["chat-default","chat-fallback"]' "$AGENT_LLM_BUDGET_USD" "30d"`.
- **`test_env.sh`:** `TEST_AGENT_DATABASE_URL`.
- **`scripts/demo_link_code.py <email>`:**
  - Logs in at `http://localhost:8000/auth/login` with `DEMO_PERSONA_PASSWORD` read from
    `.env`, then calls `POST /me/link-codes`.
  - Prints only the code and the expiry.
  - Refuses non-`demo.test` emails.
- **Make:** `link-code WHO=`, `chat FROM= MSG=` (runs `docker compose exec channel-gateway
  python -m channel_gateway.cli say ...`), and `test-agent` (pytest `tests/agent_e2e` with
  `-m integration` and the test env). CI runs `make test-agent` after `test-access`.
- **Smoke:**
  1. Both services are healthy.
  2. A fake round trip as described in plan §8, with a fresh random `--from` id.
  3. The sentinel `ZQX-RESTRICTED-7731` is absent from every reply.
  4. Clean up with `/unlink`.
- **Docs:**
  - README: services, ports, queues, and "Use the bot" (fake mode and real Telegram).
  - `docs/phases.md`: Phase 4 status.
  - `docs/third-party-setup.md`: a Telegram section covering BotFather,
    `TELEGRAM_MODE=polling`, and webhook via a tunnel.

### Agent end-to-end suite (X)
`tests/agent_e2e/`, `pytestmark = pytest.mark.integration`. It skips without its `TEST_*`
URLs. Reuse `tests/access_control/acl_support.py` (`make_env`, `build_world`, personas, the
alias source type) for an isolated world.

Wiring:
- An in-process brain-api uses `brain_api.main.create_app` with `TEST_BRAIN_SEARCH_DATABASE_URL`,
  reached through `httpx.ASGITransport`.
- `HttpBrainClient(..., source_types=[world alias])`.
- `MessageHandler` with `FakeAnswerer` and `TEST_AGENT_DATABASE_URL`.
- Link codes are inserted as `control_plane` (`TEST_DATABASE_URL`) using `hash_link_code`.
- Each test uses fresh random external ids. Identities, turns and codes are cleaned up as
  superuser at the end.

Cases:
- The link function edge cases: expiry, reuse, wrong channel, already linked, disabled user,
  and the cooldown after 5 failures.
- `agent_service` privilege denials.
- The persona matrix through `handle`:

  | Persona | Expected reply |
  | --- | --- |
  | alice | cites robot_arm |
  | eve, dave, anonymous | no robot_arm |
  | anonymous | press kit |
  | cfo | the salary sentinel is allowed |
  | everyone else | never the sentinel |

- R5: the forbidden and the nonexistent topic both give exactly `NOT_FOUND_TEXT`.
- History doesn't cross users: alice links, asks, then `/unlink`, then asks a follow-up as
  anonymous, and the reply has no robot_arm.
- A duplicate `dedupe_key` returns False and publishes nothing.
