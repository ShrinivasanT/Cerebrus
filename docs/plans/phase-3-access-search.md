# Phase 3 — Access Control + Search: implementation plan

> **How to use this file.** It is a self-contained brief for a Claude Code session. Interfaces,
> file ownership and the parallel waves are frozen in
> [phase-3-execution.md](phase-3-execution.md), which wins wherever the two disagree. Start with:
> *"Implement docs/plans/phase-3-access-search.md following phase-3-execution.md."*

---

## 0. Mission

Phase 2 is done.
- Drive documents are indexed with ACL rows (`brain.document_acl`), a classification level and
  group membership (`brain.principal_groups`).
- Search exists only as an **unfiltered, CLI-only** debug tool (`services/brain/src/brain/search.py`).
- RLS on the brain tables is a deny-all placeholder plus a bypass for `brain_worker`.
- Admin policies (`control.policies`) are stored but never enforced.
- `cb_policy` holds only type stubs.

Phase 3 makes retrieval permission-aware.

**Done when** a user can never retrieve, through any code path, a document they cannot open in
Drive, or one their admin policy does not allow. The access-control test suite proves it on the
demo corpus, and an internal `brain-api` serves that search to Phase 4's agent.

### Read first
1. `README.md` (rules R1–R5) and `docs/phases.md` (Phase 3).
2. `docs/plans/phase-2-ingestion.md` §1 (ground rules) and §4.4 (how ACLs were stored).
3. The code:
   - `packages/policy/src/cb_policy/__init__.py`
   - `packages/common/src/cb_common/models/{control,brain}.py`
   - `services/brain/src/brain/{search,db,embedding,cli,scheduler}.py`
   - `infra/postgres/migrations/brain/versions/0002_ingestion.py`
   - `infra/postgres/bootstrap/roles.sh`
   - `services/event-receiver/src/event_receiver/main.py` (internal-service pattern)
   - `services/control-plane/src/control_plane/routers/users.py`
   - `infra/demo/drive/manifest.json`

---

## 1. Ground rules (unchanged from Phase 2, all still binding)
- **Money:**
  - Never make a real LLM, embedding or Google call.
  - Tests use `FakeEmbedder` and `FakeDriveClient`.
  - Run setup and smoke with `SMOKE_SKIP_LLM=1`.
  - Never set `LIVE_LLM` or `LIVE_DRIVE`.
- **Secrets and content:**
  - Never log secrets, query text or chunk text.
  - Logs carry ids, counts and error types only.
- **Conventions:**
  - Strict mypy and ruff (line length 100), async throughout, hand-written migrations.
  - Integration tests are marked `integration`.
  - Match the style of `services/control-plane`.
  - Do not commit unless asked.
- **Access rules:**
  - **R1:** the source ACL **and** an admin policy must both allow.
  - **R2:** automation only tightens; every rule here narrows.
  - **R3:** filter **before** retrieval; nothing restricted reaches the caller.
  - **R5:** never reveal that restricted content exists. That means no hidden-result counts,
    identical answers for "forbidden" and "missing", and identical error shapes.

---

## 2. Decisions (agreed with the user; do not re-open)

| Topic | Decision |
| --- | --- |
| Search access | New internal **`brain-api`** service (FastAPI, port 8002, internal network only, no host port). Callers present `BRAIN_API_TOKEN` and pass `user_id` (or null = anonymous). **The brain builds the AccessContext itself**, so a caller can never supply or forge principals. |
| Password users | Their admin-entered email is trusted. It matches `user`, `group` and `domain` grants, just like Google sign-in emails. |
| No matching policy | **Deny** (strict R1). Setup seeds the demo policies. |
| Enforcement | Two independent layers: (1) **explicit SQL predicates** in every query, and (2) **real RLS** for a new read-only role `brain_search`, driven by transaction-local settings. A missing setting means no rows (fail closed). |
| Admins | No bypass. The admin role sees what Drive ACL + policy allow, like anyone else. |
| Anonymous / unlinked | Principals `{anyone}`. Level `public`, and only if an "everyone" policy (no role, no department) allows `public` for that source type. |
| Pending / disabled users | Empty context, so no results. |
| Query embedding | Uses the configured embedder (`fake` in demo mode, so it costs nothing). |

---

## 3. Policy Module (`packages/policy`, `cb_policy`)

The types replace the Phase 1 stub. Exact signatures are in the execution doc.

**Principals for an active user:**
- `user:<email>`, `domain:<part after @>` and `anyone:`, all lower-cased.
- Every group the user belongs to, **transitively**, through `brain.principal_groups`:
  - Start with `member_type='user' AND member_id=<email>`.
  - Then follow `member_type='group' AND member_id=<group>` upward.
  - Use a recursive CTE with a cycle guard and a depth cap of 10.

**Grants:**
- A policy matches the user when (`role_id IS NULL` or the role is one of the user's) **and**
  (`department_id IS NULL` or the department is one of the user's).
- For each `source_type`, take the highest `classification_levels.rank` among the matching
  policies' `max_level`. The allowed levels are every level with a rank at or below that.
- Source types with no matching policy get no grant.

**Special cases:**
- **Anonymous** (`user_id=None`): principals `{anyone}`. For each source type, the allowed levels
  are `{public}`, kept only if an everyone-policy's max rank is at least public's rank.
- **Unknown, pending or disabled user:** `deny_all(user_id)`.
- `allowed_tools` stays empty until `TODO(phase-5)`.

It reads `control.users`, `user_roles`, `roles`, `user_departments`, `policies`,
`classification_levels` and `brain.principal_groups` in one session (role `brain_search`, or
`control_plane` for the admin preview).

---

## 4. Database

**Roles.** `infra/postgres/bootstrap/roles.sh` gains login role `brain_search` with password
`BRAIN_SEARCH_DB_PASSWORD` (generated), and USAGE on schemas `brain` and `control`.

**Control migration `0002_policy_reader`:**
- SELECT on the six control tables above to `brain_search`.
- SELECT on `brain.principal_groups` to `control_plane`, for the admin preview.

**Brain migration `0003_access_rls`:**
- `brain.ctx_principals()` and `brain.ctx_grants()`: `LANGUAGE sql STABLE`. They return
  `coalesce(string_to_array(nullif(current_setting('app.principals', true), ''), ','), '{}')`
  (and the same for `app.grants`). Keys are `type:id` / `source_type:level`.
- SELECT for `brain_search` on `sources`, `documents`, `document_acl`, `chunks`, `entities`,
  `entity_mentions`, `edges` and `principal_groups`.
- RLS policies `FOR SELECT TO brain_search`:
  - `document_acl`: `principal_type || ':' || coalesce(principal_id, '') = ANY (brain.ctx_principals())`.
    Only the caller's own principal rows are visible, so there is no recursion and no "who else
    has access" leak.
  - `documents`: `status = 'indexed' AND deleted_at IS NULL`, **and** `EXISTS` an enabled source
    with `s.type || ':' || classification_level = ANY (brain.ctx_grants())`, **and** `EXISTS` a
    visible `document_acl` row.
  - `chunks`: `EXISTS` a visible document.
  - Enable and force RLS on `entity_mentions` (visible when the chunk is visible), `edges` (when
    `chunk_id` is visible; null is hidden) and `entities` (when there is a visible mention).
    Give `brain_worker` FOR ALL bypass policies on these three, because enabling RLS would
    otherwise block ingestion.
- Drop the Phase 2 deny-all placeholders. Roles without a matching policy are still denied.
- Index `document_acl (principal_type, principal_id, document_id)`.
- **Downgrade** restores the 0002 state exactly.

**Settings** are applied only through `brain.access.apply_access_context(session, ctx)`. It uses
`SELECT set_config('app.principals', :p, true), set_config('app.grants', :g, true)`, which are
transaction-local. Keys are validated: no commas, ASCII-printable.

---

## 5. Permission-aware retrieval (`services/brain/src/brain/access/`)

- `secure_search(session, embedder, ctx, query, *, source_types=None, limit=8) -> list[ChunkHit]`:
  - An empty context or empty query returns `[]` without touching the DB.
  - Calls `apply_access_context`, then `SET LOCAL hnsw.iterative_scan = 'relaxed_order'` and
    `SET LOCAL hnsw.ef_search = 100` (pgvector 0.8.7), so filtered vector search keeps its recall.
  - Runs the Phase 2 hybrid query (vector top-50 + `ts_rank` top-50, RRF k=60), with the
    **ACL, level, source and status predicates repeated explicitly** in both candidate CTEs.
  - Returns the top chunks, at most 3 per document, **with text**.
- `verify_citations(session, ctx, chunk_ids) -> set[UUID]`: the visible subset. A forbidden id
  and a nonexistent id give the same result.
- `graph_neighbors(session, ctx, entity, *, limit=20)`: visible entities related to `entity`
  (matched by normalized name) through visible edges.
- Every function **requires** an AccessContext; there is no default and no "system" mode. The
  Phase 2 `search_debug` stays CLI-only as `brain_worker`.
- CLI: `python -m brain.cli search-as <email|anonymous> "<query>" [--limit N]`.
  - Connects as `brain_search` (env `BRAIN_SEARCH_DATABASE_URL`), builds the context and prints
    JSON `[{external_id, title, score}]`, never text.

---

## 6. `brain-api` service (`services/brain-api/`, package `brain_api`)
- A FastAPI `create_app(settings, *, embedder=None, session_factory=None)` factory and a lazy
  `app`, mirroring the event receiver.
- `DATABASE_URL` connects as `brain_search`. It reuses `brain.embedding.build_embedder` and the
  brain embedding settings.
- **Auth:** `Authorization: Bearer <BRAIN_API_TOKEN>`, compared with `hmac.compare_digest`.
  Anything else gets 401 with an empty body.
- **Routes:**
  - `POST /v1/search {user_id: UUID | null, query: str (1..1000), limit: 1..20 = 8, source_types?: [str]}`
    → `{results: [ChunkHit]}`.
  - `POST /v1/citations/verify {user_id, chunk_ids: [UUID] (<=100)}` → `{allowed: [UUID]}`.
  - `POST /v1/graph/neighbors {user_id, entity: str, limit: 1..50}` → `{entities: [...], relations: [...]}`.
- Each request opens one transaction: build the context, apply it, query.
- Unknown, pending or disabled users get the **same empty response** as "no matches".
- Logs: `user_id`, `query_len`, `result_count` and `duration_ms` only. No query text.
- Health on the same port; readiness checks db and the gateway (gateway mode only).
- No `/docs` outside development. Body cap 64 KB.
- Compose publishes **no host port**; tests and smoke reach it via `docker compose exec`.

---

## 7. Control plane
- `GET /admin/users/{id}/access` (admin only) → `{status, principals: [..], grants: [{source_type, levels}]}`.
  - Audit action `user.access.view`.
  - Builds the context with `cb_policy` as `control_plane`.
  - Returns no document data.

---

## 8. Demo data and seeding

**Manifest schema** (`google_drive/manifest.py`): optional
`groups: list[ManifestGroup(email, members: list[ManifestMember(type: user|group, email)])]`.

**`FakeDriveClient`:** `iter_groups` / `iter_group_members` read from the manifest groups.

**Scheduler:** `services/brain/src/brain/scheduler.py` lets `source.sync_groups` run in `fake` mode too.

**Corpus changes** (`infra/demo/drive/manifest.json`):
- Groups:
  - `eng@demo.test` = {user alice, group `robotics@demo.test`}
  - `robotics@demo.test` = {user bob}
  - `hr@demo.test` = {user harry}
- New folder `fld_public` ("Public"). Move `pdf_press_kit` into it. Add `fld_public` to the
  folder sharing with domain `demo.test`.
- The demo source config adds the rule `fld_public → public`.
- The Phase 2 counts stay 7 indexed / 2 skipped. Update any Phase 2 test that pins
  `pdf_press_kit`'s parent or level.

**`scripts/setup.sh`** (demo mode, idempotent, through the admin API):
- Departments: Engineering, HR, Finance.
- Password users, all with role `member`:
  - `alice@demo.test` (Engineering)
  - `bob@demo.test` (Engineering)
  - `harry@demo.test` (HR)
  - `cfo@demo.test` (Finance)
  - `dave@demo.test` (none)
  - `eve@outside.test` (none)
  - `nora@demo.test` (no role, no department)
  - `pat@demo.test` (Engineering), then disabled via `POST /admin/users/{id}/disable`. A
    disabled user and a pending user both get `deny_all`, so this covers the "inactive user"
    case with existing endpoints. Unit tests cover pending separately.
- Policies on `google_drive`:
  - role `member` → `internal`
  - department HR → `confidential`
  - department Finance → `restricted`
  - everyone (no role, no department) → `public`
- Persona passwords are generated, stored in `.env` as `DEMO_PERSONA_PASSWORD`, and never printed.

---

## 9. Expected access matrix (the oracle for the tests)

Levels after the change: robot_arm, onboarding, q3_roadmap, link_only_notes and vendor_contract
are `internal`; press_kit is `public`; salary_bands is `restricted`.

| Persona | Principals that matter | Grants (google_drive) | Visible documents |
| --- | --- | --- | --- |
| alice | user alice, group eng, domain demo.test | ≤ internal | robot_arm, q3_roadmap, onboarding, press_kit |
| bob | group robotics → eng (nested) | ≤ internal | robot_arm, q3_roadmap, onboarding, press_kit |
| harry | group hr | ≤ confidential | onboarding, press_kit |
| cfo | user cfo | ≤ restricted | onboarding, press_kit, salary_bands |
| dave | domain only | ≤ internal | onboarding, press_kit |
| eve@outside.test | anyone only | ≤ internal | press_kit |
| nora (no role) | domain demo.test | ≤ public (everyone policy) | press_kit |
| pat (disabled, Engineering) | — | — | nothing |
| anonymous | anyone | public | press_kit |
| **anyone, ever** | — | — | never: link_only_notes (owner only), vendor_contract (partial ACL → crawler only), png_logo, form_feedback (skipped), old_draft (trashed) |

---

## 10. Access-control suite (`tests/access_control/`, integration; must pass before any merge)
- **Fixture:** indexes the demo corpus into a **dedicated test source** using the Phase 2
  pipeline harness (`services/brain/tests/brain_harness.py` patterns), seeds the personas,
  departments and policies, and cleans everything up afterwards. Never touch the user's
  "Demo Drive" source.
- **Matrix:** for each persona and a set of queries that each target one document (a title
  keyword), the returned document set ⊆ the visible column. A broad query (`*`-like, many
  keywords) returns **exactly** the visible column. Assert this both via `secure_search` and via
  `brain-api /v1/search` (ASGI client).
- **RLS on its own:**
  - As `brain_search` with no settings, every brain table returns 0 rows.
  - With settings for alice, raw `SELECT` on `documents`/`chunks` returns exactly alice's set.
  - `brain_worker` still sees all rows.
- **Sentinel leak test:** restricted docs contain a unique sentinel token. No response body from
  any brain-api route, for any non-cfo persona, contains it.
- **Live changes, with no re-embedding** (`FakeEmbedder` input count unchanged):
  - unshare robot_arm from eng → alice and bob lose it
  - remove bob from robotics → bob loses it after a group sync
  - a folder rule makes Engineering `confidential` → alice loses it
- **R5:** `/v1/citations/verify` returns identical bodies for a forbidden id and a random id. An
  unknown or pending user returns the same shape as a user with no matches.
- **Entities:** an entity mentioned only in salary_bands is invisible to alice via
  `/v1/graph/neighbors`.
- **Auth:** missing or wrong token → 401 with an empty body on every route.

---

## 11. Ops
- **Compose:** a `brain-api` service built from `services/brain-api/Dockerfile` (repo-root
  context), on the internal network, with healthcheck on 8002 and **no** `ports:`. It depends on
  migrate and llm-gateway. Add it to the Makefile `WAIT`.
- **Env** (`.env.example` and setup-generated): `BRAIN_SEARCH_DB_PASSWORD`, `BRAIN_API_TOKEN`,
  `DEMO_PERSONA_PASSWORD`. `BRAIN_API_URL=http://brain-api:8002` is for Phase 4 callers.
  The brain worker gets `BRAIN_SEARCH_DATABASE_URL` for the `search-as` CLI.
- **`scripts/test_env.sh`:** `TEST_BRAIN_SEARCH_DATABASE_URL`, `TEST_BRAIN_API_TOKEN`.
- **Smoke test:**
  - brain-api `/readyz` (exec)
  - an unauthenticated `/v1/search` gets 401 (exec with curl-less python)
  - `search-as alice` finds `doc_robot_arm`
  - `search-as eve` does not
  - `brain_search` with no settings counts 0 chunks
- **Make:** `make test-access` runs `pytest tests/access_control -m integration` with the
  scheduler paused, as `test-integration` does.
- **Docs:**
  - README: services and ports, plus a short "How access is decided" section with R1–R5 and the
    two layers.
  - `docs/phases.md`: Phase 3 status.
  - The README already says access tests must pass before any merge.

---

## 12. Definition of done
- [ ] `make lint` and `make test` are green; `make test-integration` and `make test-access` are
      green against the running stack.
- [ ] `SMOKE_SKIP_LLM=1 ./scripts/setup.sh` is all PASS or SKIP, with the personas and policies seeded.
- [ ] Every row of the §9 matrix is asserted by a test, through **both** `secure_search` and `brain-api`.
- [ ] `brain_search` with no settings sees zero rows in every brain table (test).
- [ ] No HTTP route outside `brain-api` returns chunk text; `brain-api` has no host port.
- [ ] No real LLM or Google calls; the brain key spend is still $0.
- [ ] README and `docs/phases.md` are updated; the final report lists anything not verified.
