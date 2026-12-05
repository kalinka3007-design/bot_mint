from types import SimpleNamespace

import booking_service
import website_booking


def run_submission(monkeypatch, operation):
    notifications = []

    monkeypatch.setattr(
        website_booking,
        "_read_token",
        lambda token: {
            "bookings": [
                {
                    "date": "2026-12-10",
                    "service_name": "Тестовая услуга",
                    "master_name": "Алла",
                    "time": "10:00",
                }
            ],
            "service_code": "test_service",
        },
    )
    monkeypatch.setattr(
        website_booking,
        "_catalog_services",
        lambda: {"test_service"},
    )
    monkeypatch.setattr(
        website_booking,
        "_recheck_bookings",
        lambda bookings: True,
    )
    monkeypatch.setattr(
        booking_service,
        "execute_booking",
        lambda **kwargs: operation,
    )
    monkeypatch.setattr(
        website_booking,
        "_notify_website_booking_admin",
        lambda **kwargs: notifications.append(kwargs),
    )

    result = website_booking.submit_website_booking(
        slot_token="test-token",
        attempt_id="12345678-1234-1234-1234-123456789012",
        client_name="Анна",
        client_phone="+79991234567",
        consent=True,
    )

    return result, notifications


def test_uncertain_booking_sends_admin_warning(monkeypatch):
    operation = SimpleNamespace(
        registered=True,
        final_status="uncertain",
        journal_saved=False,
        total=1,
        success_count=0,
        conflict=False,
        duplicate=False,
        registration_error=False,
    )

    result, notifications = run_submission(monkeypatch, operation)

    assert result["status"] == "uncertain"
    assert len(notifications) == 1
    assert notifications[0]["requires_review"] is True
    assert notifications[0]["client_name"] == "Анна"


def test_confirmed_booking_sends_normal_admin_notification(monkeypatch):
    operation = SimpleNamespace(
        registered=True,
        final_status="confirmed",
        journal_saved=True,
        total=1,
        success_count=1,
        conflict=False,
        duplicate=False,
        registration_error=False,
    )

    result, notifications = run_submission(monkeypatch, operation)

    assert result["status"] == "confirmed"
    assert len(notifications) == 1
    assert notifications[0]["requires_review"] is False
