# Phase 2 — parallel execution: tracks, file ownership and contracts

Companion to [phase-2-ingestion.md](phase-2-ingestion.md), which holds the full design. This
file freezes the interfaces that let several agents work at the same time without
contradicting each other. **If a contract here conflicts with the plan, this file wins.**

## Waves

| Wave | Track | Files it owns (exclusively) | Depends on |
| --- | --- | --- | --- |
| 0 (done) | Contracts | `packages/connectors/src/cb_connectors/{base,fake,registry,__init__}.py`, `.../google_drive/manifest.py`, `packages/common/src/cb_common/jobs.py`, `cb_common/models/brain.py`, brain migration `0002`, `infra/postgres/bootstrap/roles.sh`, all `pyproject.toml` files, `uv.lock` | — |
| 1 | **A** Google Drive connector | `packages/connectors/src/cb_connectors/google_drive/**` (except `manifest.py`), `packages/connectors/tests/test_google_drive_*.py` | 0 |
| 1 | **B** Demo corpus | `infra/demo/**`, `tests/test_demo_corpus.py` | 0 |
| 1 | **C** Parsers and chunker | `services/brain/src/brain/parsing/**`, `services/brain/src/brain/chunking.py`, `services/brain/tests/test_parsing*.py`, `services/brain/tests/test_chunking.py` | 0 |
| 1 | **D** Embedder, extractor, classification, storage | `services/brain/src/brain/{embedding,extraction,classification,storage}.py`, `services/brain/tests/test_{embedding,extraction,classification,storage}.py` | 0 |
| 1 | **E** Event Receiver | `services/event-receiver/**` (except `pyproject.toml`) | 0 |
| 1 | **F** Control plane sources API, gateway, virtual keys | `services/control-plane/**` (except `pyproject.toml`), `services/llm-gateway/**`, `scripts/llm_virtual_key.sh` | 0 |
| 1 | **H** Ops and docs | `docker-compose.yml`, `docker-compose.test.yml`, `.env.example`, `Makefile`, `.github/**`, `scripts/{setup.sh,smoke_test.py,test_env.sh,google_oauth_dev.py,demo_drive.py}`, `infra/postgres/init/**`, `docs/third-party-setup.md`, `docs/phases.md`, `README.md` | 0 |
| 2 | **G** Pipeline and services | `services/brain/src/brain/{settings,pipeline,jobs,worker,scheduler,cli,search,health,db}.py`, `services/brain/Dockerfile`, other `services/brain/tests/**` | A, C, D |
| 3 | Integration (orchestrator) | anything; runs the Docker stack | all |

## Rules for every agent
- Edit **only** the files your track owns. If you need a change elsewhere (a contract, a dependency,
  a shared file), stop and say so in your final report; do not make it.
- **Never** call a real LLM, embedding provider or Google API. Never run Docker or `docker compose`;
  the stack is shared and the orchestrator runs it in wave 3. No network access is needed: mock
  HTTP with `httpx.MockTransport`.
- Do not add or change dependencies (`pyproject.toml`, `uv.lock`). Everything you need is already
  locked: `google-auth[requests]`, `httpx`, `pypdf`, `python-docx`, `openpyxl`, `python-pptx`,
  `minio`, `slowapi`, `fastapi`, and `google-auth-oauthlib` (dev). If something is missing, report it.
- Run checks **scoped to your paths only**, because other agents are editing elsewhere at the same time:
  `uv run ruff check <paths>`, `uv run ruff format <paths>`, `uv run mypy <your src dirs>`,
  `uv run pytest <your test paths> -q`. Everything must pass with strict mypy.
- Integration tests (needing Postgres or RabbitMQ) may be **written** with
  `pytestmark = pytest.mark.integration`, but are not run until wave 3.
- Never log or print secrets or document/chunk text. Do not commit to git.
- Match the style of `services/control-plane`: module docstrings, comment density, naming.

## Contracts

### Connector interface: `cb_connectors.base` (done, wave 0)
`DocumentRef`, `AclEntry`, `AclResult`, `Change`, `ChangesPage`, `FetchedContent`,
`GroupMembership`, `WebhookNotice`, `SkipDocument`, and `Connector`, whose abstract methods are
`start_cursor`, `backfill`, `changes`, `get_document`, `fetch` and `sync_acl`, with defaults for
`sync_groups` and `verify_webhook`. `Connector.__init__(config, credentials)` validates `config`
through `config_model`. `registry.validate_config(name, config)` raises
`InvalidConnectorConfigError`, whose message names the fields but never their values.

### Jobs: `cb_common.jobs` (done, wave 0)
The queue is `ingestion_jobs`. `JobType` values are `source.backfill`, `source.poll_changes`,
`source.reconcile`, `source.reclassify`, `source.sync_groups`, `document.upsert` and
`document.delete`. Payloads are `SourceJob(source_id)`,
`DocumentUpsertJob(source_id, external_id, ref: dict | None)` and
`DocumentDeleteJob(source_id, external_id)`. Build envelopes with `job_envelope(...)`; parse
them with `parse_job(envelope)`.

### Google Drive connector (track A): `cb_connectors.google_drive`
Importing `cb_connectors.google_drive` registers `GoogleDriveConnector` (`name = "google_drive"`)
in `cb_connectors.registry`. It exports:
```python
class FolderRule(BaseModel): folder_id: str; level: str
class GoogleDriveConfig(BaseModel):            # extra="forbid"; GoogleDriveConnector.config_model
    default_level: str = "internal"
    folder_rules: list[FolderRule] = []
    shared_drive_ids: list[str] = []

class DriveClient(Protocol): ...               # low-level Drive API surface used by the connector
class HttpDriveClient: ...                     # real API via httpx + google-auth credentials
class FakeDriveClient:                         # backed by infra/demo/drive/manifest.json
    def __init__(self, manifest_path: Path, state_path: Path | None = None) -> None: ...
    # Mutations append to the change log. With state_path set they persist there (JSON), and
    # every read reloads the state when the file's mtime changed, so a script in another process
    # (scripts/demo_drive.py) can mutate what the worker sees.
    def edit(self, file_id: str, content: bytes, content_mime_type: str | None = None) -> None: ...
    def share(self, file_id: str, permission: ManifestPermission) -> None: ...
    def unshare(self, file_id: str, principal_email_or_domain: str | None, type: str) -> None: ...
    def trash(self, file_id: str) -> None: ...
    def delete(self, file_id: str) -> None: ...
    def move(self, file_id: str, new_parent: str) -> None: ...

DriveMode = Literal["fake", "oauth", "service_account"]
def build_drive_client(
    mode: DriveMode, *, manifest_path: Path | None = None, state_path: Path | None = None,
    oauth_token_file: Path | None = None, service_account_file: Path | None = None,
    admin_email: str | None = None, max_concurrency: int = 4,
) -> DriveClient: ...

class GoogleDriveConnector(Connector):
    # credentials = a DriveClient instance (build_drive_client output)
    async def watch(self, cursor: str, channel_id: str, token: str, address: str
                    ) -> tuple[str, datetime]: ...   # (resource_id, expires_at); push mode
    async def stop_watch(self, channel_id: str, resource_id: str) -> None: ...

def new_channel_id(source_id: UUID) -> str            # "cb-<source_id>-<random hex>"
def channel_token(secret: str, channel_id: str) -> str  # hex HMAC-SHA256(secret, channel_id)
# GoogleDriveConnector.verify_webhook(headers, secret) -> WebhookNotice | None  (stateless)
```
`fetch` raises `SkipDocument("<reason>")` for folders, shortcuts, forms, sites, drawings, images
and other unsupported types, files over `max_bytes`, and export failures. The connector does not
parse; the brain does. The ACL mapping follows plan §4.4 exactly. For `permissions_error` and
HTTP 403, the result is `AclResult(entries=[user <crawler email>], partial=True)`.

### Demo corpus (track B): `infra/demo/drive/manifest.json`
It validates against `cb_connectors.google_drive.manifest.Manifest`. Domain `demo.test`,
crawler `crawler@demo.test`. **Fixed ids** that other tracks rely on:
`fld_engineering`, `fld_hr`, `fld_payroll` (parent `fld_hr`), and files `doc_robot_arm`,
`docx_onboarding`, `slides_q3_roadmap`, `sheet_salary_bands`, `pdf_press_kit`,
`txt_link_only_notes`, `pdf_vendor_contract`, `png_logo`, `doc_old_draft` (trashed),
`form_feedback`. The demo source config used by setup and smoke is:
```json
{"default_level": "internal",
 "folder_rules": [{"folder_id": "fld_hr", "level": "confidential"},
                  {"folder_id": "fld_payroll", "level": "restricted"}]}
```
Expected after a full backfill: indexed = robot_arm, onboarding, q3_roadmap, salary_bands,
press_kit, link_only_notes, vendor_contract (7); skipped = png_logo, form_feedback (2);
`doc_old_draft` is not indexed (trashed). The demo search query `"robot arm gripper torque"`
must rank `doc_robot_arm` first.

### Brain library modules (tracks C and D), used by G
```python
# brain.parsing  (C) — sync; callers run it in a thread
class Section(BaseModel): heading: str | None; text: str
class ParsedDocument(BaseModel): sections: list[Section]
class UnsupportedType(Exception): ...          # message: short safe reason
class ParseError(Exception): ...               # message: error type only, never content
SUPPORTED_MIME_TYPES: frozenset[str]
def parse(data: bytes, mime_type: str) -> ParsedDocument: ...

# brain.chunking  (C)
class ChunkText(BaseModel): ordinal: int; text: str; token_count: int
def estimate_tokens(text: str) -> int: ...     # ceil(len/4)
def chunk_document(title: str | None, doc: ParsedDocument, *,
                   target_tokens: int = 500, overlap_tokens: int = 50) -> list[ChunkText]: ...

# brain.embedding  (D)
class EmbeddingError(Exception): ...
class Embedder(Protocol):
    model: str
    dim: int
    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...
class GatewayEmbedder:   # __init__(http: httpx.AsyncClient, *, dim: int, batch_size: int = 64,
                         #          model_alias: str = "embedding", model_name: str)
class FakeEmbedder:      # __init__(dim: int = 1536); .calls: int; .inputs: int; deterministic
def build_embedder(backend: Literal["fake", "gateway"], *, http: httpx.AsyncClient | None,
                   dim: int, model_name: str) -> Embedder: ...

# brain.extraction  (D)
class ExtractedEntity(BaseModel): name: str; type: str
class ExtractedRelation(BaseModel): source: str; target: str; relation: str
class ExtractionResult(BaseModel): entities: list[ExtractedEntity]; relations: list[ExtractedRelation]
class Extractor(Protocol):
    async def extract(self, title: str | None, chunks: Sequence[str]) -> list[ExtractionResult]: ...
class GatewayExtractor: ...  # __init__(http: httpx.AsyncClient, *, model_alias: str = "extract")
class FakeExtractor: ...     # __init__(results: Sequence[ExtractionResult] | None = None)
def normalize_entity_name(name: str) -> str: ...
async def store_extractions(session: AsyncSession, chunk_ids: Sequence[UUID],
                            results: Sequence[ExtractionResult]) -> int: ...  # rows written

# brain.classification  (D)
def resolve_level(parents: Sequence[str], folder_parents: Mapping[str, Sequence[str]],
                  rules: Mapping[str, str], default: str, *, max_depth: int = 50) -> str: ...

# brain.storage  (D)
class ObjectStore(Protocol):
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...
    async def delete(self, key: str) -> None: ...
    async def delete_prefix(self, prefix: str) -> int: ...
class MinioStore: ...    # __init__(endpoint, access_key, secret_key, bucket, *, secure=False)
class InMemoryStore: ... # tests; .objects: dict[str, bytes]
def object_key(source_id: UUID, external_id: str, sha256_hex: str) -> str: ...
def document_prefix(source_id: UUID, external_id: str) -> str: ...
```

### Runtime names (tracks E, F, G and H must agree)
- Images and commands:
  - `company-brain/brain:dev` (built from `services/brain/Dockerfile`) runs
    `python -m brain.worker` and `python -m brain.scheduler`.
  - `company-brain/event-receiver:dev` (built from `services/event-receiver/Dockerfile`) runs
    `uvicorn event_receiver.main:app --host 0.0.0.0 --port 8080`.
  - Both Dockerfiles build with the **repo root** as context, like the control plane.
- Health: the brain worker and scheduler serve `/healthz` and `/readyz` on **8001**
  (internal only). The event receiver serves them on 8080.
- Brain CLI: `python -m brain.cli {status | backfill <source_id> | poll <source_id> |
  reconcile <source_id> | search-debug "<query>" [--source <source_id>] [--limit N]}`.
  - `status` prints JSON: a list of `{source_id, name, type, enabled, counts: {indexed, skipped,
    failed, deleted, pending}, last_poll_at, last_error}`.
  - `search-debug` prints JSON: a list of `{external_id, title, score}`, never text.
- Control plane API (track F), all under `/admin/sources`, admin only:
  - `GET ""` and `GET /{id}` return
    `SourceOut{id, type, name, config, enabled, created_at, sync: SyncStateOut | null}`.
  - `POST ""` takes `{type, name, config, enabled=false}` and returns 201.
  - `PATCH /{id}` takes `{name?, config?, enabled?}`.
  - `POST /{id}/sync` and `POST /{id}/reconcile` return 202 `{"queued": "<job type>"}`.
- Event receiver route: `POST /webhooks/{connector}` (track E).
- Environment variables:

| Var | Used by | Default / note |
| --- | --- | --- |
| `BRAIN_WORKER_DB_PASSWORD`, `EVENT_RECEIVER_DB_PASSWORD` | db-roles, brain, event-receiver | generated hex32 |
| `DATABASE_URL` | brain (as `brain_worker`), event-receiver (as `event_receiver`) | compose builds it |
| `RABBITMQ_URL`, `LITELLM_URL`, `LOG_LEVEL`, `APP_ENV` | all | as Phase 1 |
| `MINIO_ENDPOINT` (`minio:9000`), `MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD`, `MINIO_BUCKET`, `MINIO_SECURE=false` | brain | Phase 2 uses the root credentials; TODO(phase-7) dedicated MinIO user |
| `LITELLM_BRAIN_KEY` | brain | created by `llm_virtual_key.sh` |
| `BRAIN_LLM_BUDGET_USD` | `llm_virtual_key.sh` | `1.0` |
| `EMBEDDINGS_BACKEND` | brain | `fake` |
| `EMBEDDING_MODEL`, `EMBEDDING_DIM` | brain, gateway | existing |
| `ENTITY_EXTRACTION_ENABLED` | brain | `false` |
| `ENTITY_MAX_CHUNKS_PER_DOC` | brain | `20` |
| `EXTRACTION_MODEL` | gateway (`extract` alias) | empty |
| `GOOGLE_DRIVE_MODE` | brain | `fake` |
| `DEMO_DRIVE_MANIFEST` | brain | `/app/infra/demo/drive/manifest.json` |
| `DEMO_DRIVE_STATE` | brain, `demo_drive.py` | `/var/lib/brain/demo-drive-state.json` (volume `brain_state`) |
| `GOOGLE_OAUTH_CLIENT_FILE` | `google_oauth_dev.py` | `./secrets/google-oauth-client.json` |
| `GOOGLE_OAUTH_TOKEN_FILE` | brain, `google_oauth_dev.py` | `/run/secrets/google-oauth-token.json` in the container |
| `GOOGLE_SERVICE_ACCOUNT_FILE`, `GOOGLE_ADMIN_EMAIL` | brain | service_account mode |
| `GOOGLE_DRIVE_WEBHOOK_TOKEN` | event-receiver, brain | generated hex32 |
| `DRIVE_SYNC_TRIGGER` | brain scheduler | `poll` |
| `DRIVE_POLL_INTERVAL_SECONDS` | brain scheduler | `60` (setup/CI may lower to `10`) |
| `RECONCILE_INTERVAL_HOURS`, `GROUP_SYNC_INTERVAL_MINUTES` | brain scheduler | `24`, `60` |
| `MAX_FILE_BYTES` | brain | `26214400` |
| `CHUNK_TARGET_TOKENS`, `CHUNK_OVERLAP_TOKENS` | brain | `500`, `50` |
| `PUBLIC_BASE_URL` | control plane, brain (push address) | existing |
