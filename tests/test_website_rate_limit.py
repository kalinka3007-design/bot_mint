import pytest

import app as flask_app

ORIGIN = "https://taplink.cc"


@pytest.fixture(autouse=True)
def _clear_rate_limit_hits():
    flask_app._RATE_LIMIT_HITS.clear()
    yield
    flask_app._RATE_LIMIT_HITS.clear()


def test_origin_from_environment(monkeypatch):
    monkeypatch.setenv(
        "WEBSITE_BOOKING_ORIGIN",
        "https://studio.example, https://taplink.cc",
    )

    client = flask_app.app.test_client()
    response = client.post(
        "/api/booking/slots",
        json={},
        headers={"Origin": "https://studio.example"},
    )

    assert response.status_code == 400


def test_unknown_origin_is_rejected(monkeypatch):
    monkeypatch.delenv("WEBSITE_BOOKING_ORIGIN", raising=False)

    client = flask_app.app.test_client()
    response = client.post(
        "/api/booking/slots",
        json={},
        headers={"Origin": "https://evil.example"},
    )

    assert response.status_code == 403


def test_slots_rate_limit_returns_429(monkeypatch):
    monkeypatch.setitem(flask_app.RATE_LIMITS, "slots", (1, 300))

    client = flask_app.app.test_client()
    headers = {"Origin": ORIGIN}

    first = client.post("/api/booking/slots", json={}, headers=headers)
    second = client.post("/api/booking/slots", json={}, headers=headers)

    assert first.status_code == 400
    assert second.status_code == 429


def test_submit_rate_limit_returns_429(monkeypatch):
    monkeypatch.setitem(flask_app.RATE_LIMITS, "submit", (1, 300))

    client = flask_app.app.test_client()
    headers = {"Origin": ORIGIN}

    first = client.post("/api/booking/submit", json={}, headers=headers)
    second = client.post("/api/booking/submit", json={}, headers=headers)

    assert first.status_code == 400
    assert second.status_code == 429


def test_stats_rate_limit_returns_429(monkeypatch):
    monkeypatch.setitem(flask_app.RATE_LIMITS, "stats", (1, 300))
    monkeypatch.setattr(
        flask_app.website_stats,
        "record_event",
        lambda *args, **kwargs: None,
    )

    client = flask_app.app.test_client()
    payload = {"event_type": "page_view", "session_id": "session-1"}

    first = client.post("/api/public/stats", json=payload)
    second = client.post("/api/public/stats", json=payload)

    assert first.status_code == 200
    assert second.status_code == 429


def test_submit_limit_is_five_per_five_minutes():
    """Те самые 5 отправок за 5 минут с одного IP: шестая — 429."""
    assert flask_app.RATE_LIMITS["submit"] == (5, 300)

    client = flask_app.app.test_client()
    headers = {"Origin": ORIGIN}

    statuses = [
        client.post("/api/booking/submit", json={}, headers=headers).status_code for _ in range(5)
    ]
    sixth = client.post("/api/booking/submit", json={}, headers=headers)

    # Первые пять проходят лимит и падают на валидации полей, шестая режется.
    assert statuses == [400] * 5
    assert sixth.status_code == 429


def test_submit_limit_counts_each_ip_separately(monkeypatch):
    monkeypatch.setitem(flask_app.RATE_LIMITS, "submit", (1, 300))

    client = flask_app.app.test_client()
    first_ip = {"Origin": ORIGIN, "X-Forwarded-For": "203.0.113.7"}
    other_ip = {"Origin": ORIGIN, "X-Forwarded-For": "198.51.100.9"}

    assert client.post("/api/booking/submit", json={}, headers=first_ip).status_code == 400
    assert client.post("/api/booking/submit", json={}, headers=first_ip).status_code == 429
    # Сосед за другим адресом не должен страдать от чужого лимита.
    assert client.post("/api/booking/submit", json={}, headers=other_ip).status_code == 400


def test_submit_limit_frees_up_after_window(monkeypatch):
    monkeypatch.setitem(flask_app.RATE_LIMITS, "submit", (1, 300))
    clock = {"now": 1000.0}
    monkeypatch.setattr(flask_app.time, "monotonic", lambda: clock["now"])

    client = flask_app.app.test_client()
    headers = {"Origin": ORIGIN}

    assert client.post("/api/booking/submit", json={}, headers=headers).status_code == 400
    assert client.post("/api/booking/submit", json={}, headers=headers).status_code == 429

    clock["now"] += 301

    assert client.post("/api/booking/submit", json={}, headers=headers).status_code == 400
