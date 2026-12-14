import pytest

from src.config import ConfigError, load_config

BASE_ENVIRONMENT = {
    "PUSHOVER_DEFAULT_TOKEN": "t",
    "PUSHOVER_DEFAULT_USER_KEY": "u",
}


def test_kafka_config_with_passthrough_overrides() -> None:
    """KAFKA_CONF_* becomes a dotted librdkafka setting; topic names have defaults."""
    config = load_config(
        {
            **BASE_ENVIRONMENT,
            "MESSAGE_BROKER": "kafka",
            "KAFKA_BOOTSTRAP_SERVERS": "kafka:9092",
            "KAFKA_CONF_SECURITY_PROTOCOL": "SASL_PLAINTEXT",
        }
    )
    assert config.kafka is not None and config.rabbitmq is None
    assert config.kafka.topic == "alerts"
    assert config.kafka.dead_letter_topic == "alerts-dead-letter"
    assert config.kafka.librdkafka_overrides == {"security.protocol": "SASL_PLAINTEXT"}


def test_rabbitmq_config_and_multiple_pushover_apps() -> None:
    """Each PUSHOVER_<APP>_TOKEN/USER_KEY pair becomes a lowercase-named client."""
    config = load_config(
        {
            **BASE_ENVIRONMENT,
            "PUSHOVER_INFRA_TOKEN": "t2",
            "PUSHOVER_INFRA_USER_KEY": "u2",
            "MESSAGE_BROKER": "rabbitmq",
        }
    )
    assert config.rabbitmq is not None and config.kafka is None
    assert sorted(config.pushover_clients) == ["default", "infra"]


@pytest.mark.parametrize(
    "environment",
    [
        {**BASE_ENVIRONMENT},  # MESSAGE_BROKER missing
        {**BASE_ENVIRONMENT, "MESSAGE_BROKER": "sqs"},
        {**BASE_ENVIRONMENT, "MESSAGE_BROKER": "kafka"},  # no bootstrap servers
        {"MESSAGE_BROKER": "rabbitmq"},  # no Pushover apps
        {
            "MESSAGE_BROKER": "rabbitmq",
            "PUSHOVER_INFRA_TOKEN": "t",
        },  # token without user key
    ],
)
def test_invalid_environment_fails_fast(environment: dict[str, str]) -> None:
    """Every misconfiguration raises ConfigError at startup."""
    with pytest.raises(ConfigError):
        load_config(environment)


def test_same_input_and_dead_letter_topic_is_rejected() -> None:
    """Dead letters written to the input topic would be consumed again forever."""
    with pytest.raises(ConfigError, match="must differ"):
        load_config(
            {
                **BASE_ENVIRONMENT,
                "MESSAGE_BROKER": "kafka",
                "KAFKA_BOOTSTRAP_SERVERS": "kafka:9092",
                "KAFKA_TOPIC": "alerts",
                "KAFKA_DEAD_LETTER_TOPIC": "alerts",
            }
        )


def test_pushover_app_names_differing_only_by_case_are_rejected() -> None:
    """Two apps that lowercase to the same name must not silently overwrite each other."""
    with pytest.raises(ConfigError, match="more than once"):
        load_config(
            {
                **BASE_ENVIRONMENT,
                "MESSAGE_BROKER": "rabbitmq",
                "PUSHOVER_Infra_TOKEN": "t",
                "PUSHOVER_Infra_USER_KEY": "u",
                "PUSHOVER_INFRA_TOKEN": "t",
                "PUSHOVER_INFRA_USER_KEY": "u",
            }
        )


def test_kafka_overrides_cannot_disable_delivery_safety_settings() -> None:
    """KAFKA_CONF_ENABLE_AUTO_COMMIT must lose to the enforced settings."""
    from src.backends.kafka import build_client_config

    settings = load_config(
        {
            **BASE_ENVIRONMENT,
            "MESSAGE_BROKER": "kafka",
            "KAFKA_BOOTSTRAP_SERVERS": "kafka:9092",
            "KAFKA_CONF_ENABLE_AUTO_COMMIT": "true",
        }
    ).kafka
    assert settings is not None
    built = build_client_config(settings, enforced={"enable.auto.commit": False})
    assert built["enable.auto.commit"] is False
