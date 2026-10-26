"""Settings: webhook secrets."""

from event_receiver.settings import EventReceiverSettings

BASE = {"database_url": "postgresql+asyncpg://u:p@h/d", "rabbitmq_url": "amqp://u:p@h/"}


def test_blank_token_is_unset() -> None:
    s = EventReceiverSettings(google_drive_webhook_token="  ", **BASE)  # type: ignore[arg-type]
    assert s.google_drive_webhook_token is None
    assert s.webhook_secrets() == {}


def test_token_maps_to_google_drive() -> None:
    s = EventReceiverSettings(google_drive_webhook_token="abc", **BASE)  # type: ignore[arg-type]
    assert s.webhook_secrets() == {"google_drive": "abc"}
    assert "abc" not in repr(s)
