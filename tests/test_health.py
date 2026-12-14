import src.health as health


def test_readyz_follows_connection_state() -> None:
    """/readyz is 200 only while the consumer reports a broker connection."""
    client = health.app.test_client()
    health.consumer_state.connected = False
    assert client.get("/readyz").status_code == 503
    health.consumer_state.connected = True
    assert client.get("/readyz").status_code == 200


def test_healthz_fails_only_when_loop_is_stale() -> None:
    """/healthz survives broker outages but reports a loop that stopped reporting in."""
    client = health.app.test_client()
    health.consumer_state.connected = False
    health.consumer_state.mark_alive()
    assert client.get("/healthz").status_code == 200
    health.consumer_state.last_alive_at -= health.LOOP_STALE_AFTER_SECONDS + 1
    assert client.get("/healthz").status_code == 503
    health.consumer_state.mark_alive()
