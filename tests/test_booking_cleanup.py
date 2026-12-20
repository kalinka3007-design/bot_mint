from contextlib import nullcontext
from datetime import UTC, datetime
from threading import RLock
from types import SimpleNamespace

import pytest

import booking_guard as guard
import direct_booking as booking


class FakeCursor:
    def __init__(self, rows=None):
        self._rows = rows or []

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else ("ok",)


class FakeConnection:
    def __init__(self, delete_rows=None):
        self.delete_rows = delete_rows or []
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, query, params=None):
        self.queries.append((query, params))

        if "DELETE FROM booking_slot_locks" in query:
            return FakeCursor(self.delete_rows)

        return FakeCursor([])


def _minutes_ago(moment: datetime) -> float:
    return (datetime.now(UTC) - moment).total_seconds() / 60


def _patch_db(monkeypatch, conn):
    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: conn)


def test_release_stale_locks_uses_default_ttl(monkeypatch):
    conn = FakeConnection(delete_rows=[("attempt-1",)])
    _patch_db(monkeypatch, conn)
    monkeypatch.delenv("BOOKING_LOCK_TTL_MINUTES", raising=False)
    monkeypatch.delenv("BOOKING_PROCESSING_TTL_MINUTES", raising=False)

    result = guard.release_stale_locks()

    assert result == {"released": 1, "attempts": 1}

    delete_query, delete_params = conn.queries[0]
    assert "created_at < %s" in delete_query
    assert _minutes_ago(delete_params[0]) == pytest.approx(15, abs=1)
    assert _minutes_ago(delete_params[1]) == pytest.approx(20, abs=1)


def test_release_stale_locks_reads_ttl_from_env(monkeypatch):
    conn = FakeConnection(delete_rows=[])
    _patch_db(monkeypatch, conn)
    monkeypatch.setenv("BOOKING_LOCK_TTL_MINUTES", "15")
    monkeypatch.setenv("BOOKING_PROCESSING_TTL_MINUTES", "5")

    guard.release_stale_locks()

    processing_cutoff, uncertain_cutoff = conn.queries[0][1]
    assert _minutes_ago(processing_cutoff) == pytest.approx(5, abs=1)
    assert _minutes_ago(uncertain_cutoff) == pytest.approx(15, abs=1)


def test_release_stale_locks_ignores_broken_ttl(monkeypatch):
    conn = FakeConnection(delete_rows=[])
    _patch_db(monkeypatch, conn)
    monkeypatch.setenv("BOOKING_LOCK_TTL_MINUTES", "позже")
    monkeypatch.setenv("BOOKING_PROCESSING_TTL_MINUTES", "-3")

    guard.release_stale_locks()

    processing_cutoff, uncertain_cutoff = conn.queries[0][1]
    assert _minutes_ago(processing_cutoff) == pytest.approx(15, abs=1)
    assert _minutes_ago(uncertain_cutoff) == pytest.approx(20, abs=1)


def test_release_stale_locks_marks_hung_attempts(monkeypatch):
    conn = FakeConnection(delete_rows=[("attempt-1",), ("attempt-1",)])
    _patch_db(monkeypatch, conn)

    result = guard.release_stale_locks()

    assert result == {"released": 2, "attempts": 1}
    update_query, update_params = conn.queries[1]
    assert "UPDATE booking_attempts" in update_query
    assert "WHERE attempt_id = %s" in update_query
    assert update_params[1] == "attempt-1"
    assert isinstance(update_params[0], datetime)


def test_release_stale_locks_skips_update_without_rows(monkeypatch):
    conn = FakeConnection(delete_rows=[])
    _patch_db(monkeypatch, conn)

    assert guard.release_stale_locks() == {"released": 0, "attempts": 0}
    assert len(conn.queries) == 1


def test_release_reservation_calls_sdk_remove():
    removed = []
    client = SimpleNamespace(appointments=SimpleNamespace(remove=removed.append))

    booking._release_reservation(client, "record-1")

    assert removed == ["record-1"]


def test_release_reservation_swallows_sdk_errors():
    def boom(_record_id):
        raise RuntimeError("DiKidi refused")

    client = SimpleNamespace(appointments=SimpleNamespace(remove=boom))

    booking._release_reservation(client, "record-1")


def test_release_reservation_without_remove_method():
    client = SimpleNamespace(appointments=SimpleNamespace())

    booking._release_reservation(client, "record-1")


def _client_with_reservation(removed):
    class FakeAppointments:
        def reserve_time(self, **_kwargs):
            return SimpleNamespace(record_id="record-1")

        def remove(self, record_id):
            removed.append(record_id)

    return SimpleNamespace(appointments=FakeAppointments(), clients=None, lock=RLock())


def test_book_one_releases_reservation_when_client_card_is_incomplete(monkeypatch):
    removed = []
    client = _client_with_reservation(removed)

    monkeypatch.setattr(booking, "_find_existing_client", lambda *_args: None)
    monkeypatch.setattr(booking, "lock_client_phone", lambda _phone: nullcontext())
    monkeypatch.setattr(
        booking,
        "_create_and_confirm_client",
        lambda *_args: SimpleNamespace(id="", name="", phone=""),
    )

    with pytest.raises(RuntimeError, match="полные данные карточки"):
        booking.book_one(
            client,
            master_id="master-1",
            service_ids=["service-1"],
            date="2026-12-10",
            time_value="10:00",
            client_name="Анна",
            client_phone="+7 999 123-45-67",
        )

    assert removed == ["record-1"]


def test_book_one_keeps_reservation_when_save_is_attempted(monkeypatch):
    removed = []
    client = _client_with_reservation(removed)
    client.appointments.save_appointment = lambda **_kwargs: {"error": 0}

    existing = SimpleNamespace(id="client-1", name="Анна", phone="+7 999 123-45-67")
    monkeypatch.setattr(booking, "_find_existing_client", lambda *_args: existing)
    monkeypatch.setattr(booking, "_verify_saved_record", lambda *_a, **_k: True)

    booking.book_one(
        client,
        master_id="master-1",
        service_ids=["service-1"],
        date="2026-12-10",
        time_value="10:00",
        client_name="Анна",
        client_phone="+7 999 123-45-67",
    )

    assert removed == []


def test_book_one_rejects_without_saving_when_reservation_fails(monkeypatch):
    saved = []

    class FakeAppointments:
        def reserve_time(self, **_kwargs):
            raise RuntimeError("slot is busy")

        def save_appointment(self, **kwargs):
            saved.append(kwargs)
            return {"error": 0}

    client = SimpleNamespace(appointments=FakeAppointments(), clients=None, lock=RLock())
    monkeypatch.setattr(booking, "_find_existing_client", lambda *_args: None)

    with pytest.raises(booking.BookingRejectedError):
        booking.book_one(
            client,
            master_id="master-1",
            service_ids=["service-1"],
            date="2026-12-10",
            time_value="10:00",
            client_name="Анна",
            client_phone="+7 999 123-45-67",
        )

    assert saved == []


def test_finish_attempt_releases_refused_lock(monkeypatch):
    conn = FakeConnection()
    _patch_db(monkeypatch, conn)

    guard.finish_attempt(
        "attempt-1",
        "uncertain",
        [
            {
                "master_id": "master-1",
                "date": "2026-12-10",
                "time": "10:00",
                "success": False,
                "rejected": True,
                "record_id": None,
            }
        ],
    )

    assert any(
        "DELETE FROM booking_slot_locks" in query and "attempt_id = %s" in query
        for query, _params in conn.queries
    )


def test_execute_registered_booking_marks_refusal_as_rejected(monkeypatch):
    import booking_service as service

    captured = {}

    def fake_finish(attempt_id, status, results):
        captured["status"] = status
        captured["results"] = results

    def boom(*_args, **_kwargs):
        raise booking.BookingRejectedError("DiKidi не зарезервировал время.")

    monkeypatch.setattr(service, "_get_client", lambda: SimpleNamespace())
    monkeypatch.setattr(service, "book_one", boom)
    monkeypatch.setattr(service, "finish_attempt", fake_finish)

    operation = service.execute_registered_booking(
        attempt_id="attempt-1",
        bookings=[
            {
                "master_id": "master-1",
                "service_ids": ["service-1"],
                "date": "2026-12-10",
                "time": "10:00",
            }
        ],
        client_name="Анна",
        client_phone="+7 999 123-45-67",
    )

    assert operation.items[0].rejected is True
    assert captured["results"][0]["rejected"] is True
    assert operation.final_status == "uncertain"
