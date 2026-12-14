import time
from datetime import date, timedelta

import pytest

from website_booking import (
    TOKEN_LIFETIME_SECONDS,
    WebsiteBookingError,
    _catalog_services,
    _read_token,
    _sign_payload,
)

SECRET = "test-secret-0123456789abcdef0123456789"


@pytest.fixture(autouse=True)
def _booking_secret(monkeypatch):
    monkeypatch.setenv("BOOKING_TOKEN_SECRET", SECRET)


def _service_code() -> str:
    catalog = _catalog_services()
    return next(code for code in catalog if code.startswith("slots_"))


def _payload(**overrides):
    now = int(time.time())
    service_code = _service_code()
    service_id = service_code.removeprefix("slots_")
    payload = {
        "service_code": service_code,
        "bookings": [
            {
                "master_id": "1",
                "master_name": "Мастер",
                "service_ids": [service_id],
                "service_name": "Услуга",
                "date": (date.today() + timedelta(days=1)).isoformat(),
                "time": "10:00",
                "duration_minutes": 60,
            }
        ],
        "iat": now,
        "exp": now + TOKEN_LIFETIME_SECONDS,
    }
    payload.update(overrides)
    return payload


def test_valid_token_roundtrip():
    payload = _payload()

    decoded = _read_token(_sign_payload(payload))

    assert decoded["service_code"] == payload["service_code"]
    assert decoded["bookings"] == payload["bookings"]


def test_expired_token_is_rejected():
    now = int(time.time())
    token = _sign_payload(_payload(iat=now - 600, exp=now - 300))

    with pytest.raises(WebsiteBookingError):
        _read_token(token)


def test_token_with_too_long_lifetime_is_rejected():
    now = int(time.time())
    token = _sign_payload(_payload(iat=now, exp=now + TOKEN_LIFETIME_SECONDS + 60))

    with pytest.raises(WebsiteBookingError):
        _read_token(token)


def test_tampered_signature_is_rejected():
    token = _sign_payload(_payload())
    encoded, signature = token.split(".", 1)
    replacement = "A" if signature[-1] != "A" else "B"
    tampered = f"{encoded}.{signature[:-1]}{replacement}"

    with pytest.raises(WebsiteBookingError):
        _read_token(tampered)


def test_tampered_payload_is_rejected():
    token = _sign_payload(_payload())
    encoded, signature = token.split(".", 1)
    index = len(encoded) // 2
    replacement = "A" if encoded[index] != "A" else "B"
    tampered = f"{encoded[:index]}{replacement}{encoded[index + 1:]}.{signature}"

    with pytest.raises(WebsiteBookingError):
        _read_token(tampered)


def test_unknown_service_is_rejected():
    payload = _payload(service_code="slots_999999999")

    with pytest.raises(WebsiteBookingError):
        _read_token(_sign_payload(payload))


def test_wrong_booking_count_is_rejected():
    payload = _payload()
    payload["bookings"] = payload["bookings"] * 2

    with pytest.raises(WebsiteBookingError):
        _read_token(_sign_payload(payload))


def test_booking_date_outside_window_is_rejected():
    payload = _payload()
    payload["bookings"][0]["date"] = (date.today() + timedelta(days=100)).isoformat()

    with pytest.raises(WebsiteBookingError):
        _read_token(_sign_payload(payload))


def test_malformed_token_is_rejected():
    with pytest.raises(WebsiteBookingError):
        _read_token("not-a-token")


def test_oversized_token_is_rejected():
    with pytest.raises(WebsiteBookingError):
        _read_token("a" * 12001)


def test_short_secret_blocks_signing(monkeypatch):
    monkeypatch.setenv("BOOKING_TOKEN_SECRET", "short")

    with pytest.raises(WebsiteBookingError) as excinfo:
        _sign_payload(_payload())

    assert excinfo.value.status_code == 503
