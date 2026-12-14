import argparse
import logging
import signal
import sys
import threading
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, version
from types import FrameType

from rich.console import Console

from src.backends.kafka import MissingTopicError, run_kafka_consumer
from src.backends.rabbitmq import run_rabbitmq_consumer
from src.config import ConfigError, load_config
from src.delivery import DeadLetter, process_message
from src.health import consumer_state, start_health_server
from src.logging_config import setup_logging


def print_version_if_requested() -> None:
    """Handle --version: print the installed package version and exit."""
    parser = argparse.ArgumentParser(description="notifiq notification router.")
    parser.add_argument(
        "--version", action="store_true", help="Print the version and exit."
    )
    if not parser.parse_args().version:
        return
    console = Console()
    try:
        console.print(f"notifiq {version('notifiq')}")
    except PackageNotFoundError:
        console.print("[red]Package not found. Did you install it?[/red]")
    sys.exit(0)


def main() -> None:
    """Load config, start the probe server, and consume from the configured broker until stopped."""
    print_version_if_requested()
    setup_logging()
    try:
        config = load_config()
    except ConfigError as error:
        logging.error(f"Invalid configuration: {error}")
        sys.exit(1)

    stop_event = threading.Event()

    def request_shutdown(signal_number: int, _frame: FrameType | None) -> None:
        """Signal handler: ask the consumer loop to finish and exit cleanly."""
        logging.info(f"Received signal {signal_number}, shutting down gracefully...")
        stop_event.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)

    def handle_message(body: bytes, wait: Callable[[float], None]) -> DeadLetter | None:
        """Deliver one broker message to Pushover; see process_message."""
        return process_message(
            body,
            backend=config.message_broker,
            pushover_clients=config.pushover_clients,
            wait=wait,
        )

    start_health_server()
    logging.info(
        f"Starting notifiq with {config.message_broker} backend and Pushover apps {sorted(config.pushover_clients)}"
    )
    try:
        if config.kafka:
            run_kafka_consumer(config.kafka, handle_message, stop_event, consumer_state)
        elif config.rabbitmq:
            run_rabbitmq_consumer(
                config.rabbitmq, handle_message, stop_event, consumer_state
            )
    except MissingTopicError as error:
        logging.error(str(error))
        sys.exit(1)
    logging.info("Shutdown complete.")


if __name__ == "__main__":
    main()
