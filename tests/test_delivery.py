import json

import pytest

from src.delivery import ShutdownRequested, backoff_seconds, process_message
from src.pushover import PermanentDeliveryError, TransientDeliveryError


class FakeClient:
    """Stands in for PushoverClient; raises queued errors first, then succeeds."""

    def __init__(self, errors: list[Exception] | None = None) -> None:
        """Queue the errors to raise on successive send() calls."""
        self.errors = list(errors or [])
        self.sent: list[tuple[str, str, dict]] = []

    def send(self, title: str, message: str, **fields: object) -> None:
        """Record the call, or raise the next queued error."""
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append((title, message, fields))


def deliver(body: object, clients: dict, waits: list[float] | None = None):
    """Run process_message with a recording wait function."""
    recorded = waits if waits is not None else []
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return process_message(
        raw, backend="test", pushover_clients=clients, wait=recorded.append
    )


def test_delivers_to_default_app_and_forwards_extra_fields_but_not_channels() -> None:
    """Missing pushover_app uses 'default'; `channels` is ignored, other fields pass through."""
    client = FakeClient()
    result = deliver(
        {"title": "T", "message": "M", "channels": ["ntfy"], "priority": "high"},
        {"default": client},
    )
    assert result is None
    assert client.sent == [("T", "M", {"priority": "high"})]


def test_pushover_app_selects_named_client() -> None:
    """A named pushover_app is routed to that app, not the default."""
    infra, default = FakeClient(), FakeClient()
    deliver(
        {"message": "M", "pushover_app": "infra"}, {"default": default, "infra": infra}
    )
    assert len(infra.sent) == 1 and not default.sent


def test_unknown_pushover_app_is_dead_lettered() -> None:
    """An unknown app fails fast instead of falling back to another app."""
    result = deliver(
        {"message": "M", "pushover_app": "nope"}, {"default": FakeClient()}
    )
    assert result is not None and result.reason == "unknown_pushover_app"


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]"])
def test_invalid_body_is_dead_lettered(body: bytes) -> None:
    """Non-JSON and non-object bodies can never succeed."""
    result = deliver(body, {"default": FakeClient()})
    assert result is not None and result.reason == "invalid_json"


def test_permanent_pushover_error_is_dead_lettered_without_retry() -> None:
    """A 4xx-style error goes straight to the dead letter with no waiting."""
    waits: list[float] = []
    result = deliver(
        {"message": "M"},
        {"default": FakeClient([PermanentDeliveryError("bad token")])},
        waits,
    )
    assert result is not None and result.reason == "permanent_error"
    assert waits == []


def test_transient_errors_retry_with_backoff_until_success() -> None:
    """Transient failures wait 1s, 2s, 4s and then deliver; nothing is dead-lettered."""
    waits: list[float] = []
    client = FakeClient([TransientDeliveryError("x")] * 3)
    assert deliver({"message": "M"}, {"default": client}, waits) is None
    assert waits == [1, 2, 4]
    assert len(client.sent) == 1


def test_backoff_is_capped() -> None:
    """Backoff never exceeds 60 seconds."""
    assert [backoff_seconds(n) for n in (1, 6, 7, 20)] == [1, 32, 60, 60]


def test_shutdown_during_retry_propagates() -> None:
    """ShutdownRequested from wait() escapes so the backend leaves the message unacknowledged."""

    def stop(_seconds: float) -> None:
        """Simulate SIGTERM arriving during the wait."""
        raise ShutdownRequested

    with pytest.raises(ShutdownRequested):
        process_message(
            b'{"message": "M"}',
            backend="test",
            pushover_clients={"default": FakeClient([TransientDeliveryError("x")])},
            wait=stop,
        )


def test_unexpected_exception_is_dead_lettered_not_raised() -> None:
    """A malformed field that makes send() blow up must dead-letter, not crash the consumer."""
    result = deliver(
        {"message": "M", "pushover_device": [1]},
        {"default": FakeClient([TypeError("bad")])},
    )
    assert result is not None and result.reason == "unexpected_error"
