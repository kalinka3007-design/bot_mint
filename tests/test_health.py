import app as flask_app
import db


def test_health_does_not_touch_database(monkeypatch):
    def fail():
        raise AssertionError("Liveness не должен ходить в базу")

    monkeypatch.setattr(db, "ping", fail)

    client = flask_app.app.test_client()
    response = client.get("/health")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_database_health_without_database(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)

    client = flask_app.app.test_client()
    response = client.get("/health/db")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok", "database": "not_configured"}


def test_database_health_reports_failure(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/mintglow")

    def fail():
        raise RuntimeError("database is down")

    monkeypatch.setattr(db, "ping", fail)

    client = flask_app.app.test_client()
    response = client.get("/health/db")

    assert response.status_code == 503
    assert response.get_json()["database"] == "error"
