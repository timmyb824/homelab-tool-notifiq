import threading
import time
from typing import Literal

from flask import Flask, Response, jsonify
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

# /healthz fails when the consume loop has not reported in for this long (hung loop).
# Retry waits also report in, so a long Pushover outage does not look like a hang.
LOOP_STALE_AFTER_SECONDS = 300

app = Flask(__name__)


class ConsumerState:
    """What the backends report so the probes can describe the consumer itself."""

    def __init__(self) -> None:
        """Start disconnected; the stale-loop clock starts now so startup gets a grace period."""
        self.connected = False
        self.last_alive_at = time.monotonic()

    def mark_alive(self) -> None:
        """Record that the consume loop (or a retry wait) is still running."""
        self.last_alive_at = time.monotonic()

    def is_loop_alive(self) -> bool:
        """True if the loop reported in within LOOP_STALE_AFTER_SECONDS."""
        return time.monotonic() - self.last_alive_at < LOOP_STALE_AFTER_SECONDS


consumer_state = ConsumerState()


@app.route("/metrics")
def metrics() -> Response:
    """Prometheus metrics endpoint."""
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)


@app.route("/healthz")
def healthz() -> tuple[Response, Literal[200, 503]]:
    """Liveness: 200 while the consume loop is making progress; 503 means restart me."""
    if consumer_state.is_loop_alive():
        return jsonify(status="ok"), 200
    return jsonify(status="stuck", reason="consume loop has not reported in"), 503


@app.route("/readyz")
def readyz() -> tuple[Response, Literal[200, 503]]:
    """Readiness: 200 only while the consumer is connected to its message broker."""
    if consumer_state.connected:
        return jsonify(status="ready"), 200
    return jsonify(status="not ready", reason="not connected to message broker"), 503


def start_health_server(port: int = 8080) -> threading.Thread:
    """Run the probe/metrics server on a daemon thread and return the thread."""
    thread = threading.Thread(
        target=app.run, kwargs={"host": "0.0.0.0", "port": port}, daemon=True
    )
    thread.start()
    return thread
