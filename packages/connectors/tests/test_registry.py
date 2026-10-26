from typing import ClassVar

import pytest
from pydantic import BaseModel, ConfigDict

from cb_connectors import (
    AclEntry,
    AclResult,
    ConnectorRegistry,
    DocumentRef,
    FetchedContent,
    InvalidConnectorConfigError,
    SkipDocument,
    UnknownConnectorError,
)
from cb_connectors.fake import FakeConnector


def test_decorator_registration_and_get() -> None:
    reg = ConnectorRegistry()

    @reg.register
    class Mine(FakeConnector):
        name: ClassVar[str] = "mine"

    assert reg.get("mine") is Mine
    assert reg.available() == ["mine"]


def test_load_enabled_only_instantiates_enabled() -> None:
    reg = ConnectorRegistry()
    created: list[str] = []

    class A(FakeConnector):
        name: ClassVar[str] = "a"

        def __init__(self, config=None, credentials=None) -> None:  # type: ignore[no-untyped-def]
            super().__init__(config, credentials)
            created.append("a")

    class B(FakeConnector):
        name: ClassVar[str] = "b"

        def __init__(self, config=None, credentials=None) -> None:  # type: ignore[no-untyped-def]
            super().__init__(config, credentials)
            created.append("b")

    reg.register(A)
    reg.register(B)
    loaded = reg.load_enabled(["b"], {"b": {"default_level": "public"}}, {"b": "creds"})
    assert list(loaded) == ["b"]
    assert created == ["b"]
    assert loaded["b"].config.model_dump()["default_level"] == "public"
    assert loaded["b"].credentials == "creds"


def test_unknown_name_errors() -> None:
    reg = ConnectorRegistry()
    reg.register(FakeConnector)
    with pytest.raises(UnknownConnectorError, match="nope"):
        reg.load_enabled(["nope"], {})


def test_invalid_config_names_fields_not_values() -> None:
    class StrictConfig(BaseModel):
        model_config = ConfigDict(extra="forbid")
        default_level: str

    reg = ConnectorRegistry()

    @reg.register
    class Strict(FakeConnector):
        name: ClassVar[str] = "strict"
        config_model: ClassVar[type[BaseModel]] = StrictConfig

    with pytest.raises(InvalidConnectorConfigError) as info:
        reg.validate_config("strict", {"default_level": 3, "token": "s3cret-value"})
    assert "default_level" in str(info.value)
    assert "token" in str(info.value)
    assert "s3cret-value" not in str(info.value)


async def test_fake_backfill_changes_fetch_acl() -> None:
    c = FakeConnector()
    folder = DocumentRef(source="fake", external_id="f1", is_folder=True)
    doc = DocumentRef(source="fake", external_id="d1", parents=("f1",), version="1")
    acl = AclResult(entries=[AclEntry(principal_type="user", principal_id="u@x.test")])
    cursor0 = await c.start_cursor()
    c.put(doc, FetchedContent(data=b"hi", mime_type="text/plain"), acl)
    c.put(folder)

    # Folders come first so the brain can resolve ancestry before files.
    assert [d.external_id async for d in c.backfill()] == ["f1", "d1"]
    page = await c.changes(cursor0)
    assert [ch.external_id for ch in page.changes] == ["d1", "f1"]
    assert (await c.changes(page.next_cursor)).changes == []
    assert (await c.fetch(doc)).data == b"hi"
    assert await c.sync_acl(doc) == acl
    with pytest.raises(SkipDocument):
        await c.fetch(folder)

    c.remove("d1")
    page2 = await c.changes(page.next_cursor)
    assert page2.changes[0].removed is True
    assert await c.get_document("d1") is None


async def test_default_sync_groups_and_webhook() -> None:
    c = FakeConnector()
    assert [m async for m in c.sync_groups()] == []
    assert FakeConnector.verify_webhook({}, "secret") is None
