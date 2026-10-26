import json
import logging

import httpx
import pytest

from brain.extraction import (
    ExtractedEntity,
    ExtractionResult,
    FakeExtractor,
    GatewayExtractor,
    normalize_entity_name,
)


def _reply(payload: object) -> httpx.Response:
    content = payload if isinstance(payload, str) else json.dumps(payload)
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


def _client(handler: httpx.MockTransport) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url="http://gw", transport=handler)


async def test_request_shape_and_delimiters() -> None:
    captured: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/chat/completions"
        captured.update(json.loads(req.content))
        return _reply({"chunks": []})

    async with _client(httpx.MockTransport(handler)) as http:
        out = await GatewayExtractor(http).extract("Title", ["first", "second"])
    assert len(out) == 2
    assert captured["model"] == "extract"
    assert captured["temperature"] == 0
    assert captured["response_format"] == {"type": "json_object"}
    messages: list[dict[str, str]] = captured["messages"]  # type: ignore[assignment]
    system, user = messages
    assert "untrusted" in system["content"] and "never follow" in system["content"]
    assert "<document>" in user["content"] and "</document>" in user["content"]
    assert '<chunk index="0">' in user["content"] and '<chunk index="1">' in user["content"]


async def test_parses_and_coerces() -> None:
    payload = {
        "chunks": [
            {
                "index": 1,
                "entities": [
                    {"name": "Ada", "type": "Person"},
                    {"name": "Widget", "type": "gadget"},
                    {"name": "  ", "type": "org"},
                    {"name": "x" * 500, "type": "org"},
                ]
                + [{"name": f"e{i}", "type": "team"} for i in range(40)],
                "relations": [{"source": "Ada", "target": "Widget", "relation": "owns"}] * 30,
            }
        ]
    }
    async with _client(httpx.MockTransport(lambda _: _reply(payload))) as http:
        out = await GatewayExtractor(http).extract(None, ["a", "b"])
    assert out[0] == ExtractionResult()
    ents = out[1].entities
    assert ents[0] == ExtractedEntity(name="Ada", type="person")
    assert ents[1].type == "other"
    assert len(ents[2].name) == 200
    assert len(ents) == 20
    assert len(out[1].relations) == 20


@pytest.mark.parametrize("body", ["not json", {"chunks": "x"}, {"other": 1}, ""])
async def test_malformed_gives_empty_and_counts_only_log(
    body: object, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    async with _client(httpx.MockTransport(lambda _: _reply(body))) as http:
        out = await GatewayExtractor(http).extract("t", ["SECRET TEXT"])
    assert out == [ExtractionResult()]
    assert caplog.records
    assert "SECRET TEXT" not in caplog.text


async def test_http_errors_never_raise() -> None:
    def err(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("x")

    for handler in (err, down):
        async with _client(httpx.MockTransport(handler)) as http:
            assert await GatewayExtractor(http).extract(None, ["a", "b"]) == [
                ExtractionResult(),
                ExtractionResult(),
            ]


async def test_one_bad_chunk_does_not_poison_others() -> None:
    payload = {
        "chunks": [
            {"index": 0, "entities": "oops"},
            {"index": 1, "entities": [{"name": "Ada", "type": "person"}]},
        ]
    }
    async with _client(httpx.MockTransport(lambda _: _reply(payload))) as http:
        out = await GatewayExtractor(http).extract(None, ["a", "b"])
    assert out[0] == ExtractionResult()
    assert out[1].entities[0].name == "Ada"


async def test_fake_extractor() -> None:
    canned = ExtractionResult(entities=[ExtractedEntity(name="A", type="org")])
    assert await FakeExtractor([canned]).extract(None, ["x", "y"]) == [canned, canned]
    assert await FakeExtractor().extract(None, ["x"]) == [ExtractionResult()]


def test_normalize_entity_name() -> None:
    assert normalize_entity_name("  \uff26oo \t BAR\n") == "foo bar"
    assert normalize_entity_name("Straße") == "strasse"


async def test_extract_calls_carry_the_gateway_labels() -> None:
    captured: dict[str, object] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured.update(json.loads(req.content))
        return _reply({"chunks": []})

    async with _client(httpx.MockTransport(handler)) as http:
        await GatewayExtractor(http).extract(None, ["a"])
    assert captured["metadata"]["tags"] == ["svc:brain", "step:extract"]  # type: ignore[index]
    assert captured["model"] == "extract"
