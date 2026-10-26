# Phase 3 — parallel execution: tracks, file ownership and contracts

Companion to [phase-3-access-search.md](phase-3-access-search.md). This file freezes the
interfaces so several agents can work at once. **If it conflicts with the plan, this file wins.**
The Phase 2 execution rules ([phase-2-execution.md](phase-2-execution.md), "Rules for every
agent") apply unchanged.

## Waves

| Wave | Track | Files it owns (exclusively) | Depends on |
| --- | --- | --- | --- |
| 0 | **Contracts (orchestrator)**: `cb_policy` types and stub signatures; `brain/access/__init__.py` stubs; `roles.sh`; control `0002_policy_reader`; brain `0003_access_rls`; `cb_common/models/brain.py` (no table changes expected); `google_drive/manifest.py` groups schema; `services/brain-api/pyproject.toml` + package skeleton; root `pyproject.toml`; `uv.lock`. Migrations are verified up/down/up on the live DB. | listed files | — |
| 1 | **P** Policy builder | `packages/policy/**` | 0 |
| 1 | **S** Secure search, citations, graph, CLI | `services/brain/src/brain/access/**` (not `__init__` signatures), `services/brain/src/brain/cli.py`, `search.py` (docstring only), `services/brain/tests/test_access_*.py`, `test_cli*.py` | 0 |
| 1 | **A** brain-api | `services/brain-api/**` (not pyproject) | 0 |
| 1 | **D** Demo groups and scheduler | `infra/demo/**`, `packages/connectors/src/cb_connectors/google_drive/client.py` (FakeDriveClient only), `services/brain/src/brain/scheduler.py`, their tests, `tests/test_demo_corpus.py`, Phase 2 brain tests that pin the press kit's parent or level | 0 |
| 1 | **C** Admin access preview | `services/control-plane/**` (not migrations, which are wave 0) | 0 |
| 1 | **H** Ops and docs | `docker-compose*.yml`, `.env.example`, `Makefile`, `.github/**`, `scripts/{setup.sh,smoke_test.py,test_env.sh}`, `README.md`, `docs/phases.md` | 0 |
| 1 | **T** Access-control suite | `tests/access_control/**` | 0 |
| 2 | **Integration (orchestrator)**: setup, smoke, unit, integration and access suites; fix the gaps; report | anything | all |

Wave 1 agents code against the wave-0 signatures, which are stubs raising
`NotImplementedError` until P and S land. T writes its tests against the contracts and the §9
matrix. They are first run in wave 2.

## Contracts

### `cb_policy` (wave 0 types; P implements the builder)
```python
PrincipalType = Literal["user", "group", "domain", "anyone"]

class Principal(BaseModel, frozen):             # key(): f"{type}:{id}"; anyone has id ""
    type: PrincipalType
    id: str
    def key(self) -> str: ...

class SourceGrant(BaseModel, frozen):            # level_keys(): {f"{source_type}:{lvl}" for lvl in levels}
    source_type: str
    levels: frozenset[str]

class AccessContext(BaseModel, frozen):
    user_id: UUID | None                         # None = anonymous
    status: Literal["active", "pending", "disabled", "unknown", "anonymous"]
    principals: frozenset[Principal]
    grants: frozenset[SourceGrant]
    allowed_tools: frozenset[str] = frozenset()  # TODO(phase-5)
    @property
    def is_empty(self) -> bool: ...              # no principals or no grants
    def principal_keys(self) -> list[str]: ...   # sorted
    def grant_keys(self) -> list[str]: ...       # sorted

def deny_all(user_id: UUID | None, status: str = "unknown") -> AccessContext: ...
async def build_access_context(session: AsyncSession, user_id: UUID | None) -> AccessContext: ...
MAX_GROUP_DEPTH = 10
```
`cb_policy` gains dependencies on `cb-common` and `sqlalchemy[asyncio]` (wave 0). The builder
uses `cb_common.models`.

### `brain.access` (wave 0 stubs; S implements)
```python
class ChunkHit(BaseModel):
    chunk_id: UUID
    document_id: UUID
    external_id: str
    title: str | None
    url: str | None
    source_type: str
    level: str
    text: str
    score: float

class GraphEntity(BaseModel):
    name: str
    type: str

class GraphRelation(BaseModel):
    source: str
    target: str
    relation: str

class GraphResult(BaseModel):
    entities: list[GraphEntity]
    relations: list[GraphRelation]

async def apply_access_context(session: AsyncSession, ctx: AccessContext) -> None: ...
async def secure_search(session, embedder: Embedder, ctx: AccessContext, query: str, *,
                        source_types: Sequence[str] | None = None,
                        limit: int = 8) -> list[ChunkHit]: ...
async def verify_citations(session, ctx: AccessContext,
                           chunk_ids: Sequence[UUID]) -> set[UUID]: ...
async def graph_neighbors(session, ctx: AccessContext, entity: str, *,
                          limit: int = 20) -> GraphResult: ...
MAX_CHUNKS_PER_DOCUMENT = 3
```
The session's role must be `brain_search`. Every function calls `apply_access_context` first,
inside the caller's transaction.

### Database (wave 0)
- **Role:** `brain_search` (`BRAIN_SEARCH_DB_PASSWORD`).
- **Settings:** `app.principals` and `app.grants`, comma-joined key lists.
- **Functions:** `brain.ctx_principals()` and `brain.ctx_grants()`.
- **Policy names:** `<table>_brain_search_select`, plus `<table>_brain_worker_all` on the three
  newly protected tables.

### brain-api (A)
- **Image and command:** `company-brain/brain-api:dev`, `services/brain-api/Dockerfile` (repo-root
  context), `uvicorn brain_api.main:app --host 0.0.0.0 --port 8002`.
- **Settings:** `BrainApiSettings(CommonSettings)`:
  - `database_url` (as `brain_search`)
  - `brain_api_token: SecretStr`
  - `embeddings_backend`, `embedding_model`, `embedding_dim`
  - `litellm_url`, `litellm_brain_key`
- **Factory:** `create_app(settings, *, embedder=None, session_factory=None)`.
- **Routes and shapes:** exactly as in plan §6.
  - Responses are `{"results": [ChunkHit...]}`, `{"allowed": [...]}` and
    `{"entities": [...], "relations": [...]}`.

### Control plane (C)
- `GET /admin/users/{user_id}/access`
  → `{"status": str, "principals": [str], "grants": [{"source_type": str, "levels": [str]}]}`.
- Audit action `user.access.view`.
- Add it to `EXPECTED_AUDIT` in `test_audit_coverage.py`.

### Demo (D)
- `ManifestMember(type: Literal["user","group"], email: str)`
- `ManifestGroup(email: str, members: list[ManifestMember])`
- `Manifest.groups: list[ManifestGroup] = []` (wave 0).
- Fixed ids:
  - new folder `fld_public` (domain-shared)
  - groups `eng@demo.test`, `robotics@demo.test`, `hr@demo.test`
- The demo source config becomes:
```json
{"default_level": "internal",
 "folder_rules": [{"folder_id": "fld_hr", "level": "confidential"},
                  {"folder_id": "fld_payroll", "level": "restricted"},
                  {"folder_id": "fld_public", "level": "public"}]}
```
- `setup.sh` (H) must PATCH an existing "Demo Drive" source to this config, which triggers a
  reclassify.

### Personas and policies (H seeds; T uses the same values in its own fixture)

| Email | Role | Department | State |
| --- | --- | --- | --- |
| alice@demo.test | member | Engineering | active |
| bob@demo.test | member | Engineering | active |
| harry@demo.test | member | HR | active |
| cfo@demo.test | member | Finance | active |
| dave@demo.test | member | — | active |
| eve@outside.test | member | — | active |
| nora@demo.test | — | — | active |
| pat@demo.test | member | Engineering | disabled |

The policies are all on `source_type = "google_drive"`:
- role member → internal
- dept HR → confidential
- dept Finance → restricted
- no role, no dept → public

The expected visibility is the matrix in plan §9.

### Environment variables

| Var | Used by | Note |
| --- | --- | --- |
| `BRAIN_SEARCH_DB_PASSWORD` | db-roles, brain-api, brain CLI | generated hex32 |
| `BRAIN_API_TOKEN` | brain-api, Phase 4 callers | generated hex32 |
| `BRAIN_API_URL` | Phase 4 callers | `http://brain-api:8002` |
| `BRAIN_SEARCH_DATABASE_URL` | brain worker container (`search-as` CLI) | compose builds it |
| `DEMO_PERSONA_PASSWORD` | setup.sh | generated; never printed |
| `TEST_BRAIN_SEARCH_DATABASE_URL`, `TEST_BRAIN_API_TOKEN` | tests | `test_env.sh` |
