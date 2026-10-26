import pytest

ENV_VARS = [
    "TELEGRAM_MODE",
    "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_WEBHOOK_SECRET",
    "EVENT_RECEIVER_PUBLIC_URL",
    "RABBITMQ_URL",
    "FAKE_TELEGRAM_OUTBOX",
    "TELEGRAM_POLL_TIMEOUT",
]


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)
