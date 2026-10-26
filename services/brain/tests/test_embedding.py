import json
import math

import httpx
import pytest

from brain.embedding import EmbeddingError, FakeEmbedder, GatewayEmbedder, build_embedder


def _client(handler: httpx.MockTransport) -> httpx.AsyncClient:
    return httpx.AsyncClient(base_url="http://gw", transport=handler)


def _cos(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


async def test_gateway_batches_and_preserves_order() -> None:
    seen: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/v1/embeddings"
        body = json.loads(req.content)
        seen.append(body)
        # Return out of order; the client must sort by index.
        data = [{"index": i, "embedding": [float(t), 0.0]} for i, t in enumerate(body["input"])]
        return httpx.Response(200, json={"data": list(reversed(data))})

    async with _client(httpx.MockTransport(handler)) as http:
        emb = GatewayEmbedder(http, dim=2, batch_size=2, model_name="real-model")
        out = await emb.embed(["1", "2", "3", "4", "5"])
    assert [v[0] for v in out] == [1.0, 2.0, 3.0, 4.0, 5.0]
    assert [len(b["input"]) for b in seen] == [2, 2, 1]  # type: ignore[arg-type]
    assert all(b["model"] == "embedding" for b in seen)
    assert emb.model == "real-model"


async def test_gateway_dimension_mismatch() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 2.0, 3.0]}]})

    async with _client(httpx.MockTransport(handler)) as http:
        emb = GatewayEmbedder(http, dim=2, model_name="m")
        with pytest.raises(EmbeddingError, match="dimension"):
            await emb.embed(["a"])


@pytest.mark.parametrize("status", [401, 429, 500])
async def test_gateway_error_status_only(status: int) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status, text="secret-body sk-123")

    async with _client(httpx.MockTransport(handler)) as http:
        emb = GatewayEmbedder(http, dim=2, model_name="m")
        with pytest.raises(EmbeddingError) as exc:
            await emb.embed(["a"])
    assert str(status) in str(exc.value)
    assert "secret-body" not in str(exc.value)


async def test_gateway_malformed_and_unreachable() -> None:
    def bad(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"nope": 1})

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    for handler in (bad, down):
        async with _client(httpx.MockTransport(handler)) as http:
            with pytest.raises(EmbeddingError):
                await GatewayEmbedder(http, dim=2, model_name="m").embed(["a"])


async def test_fake_deterministic_unit_norm_and_counts() -> None:
    emb = FakeEmbedder()
    a1, a2 = await emb.embed(["hello world", "hello world"])
    assert a1 == a2
    assert len(a1) == 1536
    assert math.isclose(math.sqrt(sum(x * x for x in a1)), 1.0, rel_tol=1e-9)
    assert (emb.calls, emb.inputs, emb.model) == (1, 2, "fake-embedding")
    assert (await FakeEmbedder().embed(["hello world"]))[0] == a1


async def test_fake_similarity_ordering() -> None:
    emb = FakeEmbedder()
    q, close, far = await emb.embed(
        ["robot arm gripper torque", "the robot arm gripper has high torque", "quarterly payroll"]
    )
    assert _cos(q, close) > _cos(q, far)
    assert _cos(q, close) > 0.3


def test_build_embedder() -> None:
    assert isinstance(build_embedder("fake", http=None, dim=1536, model_name="x"), FakeEmbedder)
    with pytest.raises(ValueError):
        build_embedder("gateway", http=None, dim=1536, model_name="x")


@pytest.mark.parametrize(
    ("kwargs", "step"), [({}, "embed_ingest"), ({"step": "embed_query"}, "embed_query")]
)
async def test_gateway_calls_are_labelled_with_the_step(kwargs: dict[str, str], step: str) -> None:
    bodies: list[dict[str, object]] = []

    def handler(req: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(req.content))
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1.0, 2.0]}]})

    async with _client(httpx.MockTransport(handler)) as http:
        await GatewayEmbedder(http, dim=2, model_name="m", **kwargs).embed(["secret text"])
    assert bodies[0]["metadata"]["tags"] == ["svc:brain", f"step:{step}"]  # type: ignore[index]
    assert "user" not in bodies[0]
    assert bodies[0]["model"] == "embedding"


def test_build_embedder_passes_the_step() -> None:
    http = httpx.AsyncClient(base_url="http://gw")
    emb = build_embedder("gateway", http=http, dim=2, model_name="m", step="embed_query")
    assert isinstance(emb, GatewayEmbedder)
    assert emb._step == "embed_query"
