import pytest

import app as flask_app
import website_booking

ORIGIN = "https://taplink.cc"


def test_slots_route_returns_result_for_taplink(monkeypatch):
    expected = {"slots": [{"time": "10:00", "label": "Алла"}]}

    monkeypatch.setattr(
        flask_app,
        "get_available_slots",
        lambda **kwargs: expected,
    )

    client = flask_app.app.test_client()
    response = client.post(
        "/api/booking/slots",
        headers={"Origin": ORIGIN},
        json={"service_code": "slots_21047026", "target_date": "2026-12-10"},
    )

    assert response.status_code == 200
    assert response.get_json() == expected
    assert response.headers["Access-Control-Allow-Origin"] == ORIGIN


def test_public_catalog_hides_shared_consultation():
    client = flask_app.app.test_client()
    response = client.get("/api/public/catalog")

    assert response.status_code == 200

    urls = []

    def walk(node):
        if isinstance(node, dict):
            if isinstance(node.get("url"), str):
                urls.append(node["url"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(response.get_json()["directions"])

    assert urls
    assert not any("23031703" in url for url in urls)


def test_slots_route_rejects_other_origin(monkeypatch):
    def should_not_run(**kwargs):
        raise AssertionError("Функция получения слотов не должна вызываться")

    monkeypatch.setattr(flask_app, "get_available_slots", should_not_run)

    client = flask_app.app.test_client()
    response = client.post(
        "/api/booking/slots",
        headers={"Origin": "https://example.com"},
        json={"service_code": "slots_21047026", "target_date": "2026-12-10"},
    )

    assert response.status_code == 403
    assert "Access-Control-Allow-Origin" not in response.headers


def test_slots_route_handles_preflight():
    client = flask_app.app.test_client()
    response = client.options(
        "/api/booking/slots",
        headers={
            "Origin": ORIGIN,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "Content-Type",
        },
    )

    assert response.status_code == 204
    assert response.headers["Access-Control-Allow-Origin"] == ORIGIN
    assert response.headers["Access-Control-Allow-Methods"] == "POST, OPTIONS"
    assert response.headers["Access-Control-Allow-Headers"] == "Content-Type"


def test_slots_route_rejects_unknown_fields():
    client = flask_app.app.test_client()
    response = client.post(
        "/api/booking/slots",
        headers={"Origin": ORIGIN},
        json={
            "service_code": "slots_21047026",
            "target_date": "2026-12-10",
            "master_id": "123",
        },
    )

    assert response.status_code == 400


def test_submit_route_returns_confirmed_result(monkeypatch):
    expected = {
        "ok": True,
        "status": "confirmed",
        "message": "Запись создана!",
    }

    monkeypatch.setattr(
        flask_app,
        "submit_website_booking",
        lambda **kwargs: expected,
    )

    client = flask_app.app.test_client()
    response = client.post(
        "/api/booking/submit",
        headers={"Origin": ORIGIN},
        json={
            "slot_token": "signed-token",
            "attempt_id": "12345678-1234-1234-1234-123456789012",
            "client_name": "Анна",
            "client_phone": "+79991234567",
            "consent": True,
        },
    )

    assert response.status_code == 200
    assert response.get_json() == expected
    assert response.headers["Access-Control-Allow-Origin"] == ORIGIN


def test_submit_route_returns_202_for_uncertain_result(monkeypatch):
    expected = {
        "ok": False,
        "status": "uncertain",
        "message": "Заявка передана на проверку администратору.",
    }

    monkeypatch.setattr(
        flask_app,
        "submit_website_booking",
        lambda **kwargs: expected,
    )

    client = flask_app.app.test_client()
    response = client.post(
        "/api/booking/submit",
        headers={"Origin": ORIGIN},
        json={
            "slot_token": "signed-token",
            "attempt_id": "12345678-1234-1234-1234-123456789012",
            "client_name": "Анна",
            "client_phone": "+79991234567",
            "consent": True,
        },
    )

    assert response.status_code == 202
    assert response.get_json()["status"] == "uncertain"


def test_submit_route_rejects_unknown_fields():
    client = flask_app.app.test_client()
    response = client.post(
        "/api/booking/submit",
        headers={"Origin": ORIGIN},
        json={
            "slot_token": "signed-token",
            "attempt_id": "12345678-1234-1234-1234-123456789012",
            "client_name": "Анна",
            "client_phone": "+79991234567",
            "consent": True,
            "master_id": "123",
        },
    )

    assert response.status_code == 400


def test_submit_route_converts_booking_error_to_http_status(monkeypatch):
    def raise_conflict(**kwargs):
        raise flask_app.WebsiteBookingError("Время заняли", 409)

    monkeypatch.setattr(
        flask_app,
        "submit_website_booking",
        raise_conflict,
    )

    client = flask_app.app.test_client()
    response = client.post(
        "/api/booking/submit",
        headers={"Origin": ORIGIN},
        json={
            "slot_token": "signed-token",
            "attempt_id": "12345678-1234-1234-1234-123456789012",
            "client_name": "Анна",
            "client_phone": "+79991234567",
            "consent": True,
        },
    )

    assert response.status_code == 409
    assert response.get_json()["error"] == "Время заняли"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("+7 (999) 123-45-67", "+79991234567"),
        ("8 999 123 45 67", "+79991234567"),
        ("9991234567", "+79991234567"),
    ],
)
def test_website_phone_normalization(value, expected):
    assert website_booking._normalize_russian_phone(value) == expected


@pytest.mark.parametrize("value", ["12345", "+1 202 555 0100", "999123456789"])
def test_website_rejects_non_russian_or_invalid_phone(value):
    with pytest.raises(website_booking.WebsiteBookingError):
        website_booking._normalize_russian_phone(value)
