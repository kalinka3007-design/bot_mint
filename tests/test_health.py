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


def test_database_health_reports_sqlite(monkeypatch, tmp_path):
    """Без DATABASE_URL база — SQLite, и она тоже должна отвечать."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "health.db"))
    monkeypatch.setattr(db, "_SQLITE_CONN", None)
    monkeypatch.setattr(db, "_SQLITE_PATH", None)

    client = flask_app.app.test_client()
    response = client.get("/health/db")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok", "database": "sqlite"}

    db.close()


def test_database_health_reports_failure(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://example.invalid/studio")

    def fail():
        raise RuntimeError("database is down")

    monkeypatch.setattr(db, "ping", fail)

    client = flask_app.app.test_client()
    response = client.get("/health/db")

    assert response.status_code == 503
    assert response.get_json()["database"] == "error"
