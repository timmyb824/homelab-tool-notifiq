import logging
import threading
import time
from collections.abc import Callable

import pika
from pika.exceptions import AMQPError

from src.config import RabbitMQSettings
from src.delivery import DeadLetter, ShutdownRequested, backoff_seconds
from src.health import ConsumerState
from src.metrics import MESSAGES_DEAD_LETTERED

# Handles one message body; `wait` sleeps between delivery retries.
MessageHandler = Callable[[bytes, Callable[[float], None]], DeadLetter | None]


def run_rabbitmq_consumer(
    settings: RabbitMQSettings,
    handle_message: MessageHandler,
    stop_event: threading.Event,
    state: ConsumerState,
) -> None:
    """
    Consume the queue until stop_event is set, reconnecting forever after any
    connection loss. A message is acknowledged only after it was delivered (or
    dead-lettered); unacknowledged messages are requeued by the broker.

    shortcut: no RabbitMQ dead-letter queue, a dead-lettered message is logged
    and acknowledged (dropped); add one only if this backend outlives the
    Kafka migration.
    """
    connection_attempt = 0
    while not stop_event.is_set():
        connection = None
        try:
            connection = pika.BlockingConnection(
                pika.ConnectionParameters(
                    host=settings.host,
                    port=settings.port,
                    virtual_host=settings.virtual_host,
                    credentials=pika.PlainCredentials(settings.user, settings.password),
                    heartbeat=60,
                )
            )
            open_connection = connection
            channel = open_connection.channel()
            channel.queue_declare(queue=settings.queue, durable=True)
            channel.basic_qos(prefetch_count=1)
            state.connected = True
            connection_attempt = 0
            logging.info(f"Listening for messages on queue '{settings.queue}'...")

            def wait(seconds: float) -> None:
                """Sleep while still servicing heartbeats; abort promptly on shutdown."""
                deadline = time.monotonic() + seconds
                while (remaining := deadline - time.monotonic()) > 0:
                    state.mark_alive()
                    open_connection.sleep(min(1.0, remaining))
                    if stop_event.is_set():
                        raise ShutdownRequested

            for method, _, body in channel.consume(
                settings.queue, inactivity_timeout=1
            ):
                state.mark_alive()
                if stop_event.is_set():
                    break
                if method is None or body is None:
                    continue
                if dead_letter := handle_message(body, wait):
                    MESSAGES_DEAD_LETTERED.labels(
                        backend="rabbitmq", reason=dead_letter.reason
                    ).inc()
                channel.basic_ack(method.delivery_tag)
        except ShutdownRequested:
            logging.info("Shutdown requested mid-retry; message left unacknowledged")
        except (AMQPError, OSError) as error:
            connection_attempt += 1
            delay = backoff_seconds(connection_attempt)
            logging.error(
                f"RabbitMQ connection lost: {error!r}; reconnecting in {delay}s"
            )
            state.connected = False
            state.mark_alive()
            stop_event.wait(delay)
        finally:
            state.connected = False
            if connection is not None and connection.is_open:
                try:
                    connection.close()
                except (AMQPError, OSError) as error:
                    logging.warning(f"Error closing RabbitMQ connection: {error}")
