import pytest
from pydantic import ValidationError

from agent.settings import AgentSettings

BASE = {
    "database_url": "postgresql+asyncpg://u:p@db/x",
    "rabbitmq_url": "amqp://x",
    "brain_api_token": "s3cr3t-value",
}


def test_defaults() -> None:
    s = AgentSettings(**BASE)  # type: ignore[arg-type]
    assert s.agent_llm_backend == "fake"
    assert s.brain_api_url == "http://brain-api:8002"
    assert s.agent_history_turns == 6
    assert s.agent_rate_limit_per_minute == 20
    assert "s3cr3t-value" not in repr(s)


def test_gateway_needs_key() -> None:
    with pytest.raises(ValidationError):
        AgentSettings(**BASE, agent_llm_backend="gateway")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        AgentSettings(**BASE, agent_llm_backend="gateway", litellm_agent_key="  ")  # type: ignore[arg-type]
    s = AgentSettings(**BASE, agent_llm_backend="gateway", litellm_agent_key="k")  # type: ignore[arg-type]
    assert s.litellm_agent_key is not None


def test_blank_key_is_none_for_fake() -> None:
    assert AgentSettings(**BASE, litellm_agent_key="").litellm_agent_key is None  # type: ignore[arg-type]


def test_blank_token_rejected() -> None:
    with pytest.raises(ValidationError):
        AgentSettings(**{**BASE, "brain_api_token": " "})  # type: ignore[arg-type]


def test_tool_defaults() -> None:
    s = AgentSettings(**BASE)  # type: ignore[arg-type]
    assert s.composio_mode == "fake"
    assert s.composio_api_key is None
    assert s.toolkits == ("gmail", "googlecalendar", "github")
    assert s.composio_callback_url is None
    assert s.tool_approval_ttl_minutes == 10
    assert str(s.fake_composio_log) == "/var/lib/agent/fake-composio.jsonl"


def test_live_needs_composio_key() -> None:
    with pytest.raises(ValidationError):
        AgentSettings(**BASE, composio_mode="live")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        AgentSettings(**BASE, composio_mode="live", composio_api_key=" ")  # type: ignore[arg-type]
    s = AgentSettings(**BASE, composio_mode="live", composio_api_key="comp-secret-9")  # type: ignore[arg-type]
    assert s.composio_api_key is not None
    assert "comp-secret-9" not in repr(s)


def test_toolkits_validated_and_empty_disables() -> None:
    assert AgentSettings(**BASE, composio_toolkits="").toolkits == ()  # type: ignore[arg-type]
    s = AgentSettings(**BASE, composio_toolkits=" GitHub, gmail,github ")  # type: ignore[arg-type]
    assert s.toolkits == ("github", "gmail")
    with pytest.raises(ValidationError):
        AgentSettings(**BASE, composio_toolkits="gmail,slack")  # type: ignore[arg-type]


@pytest.mark.parametrize("ttl", [0, 61])
def test_approval_ttl_bounds(ttl: int) -> None:
    with pytest.raises(ValidationError):
        AgentSettings(**BASE, tool_approval_ttl_minutes=ttl)  # type: ignore[arg-type]


def test_callback_url_must_be_https() -> None:
    with pytest.raises(ValidationError):
        AgentSettings(**BASE, composio_callback_url="http://x.test/cb")  # type: ignore[arg-type]
    s = AgentSettings(**BASE, composio_callback_url="https://x.test/cb")  # type: ignore[arg-type]
    assert s.composio_callback_url == "https://x.test/cb"
    assert AgentSettings(**BASE, composio_callback_url="").composio_callback_url is None  # type: ignore[arg-type]
