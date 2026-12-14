import argparse
import json
import os

import pika
from confluent_kafka import Producer
from rich.console import Console

from src.backends.kafka import build_client_config
from src.config import load_kafka_settings


def publish_to_rabbitmq(body: str) -> None:
    """Publish a persistent message to the RABBITMQ_QUEUE queue."""
    queue = os.environ.get("RABBITMQ_QUEUE", "alerts")
    credentials = pika.PlainCredentials(
        os.environ.get("RABBITMQ_USER", "guest"),
        os.environ.get("RABBITMQ_PASS", "guest"),
    )
    connection = pika.BlockingConnection(
        pika.ConnectionParameters(
            host=os.environ.get("RABBITMQ_HOST", "localhost"),
            port=int(os.environ.get("RABBITMQ_PORT", "5672")),
            virtual_host=os.environ.get("RABBITMQ_VHOST", "/"),
            credentials=credentials,
        )
    )
    channel = connection.channel()
    channel.queue_declare(queue=queue, durable=True)
    channel.basic_publish(
        exchange="",
        routing_key=queue,
        body=body,
        properties=pika.BasicProperties(delivery_mode=2),
    )
    connection.close()


def publish_to_kafka(body: str) -> None:
    """Publish to the KAFKA_TOPIC topic and wait until the broker has stored it."""
    settings = load_kafka_settings(os.environ)
    producer = Producer(build_client_config(settings))
    delivery_errors: list[object] = []
    producer.produce(
        settings.topic,
        value=body,
        on_delivery=lambda error, _message: error and delivery_errors.append(error),
    )
    if producer.flush(timeout=10) > 0 or delivery_errors:
        raise SystemExit(
            f"Kafka did not accept the message: {delivery_errors or 'timed out'}"
        )


def main() -> None:
    """Send one test notification to the broker named by MESSAGE_BROKER (kafka or rabbitmq)."""
    parser = argparse.ArgumentParser(
        description="Send a test notification to the message broker."
    )
    parser.add_argument(
        "--title", default="Test Notification", help="Notification title"
    )
    parser.add_argument(
        "--message",
        default="Hello from the producer script!",
        help="Notification message",
    )
    parser.add_argument("--priority", help="Pushover priority, e.g. high or -1")
    parser.add_argument("--pushover_device", help="Pushover device name")
    parser.add_argument(
        "--pushover_app",
        help="Pushover application to use (e.g. infra); default if omitted",
    )
    args = parser.parse_args()

    message = {"title": args.title, "message": args.message}
    for field in ("priority", "pushover_device", "pushover_app"):
        if value := getattr(args, field):
            message[field] = value
    body = json.dumps(message)

    broker = os.environ.get("MESSAGE_BROKER", "").lower()
    if broker == "kafka":
        publish_to_kafka(body)
    elif broker == "rabbitmq":
        publish_to_rabbitmq(body)
    else:
        raise SystemExit("Set MESSAGE_BROKER to 'kafka' or 'rabbitmq'")
    Console().print(f"Sent via {broker}: {message}")


if __name__ == "__main__":
    main()
