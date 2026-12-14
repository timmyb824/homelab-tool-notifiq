# notifiq

Consumes alert messages from Kafka (or RabbitMQ) and delivers them to [Pushover](https://pushover.net), with structured JSON logging, Prometheus metrics and Kubernetes health endpoints.

One process uses one broker, chosen with `MESSAGE_BROKER`. To migrate, run a second instance on the other broker and move publishers over one at a time.

## Delivery guarantees

- **At-least-once.** A message is acknowledged (RabbitMQ) or its offset committed (Kafka) only after Pushover accepted it. A crash or redeploy can cause a duplicate push, never a lost one.
- **Transient failures** (network error, timeout, HTTP 5xx or 429 from Pushover) are retried forever with exponential backoff (1s doubling to 60s). While retrying, the consumer stops reading further messages, so alerts queue up in the broker and arrive after Pushover recovers.
- **Permanent failures** (invalid JSON, unknown `pushover_app`, other Pushover 4xx such as a bad token) are never retried.
  - Kafka: the original message is copied to the dead-letter topic with `dead-letter-reason`, `dead-letter-detail`, `source-topic`, `source-partition` and `source-offset` headers.
  - RabbitMQ: logged and dropped (no dead-letter queue).
- **Broker outages** do not stop the process. Kafka reconnects inside librdkafka; the RabbitMQ backend reconnects with backoff.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `MESSAGE_BROKER` | required | `kafka` or `rabbitmq` |
| `PUSHOVER_<APP>_TOKEN`, `PUSHOVER_<APP>_USER_KEY` | at least one pair | One Pushover application per pair. `<APP>` is lowercased to get the `pushover_app` name. `PUSHOVER_DEFAULT_*` is used when a message names no app. |
| `VERBOSE` | `0` | `1` for debug logging |

**Kafka** (`MESSAGE_BROKER=kafka`). Create both topics yourself; notifiq exits with an error if they are missing.

| Variable | Default |
|---|---|
| `KAFKA_BOOTSTRAP_SERVERS` | required |
| `KAFKA_TOPIC` | `alerts` |
| `KAFKA_DEAD_LETTER_TOPIC` | `alerts-dead-letter` |
| `KAFKA_CONSUMER_GROUP_ID` | `notifiq` |
| `KAFKA_CONF_<NAME>` | any [librdkafka setting](https://github.com/confluentinc/librdkafka/blob/master/CONFIGURATION.md): `_` becomes `.`, so `KAFKA_CONF_SECURITY_PROTOCOL=SASL_PLAINTEXT` sets `security.protocol` |

Suggested topic settings for a single broker: 1 partition each, `retention.ms` 7 days for `alerts` and 30 days for the dead-letter topic. Set the broker's `offsets.retention.minutes` above your topic retention so a long outage cannot expire the consumer group's position (notifiq starts from `earliest` when it has none).

**RabbitMQ** (`MESSAGE_BROKER=rabbitmq`): `RABBITMQ_HOST` (`rabbitmq`), `RABBITMQ_PORT` (`5672`), `RABBITMQ_USER`/`RABBITMQ_PASS` (`guest`), `RABBITMQ_QUEUE` (`alerts`), `RABBITMQ_VHOST` (`/`).

See `.env.example`; `docker compose up` needs it copied to `.env` first (`cp .env.example .env`).

## Message format

```json
{
  "title": "Server Down",
  "message": "prod-web-01 is unreachable",
  "pushover_app": "infra",
  "priority": "high",
  "pushover_device": ["iphone", "ipad"]
}
```

- `title` (default `Notification`) and `message` (default: the whole payload) are the notification text. HTML is enabled unless you send `"html": 0`.
- `pushover_app` selects the Pushover application; omit it to use `default`. An unknown app is dead-lettered.
- `priority` is a number or a name (`low`, `normal`, `high`, `critical`, `emergency`, ...).
- `pushover_device` is a name or a list of names. `device`, `sound`, `timestamp`, `url`, `url_title`, `ttl`, `attachment` and `attachment_base64` are passed straight to Pushover.
- `channels` and any other field are ignored.

## Run

```sh
uv sync
MESSAGE_BROKER=kafka KAFKA_BOOTSTRAP_SERVERS=localhost:9092 \
PUSHOVER_DEFAULT_TOKEN=... PUSHOVER_DEFAULT_USER_KEY=... \
uv run python -m src.main
```

Send a test message with the same broker variables set:

```sh
uv run python scripts/send_test_notification.py --message "hello" --pushover_app infra
```

## Health and metrics (port 8080)

- `GET /healthz`: 200 while the consume loop is making progress (including while retrying); 503 if it has not reported in for 5 minutes. Broker outages do not fail it.
- `GET /readyz`: 200 only while connected to the message broker.
- `GET /metrics`: Prometheus. Every metric has a `backend` label (`kafka` or `rabbitmq`): `notifiq_messages_picked_total`, `notifiq_messages_delivered_total`, `notifiq_message_errors_total` (failed attempts, including retried ones), `notifiq_dead_lettered_total` (also labelled `reason`) and `notifiq_message_processing_seconds`. Alert on `increase(notifiq_dead_lettered_total[15m]) > 0`.

## Tests

```sh
uv run --extra dev pytest
```

## License

MIT License. See [LICENSE](LICENSE).
