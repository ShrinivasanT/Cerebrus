"""Permission-aware retrieval against a real Postgres as ``brain_search``.

Needs TEST_BRAIN_DATABASE_URL, TEST_RABBITMQ_URL and TEST_BRAIN_SEARCH_DATABASE_URL. Documents are
indexed into a uniquely named test source via the pipeline (as brain_worker); the search session
uses hand-built AccessContexts. Everything created is removed.
"""

import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

import pytest
from brain_harness import Harness, acl_of, build_harness, make_ref, text_content
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from brain import pipeline
from brain.access import (
    MAX_CHUNKS_PER_DOCUMENT,
    apply_access_context,
    graph_neighbors,
    secure_search,
    verify_citations,
)
from brain.db import make_session_factory
from brain.extraction import normalize_entity_name
from cb_common.db import create_engine
from cb_policy import ANYONE, AccessContext, Principal, SourceGrant, deny_all

pytestmark = pytest.mark.integration

ALICE = Principal(type="user", id="alice@demo.test")
ENG = Principal(type="group", id="eng@demo.test")
DOMAIN = Principal(type="domain", id="demo.test")
LONG = "\n\n".join(
    f"Section {i}. " + "Shared marker sentence about tokens. " * 60 for i in range(8)
)


def make_ctx(
    principals: set[Principal], levels: set[str], source_type: str = "fake"
) -> AccessContext:
    return AccessContext(
        user_id=uuid.uuid4(),
        status="active",
        principals=frozenset(principals),
        grants=frozenset({SourceGrant(source_type=source_type, levels=frozenset(levels))}),
    )


@dataclass
class Corpus:
    h: Harness
    session_factory: object  # async_sessionmaker for brain_search
    token: str
    chunk_ids: dict[str, list[uuid.UUID]]
    doc_ids: dict[str, uuid.UUID]

    def session(self) -> AsyncSession:
        return self.session_factory()  # type: ignore[operator, no-any-return]

    async def set_doc(self, external_id: str, sql_set: str) -> None:
        async with self.h.session_factory() as s, s.begin():
            await s.execute(
                text(f"UPDATE brain.documents SET {sql_set} WHERE id = :i"),
                {"i": self.doc_ids[external_id]},
            )

    async def search(self, ctx: AccessContext, query: str | None = None, **kw: object) -> list[str]:
        async with self.session() as s, s.begin():
            hits = await secure_search(
                s,
                self.h.embedder,
                ctx,
                query or self.token,
                limit=50,
                **kw,  # type: ignore[arg-type]
            )
        return sorted({x.external_id for x in hits})


@pytest.fixture
async def corpus() -> AsyncIterator[Corpus]:
    if not os.environ.get("TEST_BRAIN_SEARCH_DATABASE_URL"):
        pytest.skip("TEST_BRAIN_SEARCH_DATABASE_URL not set")
    h = await build_harness()
    engine = create_engine(os.environ["TEST_BRAIN_SEARCH_DATABASE_URL"])
    token = f"zq{uuid.uuid4().hex[:10]}"
    try:
        docs = {
            "pub": (acl_of(("anyone", None)), "public"),
            "alice": (acl_of(("user", ALICE.id)), "internal"),
            "eng": (acl_of(("group", ENG.id)), "internal"),
            "dom": (acl_of(("domain", DOMAIN.id)), "internal"),
            "conf": (acl_of(("domain", DOMAIN.id)), "confidential"),
        }
        for ext, (acl, level) in docs.items():
            ref = make_ref(ext)
            h.connector.put(ref, text_content(f"{token} document {ext} gripper notes"), acl)
            await pipeline.upsert_document(h.ctx, h.source_id, ext, ref.model_dump(mode="json"))
            async with h.session_factory() as s, s.begin():
                await s.execute(
                    text(
                        "UPDATE brain.documents SET classification_level = :l "
                        "WHERE source_id = :s AND external_id = :e"
                    ),
                    {"l": level, "s": h.source_id, "e": ext},
                )
        ref = make_ref("long")
        h.connector.put(ref, text_content(f"{token} {LONG}"), acl_of(("anyone", None)))
        await pipeline.upsert_document(h.ctx, h.source_id, "long", ref.model_dump(mode="json"))
        async with h.session_factory() as s, s.begin():
            await s.execute(
                text(
                    "UPDATE brain.documents SET classification_level = 'public' "
                    "WHERE source_id = :s AND external_id = 'long'"
                ),
                {"s": h.source_id},
            )
        chunk_ids: dict[str, list[uuid.UUID]] = {}
        doc_ids: dict[str, uuid.UUID] = {}
        for ext in [*docs, "long"]:
            chunk_ids[ext] = [c[0] for c in await h.chunks(ext)]
            row = await h.row(ext)
            assert row is not None
            doc_ids[ext] = row["id"]
        yield Corpus(h, make_session_factory(engine), token, chunk_ids, doc_ids)
    finally:
        await engine.dispose()
        await h.close()


async def test_acl_principal_match_and_grant_level_match(corpus: Corpus) -> None:
    everyone = {ANYONE}
    assert await corpus.search(make_ctx(everyone, {"public"})) == ["long", "pub"]
    # eng member: group + anyone, internal and below
    got = await corpus.search(make_ctx({ENG, ANYONE}, {"public", "internal"}))
    assert got == ["eng", "long", "pub"]
    got = await corpus.search(make_ctx({ALICE, ENG, DOMAIN, ANYONE}, {"public", "internal"}))
    assert got == ["alice", "dom", "eng", "long", "pub"]
    # confidential level needs the grant even when the ACL matches
    got = await corpus.search(make_ctx({DOMAIN, ANYONE}, {"public", "internal", "confidential"}))
    assert got == ["conf", "dom", "long", "pub"]
    # a grant for another source type matches nothing
    assert await corpus.search(make_ctx({ANYONE}, {"public"}, source_type="other")) == []


async def test_disabled_source_is_invisible(corpus: Corpus) -> None:
    ctx = make_ctx({ANYONE}, {"public"})
    assert await corpus.search(ctx)
    await corpus.h.set_enabled(False)
    assert await corpus.search(ctx) == []


async def test_deleted_and_unindexed_documents_are_invisible(corpus: Corpus) -> None:
    ctx = make_ctx({ANYONE}, {"public"})
    await corpus.set_doc("pub", "deleted_at = now()")
    assert await corpus.search(ctx) == ["long"]
    await corpus.set_doc("pub", "deleted_at = NULL, status = 'pending'")
    assert await corpus.search(ctx) == ["long"]
    await corpus.set_doc("pub", "status = 'indexed'")
    assert await corpus.search(ctx) == ["long", "pub"]


async def test_source_types_filter(corpus: Corpus) -> None:
    ctx = make_ctx({ANYONE}, {"public"})
    assert await corpus.search(ctx, source_types=["fake"]) == ["long", "pub"]
    assert await corpus.search(ctx, source_types=["google_drive"]) == []


async def test_at_most_three_chunks_per_document(corpus: Corpus) -> None:
    assert len(corpus.chunk_ids["long"]) > MAX_CHUNKS_PER_DOCUMENT
    async with corpus.session() as s, s.begin():
        hits = await secure_search(
            s, corpus.h.embedder, make_ctx({ANYONE}, {"public"}), corpus.token, limit=50
        )
    per_doc: dict[uuid.UUID, int] = {}
    for hit in hits:
        per_doc[hit.document_id] = per_doc.get(hit.document_id, 0) + 1
        assert hit.text and hit.source_type == "fake" and hit.level == "public"
    assert per_doc[corpus.doc_ids["long"]] == MAX_CHUNKS_PER_DOCUMENT
    assert len(hits) <= 50


async def test_no_context_returns_nothing(corpus: Corpus) -> None:
    assert await corpus.search(deny_all(None)) == []
    assert await corpus.search(make_ctx({ANYONE}, set())) == []


async def test_verify_citations_is_identical_for_forbidden_and_random_ids(corpus: Corpus) -> None:
    ctx = make_ctx({ANYONE}, {"public"})
    visible = corpus.chunk_ids["pub"][0]
    forbidden = corpus.chunk_ids["conf"][0]
    async with corpus.session() as s, s.begin():
        allowed = await verify_citations(s, ctx, [visible, forbidden, visible, uuid.uuid4()])
        only_forbidden = await verify_citations(s, ctx, [forbidden])
        only_random = await verify_citations(s, ctx, [uuid.uuid4()])
        empty_ctx = await verify_citations(s, deny_all(None), [visible])
    assert allowed == {visible}
    assert only_forbidden == only_random == empty_ctx == set()


async def test_graph_neighbors_hides_entity_only_in_restricted_chunk(corpus: Corpus) -> None:
    h = corpus.h
    names = {k: f"{corpus.token}-{k}" for k in ("hub", "open", "secret")}
    h.extra_entity_names.extend(names.values())
    ids = {k: uuid.uuid4() for k in names}
    pub_chunk, conf_chunk = corpus.chunk_ids["pub"][0], corpus.chunk_ids["conf"][0]
    async with h.session_factory() as s, s.begin():
        for k, n in names.items():
            await s.execute(
                text(
                    "INSERT INTO brain.entities (id, type, name, normalized_name) "
                    "VALUES (:i, 'concept', :n, :nn)"
                ),
                {"i": ids[k], "n": n, "nn": normalize_entity_name(n)},
            )
        for k, chunk in (("hub", pub_chunk), ("open", pub_chunk), ("secret", conf_chunk)):
            await s.execute(
                text("INSERT INTO brain.entity_mentions (entity_id, chunk_id) VALUES (:e, :c)"),
                {"e": ids[k], "c": chunk},
            )
        # hub is also mentioned in the restricted chunk; its edge to secret lives there.
        await s.execute(
            text("INSERT INTO brain.entity_mentions (entity_id, chunk_id) VALUES (:e, :c)"),
            {"e": ids["hub"], "c": conf_chunk},
        )
        for to, chunk in (("open", pub_chunk), ("secret", conf_chunk)):
            await s.execute(
                text(
                    "INSERT INTO brain.edges (id, from_entity_id, to_entity_id, relation, "
                    "chunk_id) VALUES (gen_random_uuid(), :f, :t, 'relates_to', :c)"
                ),
                {"f": ids["hub"], "t": ids[to], "c": chunk},
            )
    low = make_ctx({ANYONE}, {"public"})
    async with corpus.session() as s, s.begin():
        result = await graph_neighbors(s, low, names["hub"].upper())
        none = await graph_neighbors(s, deny_all(None), names["hub"])
    assert [e.name for e in result.entities] == [names["open"]]
    assert [(r.source, r.target) for r in result.relations] == [(names["hub"], names["open"])]
    assert none.entities == [] and none.relations == []
    high = make_ctx({ANYONE, DOMAIN}, {"public", "internal", "confidential"})
    async with corpus.session() as s, s.begin():
        full = await graph_neighbors(s, high, names["hub"])
    assert {e.name for e in full.entities} == {names["open"], names["secret"]}


async def test_rls_alone_returns_exactly_the_visible_set(corpus: Corpus) -> None:
    ctx = make_ctx({ANYONE, DOMAIN}, {"public", "internal"})
    sql = text(
        "SELECT d.external_id, count(*) FROM brain.chunks c "
        "JOIN brain.documents d ON d.id = c.document_id "
        "WHERE d.source_id = :s GROUP BY 1"
    )
    async with corpus.session() as s, s.begin():
        none = (await s.execute(sql, {"s": corpus.h.source_id})).all()
        total_none = await s.scalar(text("SELECT count(*) FROM brain.chunks"))
    assert none == [] and total_none == 0
    async with corpus.session() as s, s.begin():
        await apply_access_context(s, ctx)
        rows = (await s.execute(sql, {"s": corpus.h.source_id})).all()
    assert sorted(r[0] for r in rows) == ["dom", "long", "pub"]
    assert dict((r[0], r[1]) for r in rows)["pub"] == len(corpus.chunk_ids["pub"])
