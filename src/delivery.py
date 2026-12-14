import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from src.metrics import (
    MESSAGE_PROCESSING_TIME,
    MESSAGES_DEAD_LETTERED,
    MESSAGES_DELIVERED,
    MESSAGES_ERRORS,
    MESSAGES_PICKED_UP,
)
from src.pushover import (
    PermanentDeliveryError,
    PushoverClient,
    TransientDeliveryError,
)

DEFAULT_PUSHOVER_APP = "default"
MAX_BACKOFF_SECONDS = 60
# Fields consumed by notifiq itself; everything else is forwarded to Pushover.
# "channels" is a leftover from the multi-notifier days and is ignored.
RESERVED_FIELDS = {"title", "message", "channels", "pushover_app"}


class ShutdownRequested(Exception):
    """Raised by a backend's wait function so an in-flight message is left unacknowledged."""


@dataclass(frozen=True)
class DeadLetter:
    """Why a message can never be delivered; the backend decides where it goes."""

    reason: str
    detail: str


def backoff_seconds(attempt: int) -> int:
    """Exponential backoff: 1s, 2s, 4s ... capped at MAX_BACKOFF_SECONDS. `attempt` starts at 1."""
    return min(2 ** (attempt - 1), MAX_BACKOFF_SECONDS)


def parse_message(body: bytes) -> dict[str, Any]:
    """Decode the message body into a JSON object; raises PermanentDeliveryError otherwise."""
    try:
        parsed = json.loads(body)
    except ValueError as error:
        raise PermanentDeliveryError(
            f"body is not valid JSON: {error}", "invalid_json"
        ) from error
    if not isinstance(parsed, dict):
        raise PermanentDeliveryError(
            "body is valid JSON but not an object", "invalid_json"
        )
    return parsed


def choose_pushover_client(
    message: dict[str, Any], pushover_clients: dict[str, PushoverClient]
) -> PushoverClient:
    """Pick the app named by `pushover_app`, or the 'default' app when none is named."""
    app_name = str(message.get("pushover_app") or DEFAULT_PUSHOVER_APP).lower()
    if app_name not in pushover_clients:
        raise PermanentDeliveryError(
            f"unknown pushover_app '{app_name}'; configured apps: {sorted(pushover_clients)}",
            "unknown_pushover_app",
        )
    return pushover_clients[app_name]


def send_once(
    body: bytes, pushover_clients: dict[str, PushoverClient]
) -> tuple[str, str]:
    """Parse and send one message a single time; returns (title, message) for logging."""
    message = parse_message(body)
    client = choose_pushover_client(message, pushover_clients)
    title = message.get("title", "Notification")
    text = message.get("message", str(message))
    extra_fields = {k: v for k, v in message.items() if k not in RESERVED_FIELDS}
    client.send(title, text, **extra_fields)
    return title, text


def process_message(
    body: bytes,
    *,
    backend: str,
    pushover_clients: dict[str, PushoverClient],
    wait: Callable[[float], None],
) -> DeadLetter | None:
    """
    Deliver one message, retrying transient failures forever with capped backoff.

    Returns None once delivered, or a DeadLetter if the message can never be
    delivered. `wait(seconds)` sleeps between attempts and must raise
    ShutdownRequested when the process is stopping, so the message stays
    unacknowledged and is redelivered on the next start.
    """
    started_at = time.monotonic()
    MESSAGES_PICKED_UP.labels(backend=backend).inc()
    attempt = 0
    while True:
        attempt += 1
        try:
            title, _ = send_once(body, pushover_clients)
        except PermanentDeliveryError as error:
            MESSAGES_ERRORS.labels(backend=backend).inc()
            MESSAGES_DEAD_LETTERED.labels(backend=backend, reason=error.reason).inc()
            logging.error(f"Dead-lettering message ({error.reason}): {error}")
            return DeadLetter(reason=error.reason, detail=str(error))
        except TransientDeliveryError as error:
            MESSAGES_ERRORS.labels(backend=backend).inc()
            delay = backoff_seconds(attempt)
            logging.warning(
                f"Delivery attempt {attempt} failed, retrying in {delay}s: {error}"
            )
            wait(delay)
            continue
        except Exception as error:
            # A malformed field (e.g. a non-string device list) must not crash-loop the
            # consumer on a message it can never send; dead-letter it like any bad input.
            MESSAGES_ERRORS.labels(backend=backend).inc()
            MESSAGES_DEAD_LETTERED.labels(
                backend=backend, reason="unexpected_error"
            ).inc()
            logging.exception("Dead-lettering message (unexpected_error)")
            return DeadLetter(reason="unexpected_error", detail=repr(error))
        MESSAGES_DELIVERED.labels(backend=backend).inc()
        MESSAGE_PROCESSING_TIME.labels(backend=backend).observe(
            time.monotonic() - started_at
        )
        logging.info(f"Delivered '{title}' after {attempt} attempt(s)")
        return None
