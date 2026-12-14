import logging
from typing import Any

import httpx

PUSHOVER_API_URL = "https://api.pushover.net/1/messages.json"

PUSHOVER_PRIORITY_MAP = {
    "min": -2,
    "lowest": -2,
    "low": -1,
    "moderate": -1,
    "normal": 0,
    "default": 0,
    "medium": 0,
    "high": 1,
    "critical": 1,
    "emergency": 2,
    "max": 2,
}

# Message fields forwarded to Pushover untouched when present.
PASSTHROUGH_FIELDS = (
    "device",
    "sound",
    "timestamp",
    "url",
    "url_title",
    "ttl",
    "retry",
    "expire",
    "callback",
)
# Pushover rejects priority 2 without these; used when the message omits them.
EMERGENCY_DEFAULTS = {"retry": 60, "expire": 3600}


class TransientDeliveryError(Exception):
    """Delivery failed for a reason that may clear up on its own; retry."""


class PermanentDeliveryError(Exception):
    """Delivery can never succeed as sent; dead-letter instead of retrying."""

    def __init__(self, detail: str, reason: str = "permanent_error") -> None:
        """Keep a human-readable `detail` and a short `reason` label for metrics and headers."""
        super().__init__(detail)
        self.reason = reason


def map_pushover_priority(priority: Any) -> int:
    """Accept an int-like value or a name such as "high"; unknown names mean 0."""
    try:
        return int(priority)
    except (TypeError, ValueError):
        return PUSHOVER_PRIORITY_MAP.get(str(priority).strip().lower(), 0)


class PushoverClient:
    """Sends notifications to one Pushover application (one API token + user key)."""

    def __init__(self, token: str, user_key: str) -> None:
        """Store the Pushover application token and the user (or group) key."""
        self.token = token
        self.user_key = user_key

    def send(self, title: str, message: str, **fields: Any) -> None:
        """
        Post one notification to Pushover.
        Raises TransientDeliveryError (network, timeout, 5xx, 429) or
        PermanentDeliveryError (any other HTTP error).
        """
        data: dict[str, Any] = {
            "token": self.token,
            "user": self.user_key,
            "message": message,
            "html": fields.get("html", 1),
        }
        if title:
            data["title"] = title
        if "priority" in fields:
            data["priority"] = map_pushover_priority(fields["priority"])
        if "pushover_device" in fields:
            devices = fields["pushover_device"]
            data["device"] = ",".join(devices) if isinstance(devices, list) else devices
        if data.get("priority") == 2:
            data = {**EMERGENCY_DEFAULTS, **data}
        for name in PASSTHROUGH_FIELDS:
            if name in fields:
                data[name] = fields[name]

        files = None
        if "attachment" in fields:
            files = {"attachment": fields["attachment"]}
        elif "attachment_base64" in fields:
            data["attachment_base64"] = fields["attachment_base64"]
            if "attachment_type" in fields:
                data["attachment_type"] = fields["attachment_type"]

        try:
            response = httpx.post(PUSHOVER_API_URL, data=data, files=files, timeout=5.0)
        except httpx.HTTPError as error:
            raise TransientDeliveryError(f"pushover request failed: {error}") from error

        if response.status_code == 429 or response.status_code >= 500:
            raise TransientDeliveryError(
                f"pushover status={response.status_code} body={response.text}"
            )
        if response.status_code >= 300:  # redirects are not followed, so not accepted
            raise PermanentDeliveryError(
                f"pushover status={response.status_code} body={response.text}"
            )
        logging.info(f"pushover accepted notification: status={response.status_code}")
