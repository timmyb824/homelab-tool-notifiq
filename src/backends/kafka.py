import logging
import threading
import time
from collections.abc import Callable

from confluent_kafka import Consumer, KafkaException, Message, Producer

from src.config import KafkaSettings
from src.delivery import DeadLetter, ShutdownRequested, backoff_seconds
from src.health import ConsumerState
from src.metrics import MESSAGES_DEAD_LETTERED

# Handles one message body; `wait` sleeps between delivery retries.
MessageHandler = Callable[[bytes, Callable[[float], None]], DeadLetter | None]

METADATA_TIMEOUT_SECONDS = 10
BROKER_PROBE_INTERVAL_SECONDS = 10
# Retries can last as long as a Pushover outage and poll() is not called meanwhile, so
# allow a long gap before the broker evicts us from the group (librdkafka's maximum is 24h).
# If an outage outlasts it the commit fails and the message is simply redelivered.
MAX_POLL_INTERVAL_MS = "86400000"


class MissingTopicError(Exception):
    """A required topic does not exist; notifiq never creates topics itself."""


def build_client_config(
    settings: KafkaSettings,
    defaults: dict[str, str] | None = None,
    enforced: dict[str, str | bool] | None = None,
) -> dict[str, str | bool]:
    """
    Merge `defaults`, then KAFKA_CONF_* overrides, then `enforced` settings.
    Enforced settings (delivery safety) cannot be overridden from the environment.
    """
    return {
        "bootstrap.servers": settings.bootstrap_servers,
        **(defaults or {}),
        **settings.librdkafka_overrides,
        **(enforced or {}),
    }


def wait_for_topics(
    consumer: Consumer,
    settings: KafkaSettings,
    stop_event: threading.Event,
    state: ConsumerState,
) -> None:
    """
    Block until both topics are confirmed to exist, retrying while the broker is
    unreachable. Raises MissingTopicError at once if the broker answers but a
    topic is absent (a permanent misconfiguration; exit so it shows as a crash).
    """
    attempt = 0
    while not stop_event.is_set():
        try:
            known_topics = consumer.list_topics(timeout=METADATA_TIMEOUT_SECONDS).topics
        except KafkaException as error:
            attempt += 1
            delay = backoff_seconds(attempt)
            logging.error(f"Kafka broker unreachable: {error}; retrying in {delay}s")
            state.mark_alive()
            stop_event.wait(delay)
            continue
        for required_topic in (settings.topic, settings.dead_letter_topic):
            if required_topic not in known_topics or known_topics[required_topic].error:
                raise MissingTopicError(
                    f"Kafka topic '{required_topic}' does not exist; create it before starting notifiq"
                )
        return


def publish_dead_letter(
    producer: Producer,
    settings: KafkaSettings,
    message: Message,
    dead_letter: DeadLetter,
) -> None:
    """
    Copy the original message body to the dead-letter topic with the reason and
    source position in headers. Raises KafkaException if it cannot be stored, so
    the offset is not committed and the message is not lost.
    """
    delivery_errors: list[object] = []
    producer.produce(
        settings.dead_letter_topic,
        value=message.value(),
        headers={
            "dead-letter-reason": dead_letter.reason,
            "dead-letter-detail": dead_letter.detail,
            "source-topic": message.topic() or "",
            "source-partition": str(message.partition()),
            "source-offset": str(message.offset()),
        },
        on_delivery=lambda error, _message: error and delivery_errors.append(error),
    )
    if producer.flush(timeout=30) > 0 or delivery_errors:
        raise KafkaException(
            f"could not write to dead-letter topic: {delivery_errors or 'timed out'}"
        )


def publish_dead_letter_until_stored(
    producer: Producer,
    settings: KafkaSettings,
    message: Message,
    dead_letter: DeadLetter,
    wait: Callable[[float], None],
) -> None:
    """Retry publish_dead_letter with backoff until stored; counts the metric once it is."""
    attempt = 0
    while True:
        try:
            publish_dead_letter(producer, settings, message, dead_letter)
        except KafkaException as error:
            attempt += 1
            delay = backoff_seconds(attempt)
            logging.error(f"Dead-letter write failed: {error}; retrying in {delay}s")
            wait(delay)
            continue
        MESSAGES_DEAD_LETTERED.labels(backend="kafka", reason=dead_letter.reason).inc()
        return


def run_kafka_consumer(
    settings: KafkaSettings,
    handle_message: MessageHandler,
    stop_event: threading.Event,
    state: ConsumerState,
) -> None:
    """
    Consume the topic until stop_event is set. The offset is committed only after
    a message was delivered or copied to the dead-letter topic (at-least-once).
    librdkafka reconnects to the broker on its own; this loop only reports
    connectivity to the health state.
    """
    consumer = Consumer(
        build_client_config(
            settings,
            defaults={
                "group.id": settings.consumer_group_id,
                "max.poll.interval.ms": MAX_POLL_INTERVAL_MS,
            },
            # Committing early or skipping to `latest` would lose alerts.
            enforced={"enable.auto.commit": False, "auto.offset.reset": "earliest"},
        )
    )
    producer = Producer(build_client_config(settings))

    last_probe_at = 0.0

    def refresh_connectivity() -> None:
        """Probe the broker at most every BROKER_PROBE_INTERVAL_SECONDS and update /readyz."""
        nonlocal last_probe_at
        if time.monotonic() - last_probe_at > BROKER_PROBE_INTERVAL_SECONDS:
            last_probe_at = time.monotonic()
            state.connected = probe_broker(consumer)

    def wait(seconds: float) -> None:
        """Sleep between retries; abort promptly on shutdown, keep /readyz honest."""
        deadline = time.monotonic() + seconds
        while (remaining := deadline - time.monotonic()) > 0:
            state.mark_alive()
            refresh_connectivity()
            if stop_event.wait(min(1.0, remaining)):
                raise ShutdownRequested

    try:
        wait_for_topics(consumer, settings, stop_event, state)
        consumer.subscribe([settings.topic])
        logging.info(f"Listening for messages on topic '{settings.topic}'...")
        while not stop_event.is_set():
            state.mark_alive()
            refresh_connectivity()
            if (message := consumer.poll(1.0)) is None:
                continue
            if message_error := message.error():
                logging.warning(f"Kafka consumer error: {message_error}")
                continue
            try:
                dead_letter = handle_message(message.value() or b"", wait)
                if dead_letter is not None:
                    publish_dead_letter_until_stored(
                        producer, settings, message, dead_letter, wait
                    )
            except ShutdownRequested:
                logging.info("Shutdown requested mid-retry; offset not committed")
                break
            try:
                consumer.commit(message=message, asynchronous=False)
            except KafkaException as error:
                # The group will redeliver from the last committed offset: a duplicate, not a loss.
                logging.warning(
                    f"Offset commit failed, message may be redelivered: {error}"
                )
    finally:
        state.connected = False
        consumer.close()


def probe_broker(consumer: Consumer) -> bool:
    """True if the broker answers a metadata request; used only for /readyz."""
    try:
        consumer.list_topics(timeout=2)
        return True
    except KafkaException:
        return False
