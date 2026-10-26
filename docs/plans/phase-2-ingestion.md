# Phase 2 — Ingestion (Google Drive): implementation plan

> **How to use this file.** It is a self-contained brief for a Claude Code session. Start the
> session with: *"Implement docs/plans/phase-2-ingestion.md, milestone by milestone."* Everything
> below the line is written to that session.

---

## 0. Your mission

You are implementing **Phase 2 — Ingestion** of Company Brain (repo: Cerebrus). Phase 1 is done
and working. Phase 2 gets company data into the brain: Google Drive files are fetched together
with their permissions, stored raw in MinIO, parsed, chunked, embedded, optionally run through
entity extraction, and written to Postgres. Every chunk is tied to a document that carries its
ACL and its classification level.

**Phase 2 is done when** the demo Drive corpus (and, once the user sets it up, the user's real
Drive) is fully indexed. Every document must have its ACL and classification level. Edits,
deletes and permission changes must show up again in the index, and none of it may need a
real LLM call or a Google account to test.

Search over HTTP and enforcing permissions at query time are **Phase 3**. Do not build a
user-facing search endpoint in this phase (see §9).

### Read these first (in order)
1. `README.md` and `docs/phases.md`: product, access rules R1–R5, phase scope.
2. `docs/architecture.html`, Flow A (ingestion). Extract the text if you need to; it is a styled page.
3. `packages/common/src/cb_common/`: `queue.py`, `health.py`, `settings.py`, `logging.py`, `models/brain.py`.
4. `packages/connectors/src/cb_connectors/`: the interface you will evolve.
5. `infra/postgres/init/01-init.sh`, `infra/postgres/migrations/brain/versions/0001_brain_schema.py`.
6. `services/control-plane/` as the reference for code style, routers, audit, tests and Dockerfile.
7. `docker-compose.yml`, `Makefile`, `scripts/setup.sh`, `scripts/smoke_test.py`, `.github/workflows/ci.yml`.

---

## 1. Ground rules (non-negotiable)

### Protecting the user's API key and money
The user is a student paying for their own LLM key.
- **Never make a real LLM or embedding call** unless the user explicitly asks in chat. That covers
  tests, the smoke test, scripts and manual curl. Do not call `/admin/llm/test`.
- All unit and integration tests use `FakeEmbedder` / `FakeExtractor`. Exactly **one** live test
  exists (§8.4). It is skipped unless `LIVE_LLM=1` is set, and you never set it yourself.
- When you run `./scripts/setup.sh` or `make smoke`, run them with `SMOKE_SKIP_LLM=1`.
- Defaults in `.env.example` are `EMBEDDINGS_BACKEND=fake` and `ENTITY_EXTRACTION_ENABLED=false`.
  Switching to real embeddings is a deliberate user action, and it is documented.
- The brain's LiteLLM virtual key is created with a hard budget (§5.6). The gateway refuses
  calls once the budget is spent.

### Protecting the user's data and secrets
- Never print, log or echo secret values, tokens, OAuth credentials, document text or chunk text
  in logs. Log ids, counts, mime types and error *types*, as Phase 1 does.
- Google credential files live in `./secrets/` (already gitignored) and are mounted read-only.
  Never commit them or read them into chat.
- Document content is **untrusted data**. In entity extraction it is passed to the model as data,
  and the model's output is validated by a schema. It can never change behaviour.

### Access-control invariants (from README; cite by id in code comments where relevant)
- **R1** source ACL **and** admin policy. In Phase 2 your job is to store the ACL faithfully and
  completely; policy enforcement is Phase 3.
- **R2** automation only tightens. Wherever ingestion has to guess (ACL can't be read, link-only
  sharing, unknown principal), choose the **narrower** option (§4.4).
- **R3 / R5** no unfiltered content path may leave the brain. No HTTP endpoint in Phase 2 returns
  chunk or document text.

### Engineering conventions (match the Phase 1 code)
- Python 3.12, uv workspace, `ruff` (line length 100) and **strict mypy**. `make lint` and `make test`
  must pass at the end of every milestone.
- Async everywhere. Run blocking libraries (MinIO client, parsers, google-auth refresh) through
  `asyncio.to_thread`.
- Settings subclass `cb_common.settings.CommonSettings`, are loaded with `load_settings` and fail fast.
- Structured logs via `cb_common.logging`. Trace ids flow through `MessageEnvelope.trace_id`.
- Hand-written Alembic migrations (no autogenerate), and SQLAlchemy models kept in sync with them.
- Comment density, naming and docstring style should match `services/control-plane`.
- Mark future work with `TODO(phase-N)` comments.
- Integration tests carry `pytestmark = pytest.mark.integration` and read `TEST_*` env vars
  (extend `scripts/test_env.sh`).
- **Do not commit or push unless the user asks.**

---

## 2. Decisions already made (do not re-open)

| Topic | Decision |
| --- | --- |
| Google access | **Call the Google APIs directly** (httpx + `google-auth`). **Not Composio.** Composio stays in Phase 5 for per-user tools: it would route all company content through a third-party cloud, only see one account, and could not provide complete ACLs or group membership. |
| Auth modes | `GOOGLE_DRIVE_MODE` = `fake` (default) / `oauth` / `service_account`. **fake** reads an in-repo demo corpus with no Google account. **oauth** uses a personal Google account through a free Cloud project and an OAuth Desktop client, for dev and live testing. **service_account** uses domain-wide delegation for production Workspaces; implement it fully but mark it *not verified live* (the user has no Workspace). |
| Change detection | Drive **Changes API** with a stored page token. **Polling is the default** (`DRIVE_SYNC_TRIGGER=poll`, the right choice in dev without a public URL). Push webhooks via the Event Receiver are optional (`push`) and need an HTTPS `PUBLIC_BASE_URL`. |
| Entities | LLM extraction through the gateway with a cheap model (new alias `extract`), behind `ENTITY_EXTRACTION_ENABLED=false` by default, capped per document, only re-run when content changes. |
| Classification | Each source has a `default_level` plus admin folder rules (`folder_id → level`). **Most specific (nearest ancestor) wins.** If nothing matches, the default applies. Rules are stored in `brain.sources.config` and managed through the control plane. |
| LLM testing | Fakes everywhere, plus one opt-in live embedding test (`LIVE_LLM=1`). |
| Embedding dim | Stays 1536 (`text-embedding-3-small`). Record `embedding_model` per chunk so a later model change can trigger re-embedding. |

---

## 3. Target architecture for Phase 2

```
                 (push mode only)
Google Drive ──► Event Receiver :8080 ──► RabbitMQ ingestion_jobs ──► brain-worker ──► Postgres (brain)
     ▲            verify, dedupe            ▲                           │  │  └──► MinIO (raw files)
     │                                      │                           │  └──► LLM Gateway (embedding / extract)
     └──────── Drive API (changes, files, permissions, export) ◄─────────┘
                                            │
                       brain-scheduler ─────┘  (poll changes, reconcile, group sync, watch renewal)
Control Plane ── /admin/sources ──► brain.sources (+ publishes backfill/reclassify jobs)
```

New units:

| Unit | Path | Runs as | Purpose |
| --- | --- | --- | --- |
| Google Drive connector | `packages/connectors/src/cb_connectors/google_drive/` | library | Drive client (real and fake), mapping to connector types, ACL mapping, webhook verification |
| Brain service | `services/brain/` (python pkg `brain`) | `brain-worker`, `brain-scheduler` containers (same image) | ingestion pipeline, parsers, chunker, embedder, extractor, scheduler, CLI |
| Event Receiver | `services/event-receiver/` (pkg `event_receiver`) | `event-receiver` container, port 8080 | public webhook endpoint |
| Demo corpus | `infra/demo/drive/` | data | fake Drive used by `fake` mode, tests and demos |

---

## 4. Data model and database (Milestone 1)

### 4.1 Roles: an idempotent bootstrap
`01-init.sh` only runs on an empty volume, so existing dev volumes would never get new roles. Add:
- `infra/postgres/bootstrap/roles.sh`: **idempotent**, run as the superuser. It creates any missing
  roles (`brain_worker`, `event_receiver`) and **re-applies passwords** from env on every run.
  It also sets the grants and default privileges for the `brain` schema, which resolves the
  `TODO(phase-2)` in `01-init.sh`. Use `DO $$ ... IF NOT EXISTS ... $$` and pass passwords with
  `psql -v`, never by string interpolation.
- New compose one-shot service `db-roles` (postgres image, `psql` against `postgres:5432`) that
  runs this script. `migrate` gets `depends_on: db-roles: service_completed_successfully`.
- New env vars `BRAIN_WORKER_DB_PASSWORD` and `EVENT_RECEIVER_DB_PASSWORD` (generated by `setup.sh`, hex32).
- Grants:
  - `brain_worker`: USAGE on `brain`, plus SELECT/INSERT/UPDATE/DELETE on brain tables and sequences.
  - `control_plane`: SELECT/INSERT/UPDATE on `brain.sources`, SELECT on `brain.source_sync_state`,
    and **nothing else in `brain`**.
  - `event_receiver`: USAGE on `brain`, INSERT and SELECT on `brain.webhook_receipts` only.
- Keep `01-init.sh` creating the roles too, so a fresh volume works, but let `roles.sh` be the
  source of truth for grants.

### 4.2 Migration `brain/0002_ingestion.py`
- **RLS:** keep the deny-all placeholder for everyone else. Add permissive policies
  `<table>_brain_worker_all FOR ALL TO brain_worker USING (true) WITH CHECK (true)` on
  `documents`, `chunks` and `document_acl`. Add an integration test showing that `control_plane`
  still reads 0 rows and `brain_worker` reads everything.
- `brain.documents` new columns:
  - `version text`: Drive `version` / `md5Checksum`; a change means content may have changed.
  - `parents text[] NOT NULL DEFAULT '{}'`
  - `size_bytes bigint`
  - `status text NOT NULL DEFAULT 'pending'` with a CHECK in
    (`pending`, `indexed`, `skipped`, `failed`, `deleted`)
  - `skip_reason text`, `last_error text` (error *type* and a short safe message, never content)
  - `acl_partial boolean NOT NULL DEFAULT false`
  - `acl_synced_at timestamptz`, `indexed_at timestamptz`
- `brain.document_acl`: add `role text` (Drive role, kept for audit) and
  `UNIQUE NULLS NOT DISTINCT (document_id, principal_type, principal_id)`.
- `brain.chunks`: add `embedding_model text`.
- `brain.edges.chunk_id`: change the FK to `ON DELETE CASCADE`, since an edge only exists because of its chunk.
- New tables:
  - `source_sync_state`: `source_id` PK/FK, `cursor text` (changes page token),
    `last_backfill_at`, `last_poll_at`, `last_reconcile_at`, `last_group_sync_at`,
    `documents_indexed int`, `documents_failed int`, `last_error text`, `updated_at`.
  - `drive_folders`: (`source_id`, `folder_id`) PK, `name`, `parents text[]`, `updated_at`.
    Folder ancestry cache for classification rules.
  - `drive_watch_channels`: `channel_id` PK, `source_id`, `resource_id`, `expires_at`, `created_at`.
  - `webhook_receipts`: (`channel_id`, `message_number`) PK, `received_at`. Used for dedupe,
    pruned after 7 days by the scheduler. No RLS on this table.
- Downgrade reverses everything. Update `cb_common/models/brain.py` to match (new columns and
  models) and extend `packages/common/tests/test_models.py`.

### 4.3 `brain.sources.config` shape (validated by the connector's config model)
```json
{
  "default_level": "internal",
  "folder_rules": [{"folder_id": "abc", "level": "confidential"}],
  "shared_drive_ids": []
}
```
Never put secrets in `config`. Credentials come from env and mounted files (§5.2).

### 4.4 ACL mapping rules (R2: when unsure, narrow)

| Drive permission | Stored as |
| --- | --- |
| `type=user`, `emailAddress` | `user`, lower-cased email |
| `type=group`, `emailAddress` | `group`, lower-cased email |
| `type=domain`, `allowFileDiscovery=true` | `domain`, lower-cased domain |
| `type=anyone`, `allowFileDiscovery=true` | `anyone`, NULL |
| `domain` / `anyone` with `allowFileDiscovery=false` (link-only) | **not stored** (narrower); log a counter |
| `deleted=true` or `pendingOwner` oddities | not stored |
| permissions cannot be listed (403, insufficient rights) | store only the crawling identity (OAuth user / impersonated subject) as `user`, set `acl_partial=true` |

All roles (reader, commenter, writer, owner…) grant read. Keep `role` for audit only. Inherited
shared-drive permissions arrive through `permissions.list` and are treated the same way.

---

## 5. Connector, pipeline and services

### 5.1 Evolve the `Connector` interface (Milestone 2)
The Phase 1 ABC (`backfill` / `handle_event` / `sync_acl` / `reconcile`) is a placeholder. Replace
it with primitives that let the **brain** own persistence while the connector owns the source API.
Keep the README's four capabilities (backfill, change events, ACL sync, reconciliation), and update
the README's plug-in table wording if it changes.

```python
class DocumentRef(BaseModel):          # immutable snapshot of source metadata
    source: str
    external_id: str
    title: str | None
    url: str | None
    mime_type: str | None
    modified_at: datetime | None
    version: str | None                # changes iff content may have changed
    parents: list[str] = []
    size_bytes: int | None = None
    is_folder: bool = False
    trashed: bool = False

class AclEntry(BaseModel): principal_type: Literal[...]; principal_id: str | None; role: str
class AclResult(BaseModel): entries: list[AclEntry]; partial: bool = False
class Change(BaseModel): external_id: str; removed: bool; document: DocumentRef | None
class ChangesPage(BaseModel): changes: list[Change]; next_cursor: str
class FetchedContent(BaseModel): data: bytes; mime_type: str   # export mime for native docs
class GroupMembership(BaseModel): group_id: str; member_type: Literal["user","group"]; member_id: str
class WebhookNotice(BaseModel): source_id: UUID; channel_id: str; message_number: int; state: str

class Connector(ABC):
    name: ClassVar[str]
    config_model: ClassVar[type[BaseModel]]
    def __init__(self, config: Mapping[str, Any], credentials: Any) -> None: ...
    async def start_cursor(self) -> str: ...
    def backfill(self) -> AsyncIterator[DocumentRef]: ...          # files AND folders
    async def changes(self, cursor: str) -> ChangesPage: ...
    async def get_document(self, external_id: str) -> DocumentRef | None: ...
    async def fetch(self, doc: DocumentRef) -> FetchedContent: ...
    async def sync_acl(self, doc: DocumentRef) -> AclResult: ...
    def sync_groups(self) -> AsyncIterator[GroupMembership]: ...  # default: yields nothing
    @classmethod
    def verify_webhook(cls, headers: Mapping[str, str], secret: str) -> WebhookNotice | None: ...  # default None
```
Reconciliation becomes a brain job built on `backfill()` (§5.4). Update `FakeConnector`, the
registry and the registry tests. `load_enabled` must pass the config through `config_model`, so a
bad config fails with a clear error naming the field.

### 5.2 Google Drive connector (Milestone 2)
`cb_connectors/google_drive/`:
- `client.py`: a `DriveClient` Protocol with two implementations:
  - `HttpDriveClient`: httpx against `https://www.googleapis.com/drive/v3`, credentials from
    `google-auth`. Token refresh happens in a thread.
    - Calls: `changes.getStartPageToken`, `changes.list`, `files.list`, `files.get`,
      `files.export`, `files.get?alt=media`, `permissions.list`, `channels.stop`,
      `changes.watch`, and the Admin SDK `groups.list` / `members.list`.
    - Always pass `supportsAllDrives=true` and `includeItemsFromAllDrives=true`, and request
      explicit `fields=`.
    - Retry 429 / 5xx / `rateLimitExceeded` / `userRateLimitExceeded` with exponential backoff
      and jitter, up to 5 attempts.
    - Cap concurrency with a semaphore (`GOOGLE_MAX_CONCURRENCY`, default 4).
  - `FakeDriveClient`: in-memory, loaded from `infra/demo/drive/manifest.json` (§7). It supports
    the same calls, including a real changes feed: every mutation appends to a change log and the
    page token is an index into it. It exposes `edit()`, `share()`, `unshare()`, `trash()`,
    `delete()` and `move()` for tests and the demo CLI. It can simulate 403 on `permissions.list`
    and 429 bursts for retry tests.
- `auth.py`: builds credentials by mode.
  - **oauth:** `GOOGLE_OAUTH_TOKEN_FILE` (authorized-user JSON written by
    `scripts/google_oauth_dev.py`). Scope `drive.readonly`. Group sync is unavailable.
  - **service_account:** `GOOGLE_SERVICE_ACCOUNT_FILE` with `subject=GOOGLE_ADMIN_EMAIL`. Scopes
    `drive.readonly` and `admin.directory.group.readonly`. Phase 2 crawls the files visible to the
    impersonated subject plus all shared drives (`corpora=allDrives`). Crawling every user's My
    Drive by impersonating each user is `TODO(phase-7)`; document this limit.
  - **fake:** no credentials.
- `export.py`: picks the export format for native Google types:
  - Docs → `text/markdown`
  - Sheets → xlsx (so every sheet is parsed)
  - Slides → `text/plain`
  - Drawings, Forms, Sites, shortcuts → skip with a reason
  - Google's export limit is 10 MB. Treat an export error as `skipped` with a reason.
- `acl.py`: the mapping from §4.4, as a pure function with exhaustive unit tests.
- `webhook.py`: `verify_webhook` for Drive push.
  - Channel ids are `cb-<source_id>-<random>`.
  - The channel token is `HMAC-SHA256(GOOGLE_DRIVE_WEBHOOK_TOKEN, channel_id)` in hex, compared
    with `hmac.compare_digest`. Verification is stateless, so the Event Receiver needs no DB read.
  - Use the `X-Goog-Channel-ID`, `X-Goog-Channel-Token`, `X-Goog-Resource-State` and
    `X-Goog-Message-Number` headers. The `sync` state is acknowledged and nothing is published.
- `connector.py`: `GoogleDriveConnector`, registered as `google_drive`. Its `config_model`
  validates the §4.3 shape. Level names are only checked for being non-empty strings here; the
  control plane validates them against `control.classification_levels`.
- New dependencies, added to `packages/connectors/pyproject.toml` and locked with `uv lock`:
  `google-auth`, `httpx`. Do **not** add `google-api-python-client`; it is heavy and sync-only.

### 5.3 Brain pipeline (Milestones 3–4): `services/brain/src/brain/`
- `settings.py`: `BrainSettings(CommonSettings)` with:
  - MinIO endpoint, keys and bucket
  - `EMBEDDINGS_BACKEND` (`fake` | `gateway`), `LITELLM_BRAIN_KEY`
  - `ENTITY_EXTRACTION_ENABLED`, `ENTITY_MAX_CHUNKS_PER_DOC` (default 20)
  - `GOOGLE_DRIVE_MODE` and the credential file paths
  - `DRIVE_SYNC_TRIGGER`, `DRIVE_POLL_INTERVAL_SECONDS` (60)
  - `RECONCILE_INTERVAL_HOURS` (24), `GROUP_SYNC_INTERVAL_MINUTES` (60)
  - `MAX_FILE_BYTES` (25 MB), `CHUNK_TARGET_TOKENS` (500), `CHUNK_OVERLAP_TOKENS` (50)
- `storage.py`: MinIO wrapper using the `minio` client via `to_thread`. The key is
  `sources/{source_id}/{external_id}/{sha256}`. It provides put, delete, and delete-all-for-document.
  Move `minio` from dev dependencies to the brain package's dependencies.
- `parsing/`: one parser per type behind `parse(data, mime_type) -> ParsedDocument(sections: list[Section(heading, text)])`:
  - markdown / plain / csv / json: decode as UTF-8 with replacement characters
  - PDF: `pypdf`
  - DOCX: `python-docx`
  - XLSX: `openpyxl` read-only; one section per sheet, rows rendered as `col: value` lines, capped rows
  - PPTX: `python-pptx`; one section per slide
  - unknown mime types and images → `UnsupportedType`, which marks the document `skipped`
  - Pure-Python libraries only. Do not add `unstructured` or OCR. Parsing runs in a thread with a
    timeout. Parser failures mark the document `failed` with the error type, and the job is acked
    (no infinite retries on poison files).
- `chunking.py`: deterministic splitting that respects structure: sections, then paragraphs, then
  sentences, then a hard split. The target size is `CHUNK_TARGET_TOKENS` with overlap.
  Tokens are estimated as `ceil(chars / 4)`; do **not** add tiktoken, which downloads files at
  runtime. Each chunk is prefixed with its document title and section heading for retrieval
  context. `token_count` stores the estimate.
- `embedding.py`: an `Embedder` Protocol with two implementations.
  - `GatewayEmbedder` posts to `{LITELLM_URL}/v1/embeddings` with `model="embedding"`, batches of
    64, the brain key as a Bearer token, and checks the returned dimension equals `EMBEDDING_DIM`.
  - `FakeEmbedder` returns deterministic unit vectors of size 1536 seeded from a sha256 of the
    text, so identical text gives identical vectors and tests can assert similarity ordering.
    It also counts calls and inputs, so tests can assert that nothing was re-embedded.
- `extraction.py`: an `Extractor` Protocol with two implementations.
  - `GatewayExtractor` calls model alias `extract` with JSON output. Document text is wrapped as
    data inside explicit delimiters, the system prompt says to treat it only as data, and the
    output is validated against the schema below. Invalid output is dropped and logged as a count.
    Extraction is best-effort and never fails ingestion.
  - `FakeExtractor` returns canned results.
  - Output schema: `{entities: [{name, type ∈ person|team|project|product|customer|org|other}],
    relations: [{from, to, relation}]}`.
  - Writes `entities` (upserted by type and `normalized_name`: NFKC, case-folded, whitespace
    collapsed), `entity_mentions` and `edges` (with `chunk_id`).
  - Entities never carry text beyond the name. Add a comment for Phase 3: an entity is only
    visible through mentions in chunks the user can see (R5).
- `classification.py`: `resolve_level(parents, folder_cache, rules, default)` walks the ancestors
  through `drive_folders` and returns the nearest rule's level. Guard against cycles and cap the
  depth at 50. Pure function with unit tests.
- `pipeline.py`: the job handlers. Each one is idempotent and takes a per-document advisory lock
  `pg_advisory_xact_lock(hashtextextended(source_id || ':' || external_id, 0))`.
  - `upsert_document(source_id, ref)`:
    1. Folders: update `drive_folders` and stop.
    2. Trashed: treat as delete.
    3. Sync the ACL every time; this is cheap and does not re-embed.
    4. Resolve the classification level.
    5. If `version` is unchanged and `status='indexed'`, update metadata, ACL and level and
       **stop**. No fetch, no embedding.
    6. Otherwise fetch the file. If it is too large, mark it `skipped`.
    7. Compute sha256. If it equals `content_hash`, mark it indexed and stop.
    8. Otherwise store in MinIO, parse, chunk and embed, then replace the chunks in one
       transaction, swapping old for new so a failure leaves the old chunks in place.
    9. Run extraction if enabled, delete the previous MinIO object, and set the status.
  - `delete_document`: delete the chunks (mentions and edges cascade), the ACL rows and the MinIO
    objects, then set `deleted_at` and `status='deleted'`. Keep the row for audit.
  - `poll_changes(source_id)`: take a session-level advisory lock per source so only one runs at a
    time. Read the cursor, page through `changes()`, enqueue `document.upsert` / `document.delete`
    jobs, and save the new cursor **after** enqueueing (at-least-once delivery).
  - `backfill(source_id)`: **get the start cursor first**, then enumerate `backfill()` (folders
    first), enqueue an upsert per item, then save the cursor. Changes made during the backfill are
    therefore replayed and not lost.
  - `reconcile(source_id)`: run a full `backfill()` listing, soft-delete every live document whose
    id was not seen, enqueue upserts for version or ACL drift, and prune orphan entities that have
    no mentions.
  - `reclassify(source_id)`: re-resolve the level for all documents of a source; no fetching.
    Triggered when the control plane changes the rules.
  - `sync_groups(source_id)`: service_account mode only. Replace `principal_groups` for the source
    domain inside one transaction. Nested groups are stored as `member_type='group'`; expansion
    happens in Phase 3. In oauth or fake mode it is a no-op with a log line.
- `jobs.py`: the job types on the existing `ingestion_jobs` queue, carried in
  `MessageEnvelope.type` with typed pydantic payloads:
  `source.backfill`, `source.poll_changes`, `source.reconcile`, `source.reclassify`,
  `source.sync_groups`, `document.upsert`, `document.delete`.
  Unknown types are logged and acked. Expected errors (unsupported type, 404 gone, file too large)
  are recorded on the document and acked. Unexpected errors raise, so the existing retry → DLQ path
  in `cb_common.queue` applies. Update `brain.source_sync_state` counters and `last_error`.
- `worker.py`: consumes `ingestion_jobs` with a bounded prefetch, and serves `/healthz` and
  `/readyz` on internal port 8001 using `cb_common.health.build_health_router` (checks: db, queue,
  minio, plus gateway when `EMBEDDINGS_BACKEND=gateway`).
- `scheduler.py`: one asyncio loop that takes a Postgres advisory lock as leader, so it is safe if
  started twice. For every enabled source it publishes:
  - `source.poll_changes` every `DRIVE_POLL_INTERVAL_SECONDS` (poll mode, or as a safety net in push mode)
  - `source.reconcile` and `source.sync_groups` on their intervals
  - a backfill when a source has no cursor yet

  It also renews push channels before `expires_at` and prunes `webhook_receipts` older than 7 days.
  Expose the same health endpoints.
- `cli.py` (`python -m brain.cli`): `backfill <source>`, `poll <source>`, `reconcile <source>`,
  `status`, and `search-debug "<query>"`.
  - `search-debug` is the only search in Phase 2. It is **CLI-only**, runs as `brain_worker`, and
    prints document titles, ids and scores, **never chunk text**. It is a hybrid of vector cosine
    and `ts_rank` fused with RRF, and exists to prove "Drive documents are searchable".
  - Put the query in `brain/search.py` so Phase 3 can wrap it with ACL filtering.
- Dockerfile mirrors the control plane's (uv sync `--package brain`, non-root user). One image,
  two commands.

### 5.4 Event Receiver (Milestone 5): `services/event-receiver/src/event_receiver/`
- FastAPI with `TraceIdMiddleware` and the health router (checks: db, queue).
- `POST /webhooks/{connector}`:
  1. Look up the connector class in the registry. Unknown connector → 404.
  2. Call `verify_webhook(headers, secret)`. Invalid → **401 with an empty body**, and log only
     the reason category.
  3. Insert into `webhook_receipts` with ON CONFLICT DO NOTHING. If it was a duplicate, return 200
     and publish nothing.
  4. Publish `source.poll_changes {source_id}`. Duplicate polls are harmless because the poll
     takes a per-source lock and reads the cursor.
  5. Always answer 200 quickly. Google retries on failure.
- Body size cap: 64 KB (Drive notifications have empty bodies). Rate limit with slowapi per IP.
  No `/docs` outside development.
- Runs as the `event_receiver` DB role. Compose publishes `8080:8080`.

### 5.5 Control plane additions (Milestone 6)
New router `/admin/sources`, admin only, every write audited with `record_audit`.
Model it on `routers/policies.py`.
- `GET /admin/sources`, `GET /admin/sources/{id}`: return config plus sync state from
  `source_sync_state`. Never return document data.
- `POST /admin/sources`: `{type, name, config, enabled}`. `type` must be in the connector
  registry, `config` is validated by the connector's `config_model`, and every level in
  `default_level` and `folder_rules` must exist in `control.classification_levels` (422 otherwise).
- `PATCH /admin/sources/{id}`: if `default_level` or `folder_rules` changed, publish
  `source.reclassify`. If it changed to enabled, publish `source.backfill`.
- `POST /admin/sources/{id}/sync`: publish `source.backfill` and return 202.
- `POST /admin/sources/{id}/reconcile`: publish `source.reconcile` and return 202.
- The control plane gains `cb-connectors` as a dependency and a `QueueClient` in its lifespan.
- Tests follow `test_admin_policies.py`, including route-guard coverage
  (`test_route_guards.py`) and audit coverage (`test_audit_coverage.py`).

### 5.6 LLM gateway changes
- `services/llm-gateway/render_config.py`: add the alias `extract` ← `EXTRACTION_MODEL`.
  When unset, skip it with the existing log pattern. Extend its tests: create
  `services/llm-gateway/tests/` if needed and add it to `testpaths`.
- `scripts/llm_virtual_key.sh`: generalize it to create named keys idempotently.
  - `control-plane`, as today.
  - `brain`, with `models: ["embedding","extract"]`, `max_budget` from `BRAIN_LLM_BUDGET_USD`
    (default `1.0`) and `budget_duration: "30d"`.
  - Store the brain key as `LITELLM_BRAIN_KEY` in `.env`. Never print key values.

---

## 6. Compose, config, scripts and CI (alongside each milestone)

- `docker-compose.yml`:
  - Add `db-roles`, `brain-worker`, `brain-scheduler` and `event-receiver`. All are on the
    `internal` network with healthchecks.
  - Workers depend on `migrate` (completed), `minio-init`, `rabbitmq` and `llm-gateway`.
  - Mount `./secrets` read-only at `/run/secrets` in the brain containers only.
  - The Makefile `WAIT` target must still bring up the whole stack. Wait on `control-plane` and
    the new services.
- `.env.example`, under the existing Phase 2 heading, documents every new var with a comment:
  `BRAIN_WORKER_DB_PASSWORD`, `EVENT_RECEIVER_DB_PASSWORD` (generated),
  `LITELLM_BRAIN_KEY` (generated by setup), `BRAIN_LLM_BUDGET_USD=1.0`,
  `EMBEDDINGS_BACKEND=fake`, `ENTITY_EXTRACTION_ENABLED=false`, `EXTRACTION_MODEL=`,
  `GOOGLE_DRIVE_MODE=fake`, `DRIVE_SYNC_TRIGGER=poll`, `GOOGLE_OAUTH_CLIENT_FILE`,
  `GOOGLE_OAUTH_TOKEN_FILE`, `GOOGLE_SERVICE_ACCOUNT_FILE`, `GOOGLE_ADMIN_EMAIL`,
  `GOOGLE_DRIVE_WEBHOOK_TOKEN` (generated), and `MAX_FILE_BYTES`.
- `scripts/setup.sh`: generate the new secrets, call the generalized virtual-key script, and in
  `fake` mode **create the demo source** if none exists (through the API using the bootstrap
  admin, or the brain CLI) and trigger a backfill.
- `scripts/google_oauth_dev.py`: the installed-app loopback OAuth flow using
  `GOOGLE_OAUTH_CLIENT_FILE`. It writes the authorized-user JSON to `GOOGLE_OAUTH_TOKEN_FILE`
  with mode 0600 and never prints the token. You write it; **the user runs it**, since it needs
  their browser and consent.
- `scripts/demo_drive.py`: mutates the fake Drive (edit, share, unshare, trash, move) so the
  change flow can be demonstrated. The fake corpus state lives in a small JSON overlay in a
  docker volume.
- `scripts/smoke_test.py` gains these checks:
  - event-receiver `/healthz`
  - brain-worker and scheduler `/readyz`
  - **demo ingestion** (fake mode only, otherwise SKIP): the demo source reaches the expected
    indexed and skipped counts within 60 s, `search-debug` returns the expected top document,
    and the `control_plane` role sees 0 chunks
  - an unsigned webhook returns 401
- `scripts/test_env.sh`: export `TEST_BRAIN_DATABASE_URL`, `TEST_MINIO_*` and so on.
  `docker-compose.test.yml` publishes MinIO's API on `127.0.0.1` for integration tests.
- `Makefile`: `make demo-ingest`, `make brain-status`, and `make oauth-dev` (runs the OAuth script).
- Root `pyproject.toml`:
  - workspace members `services/brain` and `services/event-receiver`
  - `[tool.uv.sources]`
  - ruff `known-first-party`
  - mypy `files` and `mypy_path`, plus `ignore_missing_imports` overrides for untyped libraries
    (`pypdf` and the others only if needed)
  - `testpaths`
- CI: the integration job sets `EMBEDDINGS_BACKEND=fake`, `GOOGLE_DRIVE_MODE=fake`,
  `SKIP_LLM_CHECK=1` and `SMOKE_SKIP_LLM=1`. No secrets are needed.

---

## 7. Demo corpus (`infra/demo/drive/`)

A small, realistic fake company ("Acme Robotics", domain `demo.test`) that exercises every path.
`manifest.json` lists folders and files with id, name, mime type, parents, version, permissions
and either a content file path or a native type. The files live alongside it and stay small
(the corpus is under about 300 KB in total).

| Item | Type | Folder | Sharing | Purpose |
| --- | --- | --- | --- | --- |
| Engineering/ | folder | root | group `eng@demo.test` | folder-rule target (`internal`) |
| HR/ | folder | root | group `hr@demo.test` | folder rule → `confidential` |
| HR/Payroll/ | folder | HR | user `cfo@demo.test` | nested rule → `restricted` (most specific wins) |
| Robot arm design doc | Google Doc (markdown) | Engineering | group eng | normal index |
| Onboarding guide | DOCX | root | domain `demo.test` (discoverable) | domain ACL |
| Q3 roadmap | Google Slides (text) | Engineering | users + group | multi-principal |
| Salary bands | Google Sheet (xlsx) | HR/Payroll | user cfo | restricted level, multi-sheet |
| Public press kit | PDF | root | anyone (discoverable) | `anyone` ACL |
| Link-only notes | plain text | root | anyone, link-only | **must not store** the anyone grant |
| Locked vendor contract | PDF | root | 403 on permissions.list | `acl_partial=true` |
| Logo | PNG | root | domain | `skipped: unsupported type` |
| Old draft | Google Doc | Engineering | group eng, trashed | treated as deleted |
| Shortcut / Form | native | root | domain | skipped with reason |

Generate the binary fixtures (PDF, DOCX, XLSX, PPTX) **once** with a committed script
(`infra/demo/drive/build_fixtures.py`) and commit the outputs, so tests don't need generator
libraries at runtime. Keep the text bland and clearly fictional.

---

## 8. Testing strategy

### 8.1 Unit tests (no services; `make test`)
- ACL mapping: every row of §4.4.
- Classification resolver: nearest ancestor, nested override, cycles, depth cap, default.
- Each parser on the demo fixtures. Unsupported types. A corrupt PDF gives `failed` and is not retried.
- Chunker: determinism, overlap, heading prefix, no empty chunks, a very long single paragraph.
- `HttpDriveClient` against `httpx.MockTransport` with hand-written JSON shaped like Google's
  documented responses: pagination, `fields`, retries on 429/5xx with backoff (patch sleep),
  export vs `alt=media` selection, 403 on permissions giving a partial result.
- `FakeDriveClient` changes feed semantics.
- Webhook verification: valid, wrong token, missing headers, `sync` state, timing-safe compare used.
- `GatewayEmbedder` and `GatewayExtractor` against `MockTransport`: batching, dimension check,
  malformed JSON dropped, prompt keeps document text inside delimiters.
- Job routing: unknown type acked, expected errors acked, unexpected errors raise.
- Connector config validation and the registry.
- `render_config` `extract` alias.

### 8.2 Integration tests (`make test-integration`; fake Drive, fake embedder)
- Migration up/down/up for `brain` 0002. RLS: `control_plane` sees 0 rows in
  documents/chunks/acl, `brain_worker` sees all, `event_receiver` can only insert receipts.
- Full backfill of the demo corpus. Assert the expected statuses, levels, ACL rows
  (including the link-only and partial cases), the chunk count > 0 for indexed docs, MinIO objects
  present, and the folder-rule levels.
- Content edit re-indexes only that document; the `FakeEmbedder` input count delta equals the
  new chunks.
- **A permission-only change updates the ACL with zero embedding calls.**
- **Unchanged version → zero fetches and zero embeddings.**
- Trash and delete remove chunks and MinIO objects and set `deleted_at`. Reconcile catches a
  deletion that was never delivered as a change.
- Folder rule change → reclassify updates levels without re-embedding.
- A change made during backfill is not lost (cursor taken first).
- Concurrency: the same document upserted twice in parallel ends with one consistent chunk set.
- Poison message goes to the DLQ after retries; a parser failure is recorded and not retried.
- Event receiver: a signed notice publishes once, the duplicate message number publishes nothing,
  an invalid signature gets 401.
- Control plane `/admin/sources`: validation, audit rows, jobs published.
- Scheduler leader lock: two instances, only one publishes.
- `search-debug` ranks the expected document first for a few queries (the fake embedder is
  deterministic, and full-text search carries real signal).

### 8.3 Smoke
Extend `scripts/smoke_test.py` as described in §6. It must pass with `SMOKE_SKIP_LLM=1`.

### 8.4 Opt-in live tests (never run them yourself)
- `services/brain/tests/test_live_embedding.py`, marked `live`, skipped unless `LIVE_LLM=1`.
  It embeds **two short strings** through the real gateway and asserts the dimension and that the
  two vectors are not equal. That is the entire live LLM surface.
- `services/brain/tests/test_live_drive.py`, skipped unless `LIVE_DRIVE=1` and the OAuth token
  file exists. It lists one page of files and one file's permissions. No embedding.
- Register the `live` marker. The default `addopts` excludes it alongside `integration`.

---

## 9. Out of scope for Phase 2 (leave `TODO(phase-N)` where it fits)
- Any HTTP endpoint that searches or returns document or chunk text (Phase 3, with ACL filtering).
- Policy evaluation, AccessContext building, nested group expansion and RLS based on
  `app.current_user_id` (Phase 3).
- Telegram, agent, Composio (Phases 4–5). The dashboard UI (Phase 6).
- Moving provider keys and Google credentials into the secrets vault (Phase 6).
- Impersonating every Workspace user to crawl all My Drives, OCR, and image understanding (later).

---

## 10. Milestones (do them in order; each ends with `make lint && make test` green)

1. **DB foundation:** `roles.sh` and the `db-roles` service, brain migration 0002, model updates,
   RLS and grant integration tests, the new env vars and `setup.sh` generation.
2. **Connector:** the new interface, the updated fake and registry, the `google_drive` package
   (client real + fake, auth, ACL, export, webhook, config), the demo corpus and fixture
   builder, and the unit tests.
3. **Pipeline core:** settings, storage, parsers, chunker, embedders, classification, upsert and
   delete handlers, with unit tests.
4. **Jobs and services:** job routing, poll, backfill, reconcile, reclassify and group sync, the
   worker and scheduler with health endpoints, the CLI and `search-debug`, the Dockerfile and
   compose services, and the integration tests in §8.2 (except the event receiver and control
   plane ones).
5. **Event Receiver:** the service, compose, push channel creation and renewal in the scheduler
   (`push` mode), and its tests.
6. **Control plane sources API:** router, schemas, queue publishing, audit, and tests.
7. **Entity extraction:** the `extract` alias, the extractor and its persistence, the per-document
   cap, flag-off by default, and tests with `FakeExtractor`.
8. **Ops and docs:** the generalized virtual-key script with budget, `google_oauth_dev.py`,
   `demo_drive.py`, smoke test, Makefile, CI, `.env.example`, `docs/third-party-setup.md`
   (§11), README updates (layout, ports, quick start for demo mode), and the `docs/phases.md`
   Phase 2 status.

After milestone 8, run the full stack once:

```bash
SMOKE_SKIP_LLM=1 ./scripts/setup.sh
```

Then run `make test-integration`, and report the exact pass/fail/skip counts to the user.

---

## 11. `docs/third-party-setup.md`: Google section (write for a student; no paid account needed)

**A. Demo mode (default, nothing to set up).** `GOOGLE_DRIVE_MODE=fake` indexes the built-in
Acme Robotics corpus. Use `scripts/demo_drive.py` to simulate edits and sharing changes.

**B. Your own Google Drive (free, personal Gmail is fine).**
1. Go to console.cloud.google.com and create a project. No billing is needed for the Drive API at
   this volume.
2. Under APIs & Services → Library, enable the **Google Drive API**.
3. On the OAuth consent screen, choose **External**, keep it in **Testing**, and add your own
   Gmail as a **test user**. Add the scope `.../auth/drive.readonly`.
4. Under Credentials, create an **OAuth client ID** of type **Desktop app**, download the JSON to
   `secrets/google-oauth-client.json` and set `GOOGLE_OAUTH_CLIENT_FILE`.
5. Run `make oauth-dev`. A browser opens; approve the request. The token is saved to
   `secrets/google-oauth-token.json`.
6. Set `GOOGLE_DRIVE_MODE=oauth`, restart the brain services, and create a source
   (`POST /admin/sources`, type `google_drive`). A backfill starts automatically.
7. Limitations:
   - In **Testing** status, Google expires refresh tokens after **7 days**; re-run
     `make oauth-dev` when ingestion starts failing with auth errors.
   - There is no group sync.
   - Only files your account can see are indexed.
8. Real embeddings are optional and cost money. To use them, set `EMBEDDINGS_BACKEND=gateway`.
   The brain key's budget (`BRAIN_LLM_BUDGET_USD`, default $1/30 days) caps spending. A small
   personal Drive costs cents with `text-embedding-3-small`.

**C. Google Workspace (production; requires a Workspace admin).** Create a service account with
domain-wide delegation. The admin authorizes its client id for `drive.readonly` and
`admin.directory.group.readonly`. Set `GOOGLE_SERVICE_ACCOUNT_FILE`, `GOOGLE_ADMIN_EMAIL` and
`GOOGLE_WORKSPACE_DOMAIN`, and set `GOOGLE_DRIVE_MODE=service_account`. State plainly that this
mode is implemented and tested against fakes but **not yet verified against a live Workspace**.

**D. Push notifications (optional).** These need a public HTTPS URL (for example a tunnel such as
Cloudflare Tunnel or ngrok) in `PUBLIC_BASE_URL` and `DRIVE_SYNC_TRIGGER=push`. Polling keeps
running as a safety net. Check Google's current Drive push-notification docs for any
domain-verification requirement before relying on it.

---

## 12. Definition of done (check every box before reporting)
- [ ] `make lint` and `make test` are green, and `make test-integration` is green against a fresh
      `docker compose down -v` stack.
- [ ] `SMOKE_SKIP_LLM=1 ./scripts/setup.sh` on a fresh clone ends with the demo corpus indexed and
      every smoke check PASS or SKIP.
- [ ] No real LLM, embedding or Google call was made during development (state this in the final report).
- [ ] The `control_plane` role cannot read any document, chunk or ACL row; this is proven by a test.
- [ ] Link-only and unreadable-ACL cases are stored narrowly (R2); this is proven by tests.
- [ ] Unchanged files and permission-only changes cause zero embedding calls; this is proven by tests.
- [ ] No HTTP route returns document or chunk text.
- [ ] README, `docs/phases.md`, `.env.example` and `docs/third-party-setup.md` are updated.
- [ ] The final report to the user lists: what was built, test counts, anything not verified live
      (OAuth mode, service account mode, push mode, real embeddings), and the exact steps for the
      user to try OAuth mode on their own Drive.
