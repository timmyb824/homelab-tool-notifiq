import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field

from src.pushover import PushoverClient

SUPPORTED_BROKERS = ("kafka", "rabbitmq")
PUSHOVER_TOKEN_VARIABLE = re.compile(r"^PUSHOVER_(?P<app>.+)_TOKEN$")
KAFKA_PASSTHROUGH_PREFIX = "KAFKA_CONF_"


class ConfigError(Exception):
    """Raised at startup when the environment is missing or has invalid settings."""


@dataclass(frozen=True)
class RabbitMQSettings:
    """Connection settings for the RabbitMQ backend."""

    host: str
    port: int
    user: str
    password: str
    queue: str
    virtual_host: str


@dataclass(frozen=True)
class KafkaSettings:
    """Connection settings for the Kafka backend."""

    bootstrap_servers: str
    topic: str
    dead_letter_topic: str
    consumer_group_id: str
    # librdkafka settings taken from KAFKA_CONF_* variables, e.g. {"security.protocol": "SASL_PLAINTEXT"}.
    librdkafka_overrides: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Config:
    """Everything notifiq needs to start, built once from environment variables."""

    message_broker: str
    pushover_clients: dict[str, PushoverClient]
    rabbitmq: RabbitMQSettings | None
    kafka: KafkaSettings | None


def load_pushover_clients(environment: Mapping[str, str]) -> dict[str, PushoverClient]:
    """
    Build one PushoverClient per application from PUSHOVER_<APP>_TOKEN and
    PUSHOVER_<APP>_USER_KEY pairs. The app name is the lowercased <APP> part.
    """
    clients: dict[str, PushoverClient] = {}
    for variable_name, token in environment.items():
        if not (match := PUSHOVER_TOKEN_VARIABLE.match(variable_name)) or not token:
            continue
        app_name = match.group("app")
        user_key_variable = f"PUSHOVER_{app_name}_USER_KEY"
        if not (user_key := environment.get(user_key_variable)):
            raise ConfigError(f"{variable_name} is set but {user_key_variable} is not")
        if app_name.lower() in clients:
            raise ConfigError(
                f"Pushover app '{app_name.lower()}' is configured more than once (names are case-insensitive)"
            )
        clients[app_name.lower()] = PushoverClient(token, user_key)
    if not clients:
        raise ConfigError(
            "No Pushover apps configured; set PUSHOVER_<APP>_TOKEN and PUSHOVER_<APP>_USER_KEY"
        )
    return clients


def load_kafka_settings(environment: Mapping[str, str]) -> KafkaSettings:
    """Read KAFKA_* variables; KAFKA_CONF_<NAME> becomes the librdkafka setting <name> with dots."""
    if not (bootstrap_servers := environment.get("KAFKA_BOOTSTRAP_SERVERS")):
        raise ConfigError(
            "KAFKA_BOOTSTRAP_SERVERS is required when MESSAGE_BROKER=kafka"
        )
    librdkafka_overrides = {
        name[len(KAFKA_PASSTHROUGH_PREFIX) :].lower().replace("_", "."): value
        for name, value in environment.items()
        if name.startswith(KAFKA_PASSTHROUGH_PREFIX)
    }
    topic = environment.get("KAFKA_TOPIC", "alerts")
    dead_letter_topic = environment.get("KAFKA_DEAD_LETTER_TOPIC", "alerts-dead-letter")
    if topic == dead_letter_topic:
        raise ConfigError(
            "KAFKA_TOPIC and KAFKA_DEAD_LETTER_TOPIC must differ, or dead letters are re-consumed forever"
        )
    return KafkaSettings(
        bootstrap_servers=bootstrap_servers,
        topic=topic,
        dead_letter_topic=dead_letter_topic,
        consumer_group_id=environment.get("KAFKA_CONSUMER_GROUP_ID", "notifiq"),
        librdkafka_overrides=librdkafka_overrides,
    )


def load_rabbitmq_settings(environment: Mapping[str, str]) -> RabbitMQSettings:
    """Read RABBITMQ_* variables, keeping the defaults notifiq has always used."""
    return RabbitMQSettings(
        host=environment.get("RABBITMQ_HOST", "rabbitmq"),
        port=int(environment.get("RABBITMQ_PORT", "5672")),
        user=environment.get("RABBITMQ_USER", "guest"),
        password=environment.get("RABBITMQ_PASS", "guest"),
        queue=environment.get("RABBITMQ_QUEUE", "alerts"),
        virtual_host=environment.get("RABBITMQ_VHOST", "/"),
    )


def load_config(environment: Mapping[str, str] = os.environ) -> Config:
    """Validate the environment and build the Config; raises ConfigError on any problem."""
    message_broker = environment.get("MESSAGE_BROKER", "").lower()
    if message_broker not in SUPPORTED_BROKERS:
        raise ConfigError(
            f"MESSAGE_BROKER must be one of {SUPPORTED_BROKERS}, got '{message_broker}'"
        )
    return Config(
        message_broker=message_broker,
        pushover_clients=load_pushover_clients(environment),
        rabbitmq=(
            load_rabbitmq_settings(environment)
            if message_broker == "rabbitmq"
            else None
        ),
        kafka=load_kafka_settings(environment) if message_broker == "kafka" else None,
    )
