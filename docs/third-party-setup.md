# Third-party setup

Everything outside this repo that Company Brain needs, in the order you will want it. Nothing here
is required to try the system: **demo mode (section A) works with no accounts at all.**

From Phase 6, most credentials below (LLM provider keys, the Telegram bot token, Composio key, Google Drive token or service-account JSON) can be entered in the admin dashboard (http://localhost:3000) instead of `.env`. A value saved there takes precedence and applies within about 30 seconds without a restart; `.env` stays as the fallback. The dashboard never shows a saved secret again.

Never commit credential files. `secrets/`, `.env` and `*service-account*.json` are gitignored.

## Google Drive (Phase 2)

### A. Demo mode (default, nothing to set up)

`GOOGLE_DRIVE_MODE=fake` indexes the built-in Acme Robotics corpus (`infra/demo/drive/`). It
uses fake embeddings, so it costs nothing and needs no internet access. `./scripts/setup.sh`
creates a source called **Demo Drive** and starts its first backfill.

```bash
make brain-status                                  # indexed / skipped / failed counts
make demo-drive ARGS="list"                        # file ids you can play with
make demo-drive ARGS="edit doc_robot_arm 'Gripper torque is now 12 Nm'"
make demo-drive ARGS="share pdf_press_kit anyone --link-only"
make demo-drive ARGS="trash doc_robot_arm"
```

`scripts/demo_drive.py` simulates edits and sharing changes in the fake Drive. The scheduler
notices them on its next poll (`DRIVE_POLL_INTERVAL_SECONDS`, 60 s by default). Run
`make demo-ingest` to queue a fresh backfill of the demo source by hand.

### B. Your own Google Drive (free, a personal Gmail is fine)

1. Go to [console.cloud.google.com](https://console.cloud.google.com) and create a project. No
   billing is needed for the Drive API at this volume.
2. Under **APIs & Services → Library**, enable the **Google Drive API**.
3. On the **OAuth consent screen**, choose **External**, keep it in **Testing**, and add your own
   Gmail as a **test user**. Add the scope `.../auth/drive.readonly`.
4. Under **Credentials**, create an **OAuth client ID** of type **Desktop app**. Download the JSON
   to `secrets/google-oauth-client.json` (or point `GOOGLE_OAUTH_CLIENT_FILE` at it).
5. Run `make oauth-dev`. A browser opens; approve the request. The token is saved to
   `secrets/google-oauth-token.json` (mode 600) and is never printed.
6. Set `GOOGLE_DRIVE_MODE=oauth` in `.env`, restart the brain services
   (`docker compose up -d brain-worker brain-scheduler`), and create a source:
   `POST /admin/sources` with type `google_drive`, `enabled: true`. A backfill starts
   automatically.
7. Limitations:
   - In **Testing** status, Google expires refresh tokens after **7 days**. Re-run
     `make oauth-dev` when ingestion starts failing with auth errors.
   - There is no group sync in this mode.
   - Only files your account can see are indexed.
8. Real embeddings are optional and cost money. To use them, set `EMBEDDINGS_BACKEND=gateway`
   (and an LLM provider key plus `EMBEDDING_MODEL`). The brain key's budget
   (`BRAIN_LLM_BUDGET_USD`, default $1 per 30 days) caps spending. A small personal Drive costs
   cents with `text-embedding-3-small`.

### C. Google Workspace (production; needs a Workspace admin)

Create a service account with domain-wide delegation. The admin authorizes its client id for the
scopes `drive.readonly` and `admin.directory.group.readonly`. Put the key at
`secrets/google-service-account.json`, then set `GOOGLE_SERVICE_ACCOUNT_FILE`,
`GOOGLE_ADMIN_EMAIL` and `GOOGLE_WORKSPACE_DOMAIN`, and `GOOGLE_DRIVE_MODE=service_account`.

This mode is implemented and tested against fakes but **not yet verified against a live
Workspace**. Treat it as unproven until you have run it on a test domain.

### D. Push notifications (optional)

Push needs a public HTTPS URL, for example a tunnel from Cloudflare Tunnel or ngrok, in
`PUBLIC_BASE_URL`, and `DRIVE_SYNC_TRIGGER=push`. Google calls the event receiver at
`/webhooks/google_drive` (port 8080). Polling keeps running as a safety net. Check Google's
current Drive push-notification docs for any domain-verification requirement before relying on it.

## Google sign-in (OIDC)

Create an **OAuth client ID** of type **Web application** in the same Cloud project, with
`http://localhost:3000/api/auth/google/callback` as an authorized redirect URI, that is
`DASHBOARD_URL/api/auth/google/callback` (adjust `DASHBOARD_URL` for your real address). Google
sign-in now redirects through the dashboard, and the old `http://localhost:8000/auth/google/callback`
URI is no longer used. Put the client id and secret in `OIDC_CLIENT_ID` and `OIDC_CLIENT_SECRET`, and set your domain in
`GOOGLE_WORKSPACE_DOMAIN`.

## LLM providers

Set at least one of `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` in `.env`, plus
`DEFAULT_CHAT_MODEL` in LiteLLM `provider/model` form (for example `anthropic/claude-sonnet-5-5`).
`make smoke` calls the model once; set `SMOKE_SKIP_LLM=1` to skip it.

## Telegram (Phase 4)

Not needed for the demo: the default `TELEGRAM_MODE=fake` talks to the bot with `make chat` and
needs no Telegram account (see the README, "Use the bot").

To use a real bot:

1. Open [@BotFather](https://t.me/BotFather), send `/newbot`, and follow the prompts. Copy the
   token into `TELEGRAM_BOT_TOKEN` in `.env`. Treat it like a password.
2. The bot only answers direct messages. Messages in groups are ignored, so leave BotFather's
   group settings as they are. Each person messages the bot privately.
3. Choose a mode with `TELEGRAM_MODE`:
   - **`polling`** (simplest): the channel-gateway asks Telegram for updates. No public URL needed.
     `TELEGRAM_POLL_TIMEOUT` sets the long-poll length in seconds (default 25).
   - **`webhook`**: Telegram pushes updates to the event receiver at
     `EVENT_RECEIVER_PUBLIC_URL/webhooks/telegram`. Expose port 8080 over HTTPS (in development, a
     tunnel such as ngrok or Cloudflare Tunnel), set `EVENT_RECEIVER_PUBLIC_URL` to that URL, and
     keep the generated `TELEGRAM_WEBHOOK_SECRET`: Telegram sends it back on every call and the
     receiver rejects anything else. The gateway registers the webhook at startup.
4. Restart the services that read the new values:
   `docker compose up -d channel-gateway event-receiver`.
5. Link your account: create a one-time code (`POST /me/link-codes` on the control plane, or
   `make link-code WHO=alice@demo.test` for a demo persona) and send `/link CODE` to the bot.
   Unlinked users get Public answers only.

Agent answers are extractive by default (`AGENT_LLM_BACKEND=fake`). `AGENT_LLM_BACKEND=gateway`
calls your chat model through the LiteLLM gateway, spends money, and is capped by
`AGENT_LLM_BUDGET_USD`.

## Composio (Phase 5)

Not needed for the demo: the default `COMPOSIO_MODE=fake` has no accounts and no network. Try it
with `make chat` and `make approve` (see the README, "Take actions").

**Live mode acts on real accounts.** An approved action really sends the email, creates the
calendar event or opens the GitHub issue, as the person who approved it. Try it on a test account
or a scratch repo first.

1. Sign up at [composio.dev](https://composio.dev) and create an API key in the dashboard. Put it
   in `COMPOSIO_API_KEY` in `.env`. Treat it like a password.
2. Sign-in to Gmail, Google Calendar and GitHub uses Composio-managed OAuth: there are no OAuth
   clients or auth configs to create yourself.
3. Set `COMPOSIO_MODE=live`. `COMPOSIO_TOOLKITS` (default `gmail,googlecalendar,github`) switches
   toolkits on or off. `COMPOSIO_CALLBACK_URL` (an https URL) is optional: where Composio sends the
   person after they connect.
4. Restart the agent: `docker compose up -d agent`.
5. In the bot, a linked user sends `/connect gmail` (or `googlecalendar`, `github`), taps the
   button, and signs in to their own account. `/connections` shows what is connected and
   `/disconnect <toolkit>` removes it.
6. For plain-language requests ("draft an email to me saying hi") also set
   `AGENT_LLM_BACKEND=gateway`. That spends money, capped by `AGENT_LLM_BUDGET_USD`. Without it,
   use `/tool SLUG {json}`.

Every write waits for the user to tap Approve. Composio has free and paid plans with usage limits;
check [composio.dev/pricing](https://composio.dev/pricing) before inviting many users.
