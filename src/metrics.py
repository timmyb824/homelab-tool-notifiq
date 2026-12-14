from prometheus_client import Counter, Histogram

# Metric names are unchanged from the RabbitMQ-only version; the `channel` label became `backend`.
MESSAGES_PICKED_UP = Counter(
    "notifiq_messages_picked_total",
    "Total number of messages picked up from the message broker.",
    labelnames=["backend"],
)
MESSAGES_DELIVERED = Counter(
    "notifiq_messages_delivered_total",
    "Total number of messages successfully delivered.",
    labelnames=["backend"],
)
MESSAGES_ERRORS = Counter(
    "notifiq_message_errors_total",
    "Total number of failed delivery attempts (each retry that fails counts once).",
    labelnames=["backend"],
)
MESSAGES_DEAD_LETTERED = Counter(
    "notifiq_dead_lettered_total",
    "Total number of messages given up on because they can never be delivered.",
    labelnames=["backend", "reason"],
)
MESSAGE_PROCESSING_TIME = Histogram(
    "notifiq_message_processing_seconds",
    "Time spent processing and delivering a message, including retries (seconds).",
    labelnames=["backend"],
)
