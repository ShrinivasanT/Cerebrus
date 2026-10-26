"""Settings validation."""

import pytest
from pydantic import ValidationError

from brain_api.testing import make_settings


def test_defaults() -> None:
    s = make_settings()
    assert s.embeddings_backend == "fake"
    assert s.embedding_dim == 1536
    assert s.litellm_brain_key is None


def test_blank_token_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(brain_api_token="  ")


def test_missing_token_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(brain_api_token=None)


def test_blank_key_is_none() -> None:
    assert make_settings(litellm_brain_key="").litellm_brain_key is None


def test_gateway_needs_key_and_model() -> None:
    with pytest.raises(ValidationError):
        make_settings(embeddings_backend="gateway", embedding_model="m")
    with pytest.raises(ValidationError):
        make_settings(embeddings_backend="gateway", litellm_brain_key="k")
    s = make_settings(embeddings_backend="gateway", litellm_brain_key="k", embedding_model="m")
    assert s.embeddings_backend == "gateway"
