# Phase 5 — Tools (Composio): plan

## Context
Phases 1–4 are done (uncommitted) and run in demo mode. A linked Telegram user gets cited answers
from Drive, but the agent cannot *do* anything. Phase 5 lets the agent act for the user with
**their own** Gmail, Google Calendar and GitHub accounts through Composio. Every write waits for
an inline **Approve / Reject** in Telegram. Done when a user runs a tool action with their own
account after approving it.

Today nothing exists for this: no tool calling (the LLM call reads only `content`), Telegram
asks only for `message` updates, `OutboundReply` has no buttons, the inbound model can't carry a
button press, and `AccessContext.allowed_tools` is a `TODO(phase-5)`.

Like Phases 3–4, the work runs in two steps:
1. Approved 2026-10-24. This file is the brief; `docs/plans/phase-5-execution.md` holds the
   frozen contracts, tracks and file ownership, and wins on any conflict.
2. Execute in waves with parallel **Sonnet** subagents. No commits until you review.

## Decisions (agreed)
| Topic | Decision |
| --- | --- |
| Toolkits | Gmail, Google Calendar, GitHub. |
| Auth | Composio-managed OAuth. No auth configs to create by hand. |
| Transport | **One Composio session per user** (`sessions.create(user_id=<our UUID>)`, `SESSION_PRESET_DIRECT_TOOLS`, sandbox/workbench off, only our allowlisted tools). Schemas come from `session.tools()` (OpenAI format → LiteLLM). Calls run with `session.execute` **from our code**, not MCP. `docs/phases.md` wording is updated to say so. |
| Tool policy | Every **linked, active** user may use every enabled toolkit. Unlinked, pending or disabled → no tools (fail closed). Phase 6 replaces this with admin rules via `AccessContext.allowed_tools`. |
| Read vs write | A hard-coded **allowlist** in `agent/tools/catalog.py`; Composio's tags are not trusted. Reads run at once; every write needs approval. Anything not in the catalog is refused. |
| Modes | `COMPOSIO_MODE=fake` (default: deterministic fake inbox/calendar/issues, instant "connect", writes logged to a JSONL file) or `live` (needs `COMPOSIO_API_KEY`). Tests never call Composio, Telegram or an LLM. |
| SDK | `composio` (pinned to a release ≥2 weeks old), sync calls wrapped in `asyncio.to_thread`, behind a `ToolGateway` Protocol so tests use the fake. Wave 0 checks the installed source for the open points (combining options, `connected_accounts.list` filters). |

### Catalog (v1)
| Toolkit | Read (runs at once) | Write (needs approval) |
| --- | --- | --- |
| gmail | `GMAIL_FETCH_EMAILS` | `GMAIL_SEND_EMAIL`, `GMAIL_CREATE_EMAIL_DRAFT` |
| googlecalendar | `GOOGLECALENDAR_EVENTS_LIST`, `GOOGLECALENDAR_FIND_EVENT` | `GOOGLECALENDAR_CREATE_EVENT` |
| github | `GITHUB_LIST_REPOSITORY_ISSUES`, `GITHUB_LIST_PULL_REQUESTS` | `GITHUB_CREATE_AN_ISSUE` |

`COMPOSIO_TOOLKITS=gmail,googlecalendar,github` switches toolkits on or off by config.

## Architecture
```
Telegram ─► channel-gateway / event-receiver ─► [inbound_messages] (message | callback) ─► agent
                       ▲  answerCallbackQuery at once                                       │
                       └──── [outbound_replies] (text | text+buttons | edit) ◄─────────────┤
                                                                                            ├─► brain-api (docs Q&A, unchanged)
                                                                                            ├─► LiteLLM (planner with tools, opt-in)
                                                                                            └─► Composio session per user (fake | live)
```
No new queues: button presses ride `inbound_messages`, buttons and edits ride `outbound_replies`.

### Message flow
1. A message from a linked, active user with tools enabled goes to the **planner** first:
   - `gateway` backend: one `/chat/completions` call with the user's allowed tool schemas
     (`tool_choice=auto`). No tool call → the existing Phase 4 docs pipeline runs unchanged
     (citations and all).
   - `fake` backend: no LLM; tools only through the explicit command
     `/tool SLUG {json-args}` (also available in gateway mode, for power users and tests).
2. **Read** tool call → execute → (gateway) the result goes back to the model for a short answer,
   at most 3 tool rounds per turn; (fake) a compact, truncated rendering of the result.
3. **Write** tool call → stored as a pending action → reply with a preview that shows the exact
   arguments (recipient, subject, body excerpt, repo, title, times) and buttons
   `Approve` / `Reject`. At most one write proposal per turn.
4. Button press → the gateway answers the callback at once → the agent checks the presser is the
   same linked, still-active user and the action is still pending and unexpired → atomically moves
   it `pending → executing` → runs it → edits the preview message to
   "Approved — done" / "Rejected" / "Expired" / "Failed", and replies with the result.
5. Toolkit not connected → reply with a Composio connect link (URL button). Commands:
   `/connect gmail|googlecalendar|github`, `/connections`, `/disconnect <toolkit>`.

Unlinked and anonymous users see exactly the Phase 4 behaviour.

### Safety rules
- **At most once:** the `pending → executing` transition commits *before* the write runs. A
  queue retry or a double tap can't run it twice. A lost confirmation is acceptable; a duplicate
  email is not.
- **Callback binding:** `callback_data` is `a:<uuid>` / `r:<uuid>` (≤64 bytes). The agent
  re-resolves the presser's identity and requires `pending.user_id == presser.user_id`, the same
  conversation, an active status, and `expires_at > now()` (`TOOL_APPROVAL_TTL_MINUTES`, default 10).
- **Prompt injection:** emails, issues and events read by tools are untrusted data (fenced like
  excerpts). The model may still propose a write after reading one, so the full-argument preview plus
  human approval is the guard. A write is never auto-approved.
- **R4:** every call uses the user's own Composio `user_id`; there is no shared account.
- **Logging and storage:** never log the API key, tool arguments, tool results, or message text.
  Pending-action arguments live in Postgres only until decided or expired, then they are purged.
- **Audit:** `tool.propose`, `tool.approve`, `tool.reject`, `tool.execute` (ok/failed),
  `tool.connect` and `tool.disconnect` go to `control.audit_log` with slug, toolkit and
  pending id. There are no arguments in audit rows.

## Contracts (wave 0, done; details in phase-5-execution.md)
- **`cb_common/chat.py`:**
  - `InboundChatMessage` gains `kind: Literal["message","callback"]="message"` and
    `callback_data: str|None` (text may be empty for callbacks).
  - `OutboundReply` gains `kind += "approval"`, `buttons: list[list[Button]]|None`
    (`Button{text, callback_data|url}`) and `edit_message_id: str|None` (edit instead of send).
  - Defaults keep every Phase 4 message valid.
- **Control migration `0004_tools.py`** (+ ORM models in `cb_common/models/agent.py`):
  - `agent.tool_sessions(user_id PK → control.users, session_id, config_hash, created_at)`.
  - `agent.pending_actions(id uuid PK, user_id, channel, conversation_ref,
    toolkit, tool_slug, arguments jsonb, status pending|executing|executed|failed|rejected|expired,
    created_at, expires_at, decided_at)`, indexed on `(user_id, status)` and `expires_at`.
  - Grants to `agent_service`: SELECT/INSERT/DELETE on both tables, plus **column-level** UPDATE
    on `pending_actions(status, decided_at, arguments)` and `tool_sessions(session_id, config_hash)` only.
  - SECURITY DEFINER `control.record_tool_audit(user_id, action, toolkit, slug, pending_id)`,
    which accepts only the actions above.
  - Up/down/up verified on the live DB.
- **`services/agent/src/agent/ports.py`:**
  - `ToolGateway` Protocol: `tools(user_id, toolkits)`, `execute(user_id, slug, args)`,
    `connect(user_id, toolkit) → url`, `connections(user_id)`, `disconnect(user_id, toolkit)`.
  - `ToolPlanner` Protocol: `plan(question, history, tools) → Plan{answer_from_docs | tool_call}`.
  - `PendingActionStore`.
  - Extended `AgentResult` (outcomes `tool_result`, `approval_needed`, `needs_connection`, plus
    `proposal`).
  - New reply texts.
- **`agent/tools/catalog.py`:** the catalog above, plus `is_write(slug)` and
  `toolkit_of(slug)`.
- **Telegram client Protocol stubs:** `send_message(..., reply_markup)` returns the message id,
  `edit_message_text`, `answer_callback_query`.
- **Dependencies:** add `composio` to `services/agent/pyproject.toml`, then run `uv lock`.

## Wave 1 — parallel Sonnet tracks (exclusive file ownership)
| Track | Owns | Work |
| --- | --- | --- |
| **T** Telegram | `packages/channels/**` (not pyproject) | `allowed_updates` += `callback_query`. Parse callbacks (DM-only via `callback_query.message.chat.type`, `dedupe_key=telegram:{update_id}`). `reply_markup` inline keyboards, `edit_message_text`, `answer_callback_query` in the HTTP and fake clients. The fake outbox records `op: send|edit|answer_callback` with buttons. Tests use `httpx.MockTransport`. |
| **G** Gateway + receiver | `services/channel-gateway/**`, `services/event-receiver/**` | Answer callback queries immediately on receipt, then publish. Outbound: send with buttons or edit. CLI: `say --json` prints buttons; new `press --from ID (--approve\|--reject\|--data D)` finds the latest buttons for that chat in the outbox, publishes a callback update, and prints the edit and reply. The event-receiver accepts callbacks over the webhook (tests). |
| **K** Composio | `services/agent/src/agent/tools/**` (not catalog) + tests | `LiveToolGateway`: SDK in `to_thread`; per-user session create or reuse via `tool_sessions` (recreate on `config_hash` change); maps not-connected, auth and rate-limit errors to typed errors; never logs args or results. `FakeToolGateway`: deterministic data, instant connect, write log JSONL. |
| **A** Planner + graph | `agent/{graph,planner,prompts,tool_formatting}.py` + tests | Gateway planner (httpx tool calling, ≤3 read rounds, ≤1 write proposal, fenced tool output). Fake planner. Graph routing: planner → tools or the docs pipeline. Proposal preview and result rendering (≤4096 chars, no markup). |
| **R** Agent runtime | rest of `services/agent/**` (handler, commands, stores, settings, main, worker) | Callback branch with an at-most-once transition and the binding checks. Pending-action and tool-session SQL stores. `/tool`, `/connect`, `/connections`, `/disconnect`. Audit calls. Settings: `COMPOSIO_MODE`, `COMPOSIO_API_KEY`, `COMPOSIO_TOOLKITS`, `TOOL_APPROVAL_TTL_MINUTES`, `FAKE_COMPOSIO_LOG`. Purge of expired actions. |
| **H** Ops + docs | compose, `.env.example`, Makefile, CI, `scripts/{setup.sh,smoke_test.py,test_env.sh}`, README, `docs/phases.md`, `docs/third-party-setup.md` | Agent env plus the `agent_state` volume. Make targets `approve FROM=` and `reject FROM=`. Smoke: a fake `/tool` read, a write → approve → exactly one write in the fake log → a second press is a no-op. Composio setup section. |
| **X** E2E | `tests/agent_e2e/test_tools.py` (+ support helpers) | Approve, reject, expired, a different user presses, double press, unlinked/pending get no tools, disconnected toolkit gives a connect link, an unknown slug is refused, a rejected write never executes. |

The Phase 2/4 rules apply to every agent: edit only owned files; no Docker; no real LLM,
Telegram or Composio calls; no dependency changes; scoped ruff/mypy/pytest only; never log
secrets or message, argument or result text; no commits. Each agent codes against the wave 0
contracts and uses local Protocol fakes where another track isn't done yet.

## Wave 2 — integration (me)
Rebuild, `make setup`, `make lint test test-access test-agent test-integration smoke`, and fix
the gaps across tracks.

## Wave 3 — live check (needs your keys; opt-in, spends a little)
1. `COMPOSIO_MODE=live` + `COMPOSIO_API_KEY`.
2. `TELEGRAM_MODE=polling` + `TELEGRAM_BOT_TOKEN`.
3. `AGENT_LLM_BACKEND=gateway`, with `DEFAULT_CHAT_MODEL=openai/gpt-4o-mini` fixed.
4. Link your account, `/connect gmail`, then ask "draft an email to me saying hi" → Approve →
   the draft appears in Gmail. Repeat with a GitHub issue on a scratch repo.

## Verification
- `make test` (unit), `make test-agent` (e2e incl. `test_tools.py`) and `make test-access`
  (must still pass) all pass.
- `make smoke` (fake): the tool read works; a write needs approval; it executes exactly once;
  reject and expired never execute; the sentinel never appears.
- Manual fake demo:
  `make link-code WHO=alice@demo.test` → `make chat FROM=1001 MSG="/link CODE"` →
  `make chat FROM=1001 MSG='/tool GITHUB_CREATE_AN_ISSUE {"owner":"acme","repo":"demo","title":"Hi"}'`
  → `make approve FROM=1001` → done.
- Wave 3 live check as above.
