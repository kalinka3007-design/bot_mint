"""Разбор адреса клиента для ограничения частоты запросов."""

import app as flask_app


def _ip(headers: dict[str, str], remote: str | None = None) -> str:
    environ = {}
    if remote is not None:
        environ["REMOTE_ADDR"] = remote

    with flask_app.app.test_request_context(headers=headers, environ_base=environ):
        return flask_app._client_ip()


def test_last_forwarded_address_wins():
    """Первый адрес в цепочке присылает клиент, последний дописывает прокси."""
    assert _ip({"X-Forwarded-For": "10.0.0.1, 203.0.113.7"}) == "203.0.113.7"


def test_whitespace_in_forwarded_header_is_ignored():
    assert _ip({"X-Forwarded-For": " 10.0.0.1 ,  203.0.113.7 , "}) == "203.0.113.7"


def test_without_header_uses_remote_address():
    assert _ip({}, remote="198.51.100.4") == "198.51.100.4"


def test_without_any_address_is_unknown():
    assert _ip({}) == "unknown"


def test_spoofed_first_address_does_not_reset_rate_limit(monkeypatch):
    """Подстановка разных первых адресов не должна давать новые лимиты."""
    monkeypatch.setitem(flask_app.RATE_LIMITS, "slots", (1, 300))
    flask_app._RATE_LIMIT_HITS.clear()

    client = flask_app.app.test_client()
    base = {"Origin": "https://taplink.cc"}

    first = client.post(
        "/api/booking/slots",
        json={},
        headers={**base, "X-Forwarded-For": "1.1.1.1, 203.0.113.7"},
    )
    second = client.post(
        "/api/booking/slots",
        json={},
        headers={**base, "X-Forwarded-For": "2.2.2.2, 203.0.113.7"},
    )

    assert first.status_code == 400
    assert second.status_code == 429

    flask_app._RATE_LIMIT_HITS.clear()
