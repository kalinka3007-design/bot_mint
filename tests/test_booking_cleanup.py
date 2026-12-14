from contextlib import nullcontext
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
    assert "make_interval" in delete_query
    assert delete_params == (30, 120)


def test_release_stale_locks_reads_ttl_from_env(monkeypatch):
    conn = FakeConnection(delete_rows=[])
    _patch_db(monkeypatch, conn)
    monkeypatch.setenv("BOOKING_LOCK_TTL_MINUTES", "15")
    monkeypatch.setenv("BOOKING_PROCESSING_TTL_MINUTES", "5")

    guard.release_stale_locks()

    assert conn.queries[0][1] == (5, 15)


def test_release_stale_locks_ignores_broken_ttl(monkeypatch):
    conn = FakeConnection(delete_rows=[])
    _patch_db(monkeypatch, conn)
    monkeypatch.setenv("BOOKING_LOCK_TTL_MINUTES", "позже")
    monkeypatch.setenv("BOOKING_PROCESSING_TTL_MINUTES", "-3")

    guard.release_stale_locks()

    assert conn.queries[0][1] == (30, 120)


def test_release_stale_locks_marks_hung_attempts(monkeypatch):
    conn = FakeConnection(delete_rows=[("attempt-1",), ("attempt-1",)])
    _patch_db(monkeypatch, conn)

    result = guard.release_stale_locks()

    assert result == {"released": 2, "attempts": 1}
    update_query, update_params = conn.queries[1]
    assert "UPDATE booking_attempts" in update_query
    assert update_params == (["attempt-1"],)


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
