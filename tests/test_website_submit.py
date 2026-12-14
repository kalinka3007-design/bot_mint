"""Оформление записи с сайта: проверки полей и исходы бронирования."""

import time
from datetime import date, timedelta
from types import SimpleNamespace

import pytest

import booking_service
import website_booking
from website_booking import (
    TOKEN_LIFETIME_SECONDS,
    WebsiteBookingError,
    _catalog_services,
    _sign_payload,
    submit_website_booking,
)

SECRET = "test-secret-0123456789abcdef0123456789"
ATTEMPT_ID = "8f14e45f-ceea-467f-a1b7-4a1f4e3d2c1b"


@pytest.fixture(autouse=True)
def _booking_secret(monkeypatch):
    monkeypatch.setenv("BOOKING_TOKEN_SECRET", SECRET)


def _token():
    now = int(time.time())
    service_code = next(code for code in _catalog_services() if code.startswith("slots_"))
    return _sign_payload(
        {
            "service_code": service_code,
            "bookings": [
                {
                    "master_id": "1",
                    "master_name": "Мастер",
                    "service_ids": [service_code.removeprefix("slots_")],
                    "service_name": "Услуга",
                    "date": (date.today() + timedelta(days=1)).isoformat(),
                    "time": "10:00",
                    "duration_minutes": 60,
                }
            ],
            "iat": now,
            "exp": now + TOKEN_LIFETIME_SECONDS,
        }
    )


def _submit(**overrides):
    params = {
        "slot_token": _token(),
        "attempt_id": ATTEMPT_ID,
        "client_name": "Анна",
        "client_phone": "+7 999 123-45-67",
        "consent": True,
    }
    params.update(overrides)
    return submit_website_booking(**params)


@pytest.fixture
def slot_free(monkeypatch):
    monkeypatch.setattr(website_booking, "_recheck_bookings", lambda bookings: True)


@pytest.fixture
def operation(monkeypatch):
    """Подменяет общий сервис бронирования и запоминает вызов."""
    calls = {}

    def fake_execute(**kwargs):
        calls.update(kwargs)
        return calls["result"]

    monkeypatch.setattr(booking_service, "execute_booking", fake_execute)
    monkeypatch.setattr(website_booking, "_notify_website_booking_admin", lambda **kwargs: None)
    return calls


def _result(**overrides):
    base = {
        "registered": True,
        "final_status": "confirmed",
        "journal_saved": True,
        "total": 1,
        "success_count": 1,
        "conflict": False,
        "duplicate": False,
        "registration_error": False,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_requires_consent(slot_free):
    with pytest.raises(WebsiteBookingError, match="согласие"):
        _submit(consent=False)


def test_rejects_short_name(slot_free):
    with pytest.raises(WebsiteBookingError, match="имя"):
        _submit(client_name="А")


def test_rejects_digits_in_name(slot_free):
    with pytest.raises(WebsiteBookingError, match="имя"):
        _submit(client_name="Анна123")


def test_rejects_foreign_phone(slot_free):
    with pytest.raises(WebsiteBookingError):
        _submit(client_phone="12345")


def test_rejects_broken_attempt_id(slot_free):
    with pytest.raises(WebsiteBookingError, match="заявки"):
        _submit(attempt_id="not-a-uuid")


def test_rejects_unavailable_slot(slot_free, monkeypatch):
    monkeypatch.setattr(website_booking, "_recheck_bookings", lambda bookings: False)

    with pytest.raises(WebsiteBookingError, match="недоступно"):
        _submit()


def test_confirmed_booking_returns_success(slot_free, operation):
    operation["result"] = _result()

    result = _submit()

    assert result["status"] == "confirmed"
    assert operation["source"] == "website"
    assert operation["client_phone"] == "+79991234567"
    assert operation["attempt_id"] == ATTEMPT_ID


def test_conflict_is_reported_as_409(slot_free, operation):
    operation["result"] = _result(conflict=True, registered=False)

    with pytest.raises(WebsiteBookingError) as exc_info:
        _submit()

    assert exc_info.value.status_code == 409


def test_duplicate_is_reported_as_409(slot_free, operation):
    operation["result"] = _result(duplicate=True, registered=False)

    with pytest.raises(WebsiteBookingError) as exc_info:
        _submit()

    assert exc_info.value.status_code == 409


def test_registration_error_is_reported_as_503(slot_free, operation):
    operation["result"] = _result(registration_error=True, registered=False)

    with pytest.raises(WebsiteBookingError) as exc_info:
        _submit()

    assert exc_info.value.status_code == 503


def test_unconfirmed_booking_is_uncertain(slot_free, operation):
    operation["result"] = _result(final_status="uncertain")

    result = _submit()

    assert result["status"] == "uncertain"
    assert result["ok"] is False


def test_unregistered_booking_falls_through_to_error(slot_free, operation):
    operation["result"] = _result(registered=False)

    with pytest.raises(WebsiteBookingError) as exc_info:
        _submit()

    assert exc_info.value.status_code == 503
