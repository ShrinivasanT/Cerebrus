<div align="center">

<img src="docs/media/logo.svg" alt="" width="56" height="56" />

# Cerebrus

**Your company's knowledge, one message away.**

A self-hosted assistant that indexes your company's documents and answers questions in Telegram,
with sources, using only what the person asking is allowed to open.

[Website](https://shrinivasant.github.io/Cerebrus/) · [Docs](https://shrinivasant.github.io/Cerebrus/guide/) · [Quick start](#quick-start) · [How it works](#how-it-works) · [Roadmap](ROADMAP.md)

<img src="docs/media/user-tour.gif" alt="A member signs in, checks their 30-day usage, their connected accounts and the trace behind one answer" width="880" />

</div>

## Why Cerebrus

- **Self-hosted.** One `docker compose up` on your own infrastructure. Your documents never leave it.
- **Permission-aware.** An answer uses a document only if Drive sharing and your admin policy both allow it, and the filter runs before anything reaches the LLM.
- **Personal context.** Each person can connect their own Google Drive, Gmail and Calendar. GitHub runs through one shared company account.
- **Approve before it acts.** Sending an email or opening an issue shows the exact action with **Approve** and **Reject** first. The button works once.
- **A trace for every answer.** Everyone sees their own usage, cost and a step-by-step trace of each answer. Admins see the whole organisation.
- **Your LLM keys.** OpenAI, Anthropic or Gemini through one LiteLLM gateway, with budgets.

Version 1 covers Google Drive as the data source, Telegram as the chat channel, and Gmail, Google Calendar and GitHub as tools. Slack, Teams and WhatsApp are next; see the [roadmap](ROADMAP.md).

## Admin console

<img src="docs/media/admin-tour.gif" alt="An admin moves through users, usage and cost, a trace waterfall and connectors, in dark mode" width="100%" />

The dashboard follows the system's light or dark mode and works down to phone width. A longer [tour video](https://shrinivasant.github.io/Cerebrus/#tour) is on the website.

<table>
  <tr>
    <td width="50%"><img src="docs/media/connections.jpg" alt="Connections: Telegram linked, Drive and Gmail connected, Calendar not yet" /></td>
    <td width="50%"><img src="docs/media/trace.jpg" alt="Trace waterfall: planning, permission-filtered search, citation check and LLM calls with tokens and cost" /></td>
  </tr>
  <tr>
    <td><b>Connections.</b> Link Telegram with a one-time code and connect your own accounts. Every step is optional.</td>
    <td><b>Traces.</b> Search, policy filtering, citation checks and LLM calls for one answer, with timings, tokens and cost.</td>
  </tr>
  <tr>
    <td><img src="docs/media/users-dark.jpg" alt="Admin users list with status, roles, departments and connections" /></td>
    <td><img src="docs/media/profile.jpg" alt="Profile: roles, document levels per source and tool access" /></td>
  </tr>
  <tr>
    <td><b>Users.</b> Approve signups, set roles and departments, and see what each person connected.</td>
    <td><b>Profile.</b> What Cerebrus lets you see: document levels per source and tool access, read-only.</td>
  </tr>
</table>

<sub>Screenshots use fictional demo data (Acme Robotics).</sub>

## Quick start

You need Docker with Compose v2, [uv](https://docs.astral.sh/uv/) and `openssl`. An LLM provider key is needed only for chat.

```bash
git clone https://github.com/ShrinivasanT/Cerebrus
cd Cerebrus
./scripts/setup.sh
```

`setup.sh` creates `.env`, generates every empty secret, starts the stack, runs migrations, creates a demo Drive source and runs the smoke test. It never overwrites values you already set. The first run stops at the LLM check: add a provider key to `.env` and run it again.

Then open http://localhost:3000 and sign in with `BOOTSTRAP_ADMIN_EMAIL` and the `BOOTSTRAP_ADMIN_PASSWORD` from `.env`.

**Demo mode is the default.** Cerebrus indexes a built-in fictional company Drive with fake embeddings, and Telegram, tools and answers run in fake mode, so you can try everything from a terminal without spending money:

```bash
make brain-status                                 # 7 documents indexed, 2 skipped
make link-code WHO=alice@demo.test                # one-time code for a demo persona
make chat FROM=1001 MSG="/link XXXXX-XXXXX"       # link the fake Telegram user
make chat FROM=1001 MSG="robot arm gripper torque"  # cited answer from the demo Drive
```

To connect your own Drive, a real Telegram bot, LLM keys and Composio, see [Configuration](https://shrinivasant.github.io/Cerebrus/guide/configuration.html).

## How it works

```
Telegram ──► Event Receiver ──► RabbitMQ ──► Agent ──► Brain ──► Postgres + pgvector
Google Drive ──► Event Receiver ──► RabbitMQ ──► Brain workers ──► MinIO (raw files)
                         LLM Gateway (LiteLLM) ──► OpenAI / Anthropic / Gemini
```

1. **Ingestion.** When a file changes in Drive, the brain workers fetch it with its permissions, then chunk, embed and store it with its access rules.
2. **Query.** A user messages the bot. The policy module builds their access context, so search returns only chunks they may see.
3. **Answer.** The agent reasons over those chunks through the LLM gateway, checks every citation against the allowed set, then replies.

| | Rule |
| --- | --- |
| R1 | Access requires both the source ACL and the admin policy to allow it. |
| R2 | Automation can only tighten access. Widening it needs an explicit admin rule. |
| R3 | Filtering happens before retrieval, so restricted data never enters the LLM context. |
| R4 | User-level tools act with the user's own credentials; org-level tools use one shared account, gated by tool policies, and every write needs the user's approval. |
| R5 | The system never reveals that restricted content exists. |

Two independent layers enforce this: SQL predicates in every query, and Postgres row-level security on a read-only role. There is no admin bypass. `make test-access` must pass before any merge. Details: [Access control](https://shrinivasant.github.io/Cerebrus/guide/access-control.html).

## Docs

The documentation lives in [`docs/`](docs/) and is published with GitHub Pages.

- [Getting started](https://shrinivasant.github.io/Cerebrus/guide/)
- [Using Cerebrus](https://shrinivasant.github.io/Cerebrus/guide/using.html): dashboard, user portal, the bot, approvals
- [Access control](https://shrinivasant.github.io/Cerebrus/guide/access-control.html)
- [Configuration](https://shrinivasant.github.io/Cerebrus/guide/configuration.html): Google, LLM keys, Telegram, Composio
- [Development](https://shrinivasant.github.io/Cerebrus/guide/development.html): layout, make targets, plug-ins, ports
- [Architecture](https://shrinivasant.github.io/Cerebrus/guide/architecture.html)

## Development

```bash
make up              # build and start everything
make lint            # ruff + format check + mypy (strict)
make test            # unit tests
make test-access     # access-control suite
make test-dashboard  # dashboard typecheck and tests
make dashboard-dev   # dashboard dev server on :3000
```

Data sources implement `Connector` (`packages/connectors/`) and chat channels implement `ChannelAdapter` (`packages/channels/`). Register the new one in its package's registry and admins can switch it on in the dashboard.

## Status

Early. The fake modes run end to end and `make smoke` covers signup, onboarding, a cited answer, usage and traces. Real Telegram polling works. Live Composio and personal Google Drive need your own keys and OAuth clients. Google Workspace (service account) mode is tested against fakes but not yet against a live domain.

## License

[Apache 2.0](LICENSE)
