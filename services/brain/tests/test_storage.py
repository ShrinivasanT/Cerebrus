from uuid import UUID

from brain.storage import InMemoryStore, document_prefix, object_key

SID = UUID("12345678-1234-5678-1234-567812345678")


def test_key_helpers() -> None:
    assert document_prefix(SID, "abc") == f"sources/{SID}/abc/"
    assert object_key(SID, "abc", "deadbeef") == f"sources/{SID}/abc/deadbeef"


def test_external_id_is_path_safe() -> None:
    prefix = document_prefix(SID, "a/b/../c")
    assert prefix == f"sources/{SID}/a%2Fb%2F..%2Fc/"
    assert prefix.count("/") == 3
    assert document_prefix(SID, "..").endswith("/%2E%2E/")


async def test_in_memory_store() -> None:
    store = InMemoryStore()
    k1, k2, other = (
        object_key(SID, "doc", "h1"),
        object_key(SID, "doc", "h2"),
        object_key(SID, "doc2", "h1"),
    )
    for k in (k1, k2, other):
        await store.put(k, b"data", "text/plain")
    assert store.objects[k1] == b"data"
    await store.delete(k1)
    await store.delete(k1)  # idempotent
    assert k1 not in store.objects
    assert await store.delete_prefix(document_prefix(SID, "doc")) == 1
    assert list(store.objects) == [other]  # "doc2" is not under the "doc/" prefix
