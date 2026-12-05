from datetime import date

import pytest

import booking_guard as guard
from booking_guard import (
    InvalidBookingDurationError,
    SlotConflictError,
    _build_lock_entries,
    _check_internal_overlaps,
)


def booking(
    master_id="master_1",
    day="2026-12-10",
    time="10:00",
    duration=60,
):
    return {
        "master_id": master_id,
        "service_ids": ["service_1"],
        "date": day,
        "time": time,
        "duration_minutes": duration,
    }


def test_exact_duration_creates_correct_interval():
    entries = _build_lock_entries([booking(duration=90)])

    assert entries == [
        {
            "master_id": "master_1",
            "booking_date": date(2026, 12, 10),
            "start_minute": 600,
            "end_minute": 690,
        }
    ]


def test_unknown_duration_stops_booking():
    with pytest.raises(InvalidBookingDurationError):
        _build_lock_entries([booking(duration=None)])


@pytest.mark.parametrize(
    "duration",
    [True, 0, -30, 1441, "около 1 часа", "60"],
)
def test_invalid_duration_stops_booking(duration):
    with pytest.raises(InvalidBookingDurationError):
        _build_lock_entries([booking(duration=duration)])


def test_missing_duration_stops_booking():
    item = booking()
    del item["duration_minutes"]

    with pytest.raises(InvalidBookingDurationError):
        _build_lock_entries([item])


def test_booking_crossing_midnight_creates_two_intervals():
    entries = _build_lock_entries([booking(time="23:30", duration=120)])

    assert entries == [
        {
            "master_id": "master_1",
            "booking_date": date(2026, 12, 10),
            "start_minute": 1410,
            "end_minute": 1440,
        },
        {
            "master_id": "master_1",
            "booking_date": date(2026, 12, 11),
            "start_minute": 0,
            "end_minute": 90,
        },
    ]


def test_overlapping_bookings_for_same_master_are_rejected():
    entries = _build_lock_entries(
        [
            booking(time="10:00", duration=60),
            booking(time="10:30", duration=60),
        ]
    )

    with pytest.raises(SlotConflictError):
        _check_internal_overlaps(entries)


def test_touching_bookings_for_same_master_are_allowed():
    entries = _build_lock_entries(
        [
            booking(time="10:00", duration=60),
            booking(time="11:00", duration=60),
        ]
    )

    _check_internal_overlaps(entries)


def test_same_time_for_different_masters_is_allowed():
    entries = _build_lock_entries(
        [
            booking(master_id="master_A", time="12:00", duration=120),
            booking(master_id="master_B", time="12:00", duration=120),
        ]
    )

    _check_internal_overlaps(entries)


def test_four_hands_booking_uses_two_separate_master_locks():
    entries = _build_lock_entries(
        [
            booking(master_id="master_A", time="12:00", duration=120),
            booking(master_id="master_B", time="12:00", duration=120),
        ]
    )

    _check_internal_overlaps(entries)

    assert len(entries) == 2
    assert {entry["master_id"] for entry in entries} == {
        "master_A",
        "master_B",
    }


def test_unknown_duration_is_rejected_before_conflict_check():
    with pytest.raises(InvalidBookingDurationError):
        _build_lock_entries(
            [
                booking(time="10:00", duration=None),
                booking(time="15:00", duration=60),
            ]
        )


def test_different_dates_do_not_conflict():
    entries = _build_lock_entries(
        [
            booking(day="2026-12-10", time="10:00", duration=60),
            booking(day="2026-12-11", time="10:00", duration=60),
        ]
    )

    _check_internal_overlaps(entries)


def test_get_active_locks_returns_sorted_intervals(monkeypatch):
    captured = {}

    class FakeCursor:
        def fetchall(self):
            return [(720, 840), (600, 660)]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            captured["query"] = query
            captured["params"] = params
            return FakeCursor()

    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: FakeConnection())

    result = guard.get_active_locks("master_1", "2026-12-10")

    assert result == [
        {"start_minute": 720, "end_minute": 840},
        {"start_minute": 600, "end_minute": 660},
    ]
    assert captured["params"] == ("master_1", date(2026, 12, 10))
    assert "processing" in captured["query"]
    assert "confirmed" in captured["query"]
    assert "uncertain" in captured["query"]


def test_get_active_locks_returns_empty_list_when_no_locks(monkeypatch):
    class FakeCursor:
        def fetchall(self):
            return []

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            return FakeCursor()

    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: FakeConnection())

    assert (
        guard.get_active_locks(
            "master_1",
            "2026-12-10",
        )
        == []
    )


def test_lock_client_phone_uses_normalized_phone_and_advisory_lock(monkeypatch):
    captured = {}

    class FakeConnection:
        def __enter__(self):
            captured["entered"] = True
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            captured["exited"] = True
            return False

        def execute(self, query, params):
            captured["query"] = query
            captured["params"] = params

    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: FakeConnection())

    with guard.lock_client_phone("8 (999) 123-45-67"):
        assert captured["entered"] is True
        assert "exited" not in captured

    assert captured["exited"] is True

    assert captured["exited"] is True
    assert "pg_advisory_xact_lock" in captured["query"]
    assert captured["params"] == ("mintglow:dikidi-client:79991234567",)


def test_lock_client_phone_rejects_invalid_phone_before_connecting(monkeypatch):
    monkeypatch.setattr(
        guard,
        "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("Подключение к Neon не должно запускаться")),
    )

    with pytest.raises(ValueError, match="некорректный номер"):
        with guard.lock_client_phone("12345"):
            pass
