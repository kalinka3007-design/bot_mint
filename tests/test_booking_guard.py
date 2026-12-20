from datetime import UTC, date, datetime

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

    monkeypatch.setattr(guard, "is_postgres", lambda: True)
    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: FakeConnection())

    with guard.lock_client_phone("8 (999) 123-45-67"):
        assert captured["entered"] is True
        assert "exited" not in captured

    assert captured["exited"] is True
    assert "pg_advisory_xact_lock" in captured["query"]
    assert captured["params"] == ("dikidi-client:79991234567",)


def test_lock_client_phone_serializes_in_process_for_sqlite(monkeypatch):
    """Без PostgreSQL блокировка по номеру живёт в памяти процесса."""
    entered = []

    monkeypatch.setattr(guard, "is_postgres", lambda: False)
    monkeypatch.setattr(
        guard,
        "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("база не нужна")),
    )

    with guard.lock_client_phone("8 (999) 123-45-67"):
        entered.append(True)
        lock = guard._phone_lock("79991234567")
        assert lock.locked()

    assert entered == [True]
    assert not lock.locked()


def test_lock_client_phone_rejects_invalid_phone_before_connecting(monkeypatch):
    monkeypatch.setattr(
        guard,
        "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("Подключение к базе не должно запускаться")),
    )

    with pytest.raises(ValueError, match="некорректный номер"):
        with guard.lock_client_phone("12345"):
            pass


def test_get_reconciliation_candidates_returns_confirmed_records(monkeypatch):
    class FakeCursor:
        def fetchall(self):
            return [(7, "attempt-1", "record-1", "master-1", date(2026, 12, 10))]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            assert "status = 'confirmed'" in query
            assert "record_id IS NOT NULL" in query
            assert len(params) == 2
            assert params[0] == date.today()
            assert params[1] == 500
            return FakeCursor()

    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: FakeConnection())

    assert guard.get_reconciliation_candidates() == [
        {
            "lock_id": 7,
            "attempt_id": "attempt-1",
            "record_id": "record-1",
            "master_id": "master-1",
            "record_date": date(2026, 12, 10),
        }
    ]


def test_update_record_presence_resets_missing_timer(monkeypatch):
    captured = {}

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            captured["query"] = query
            captured["params"] = params

    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: FakeConnection())

    result = guard.update_record_presence(7, "record-1", present=True)

    assert result == "present"
    assert "missing_since = NULL" in captured["query"]
    assert captured["params"] == (7, "record-1")


def test_update_record_presence_waits_five_minutes_before_release(monkeypatch):
    calls = []

    class FakeCursor:
        def fetchone(self):
            return (False,)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            calls.append(query)
            if "RETURNING missing_since <=" in query:
                return FakeCursor()
            raise AssertionError("Deletion must not run before five minutes")

    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: FakeConnection())

    assert guard.update_record_presence(7, "record-1", present=False) == "waiting"
    assert len(calls) == 1
    assert "RETURNING missing_since <=" in calls[0]


def test_update_record_presence_releases_after_five_minutes(monkeypatch):
    calls = []

    class FakeCursor:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            calls.append(query)
            if "RETURNING missing_since <=" in query:
                return FakeCursor((True,))
            if query.lstrip().startswith("DELETE"):
                return FakeCursor((7,))
            raise AssertionError("Unexpected SQL")

    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: FakeConnection())

    assert guard.update_record_presence(7, "record-1", present=False) == "released"
    assert len(calls) == 2
    assert all("missing_since <=" in query for query in calls)


def test_get_uncertain_lock_candidates_returns_aged_uncertain_locks(monkeypatch):
    captured = {}

    class FakeCursor:
        def fetchall(self):
            return [(3, "attempt-1", "master-1", date(2026, 12, 10), 600)]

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

    assert guard.get_uncertain_lock_candidates(min_age_minutes=10) == [
        {
            "lock_id": 3,
            "attempt_id": "attempt-1",
            "master_id": "master-1",
            "booking_date": date(2026, 12, 10),
            "start_minute": 600,
        }
    ]
    assert "status = 'uncertain'" in captured["query"]
    assert "created_at <= %s" in captured["query"]

    today_param, cutoff, limit = captured["params"]
    assert today_param == date.today()
    assert limit == 500
    assert isinstance(cutoff, datetime)
    assert cutoff < datetime.now(UTC)


@pytest.mark.parametrize("min_age", [True, -1, "10", 1.5])
def test_get_uncertain_lock_candidates_rejects_bad_age(monkeypatch, min_age):
    monkeypatch.setattr(
        guard,
        "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("база не должна дёргаться")),
    )

    with pytest.raises(ValueError, match="возраст"):
        guard.get_uncertain_lock_candidates(min_age_minutes=min_age)


@pytest.mark.parametrize("limit", [True, 0, 5001, "10"])
def test_get_uncertain_lock_candidates_rejects_bad_limit(monkeypatch, limit):
    monkeypatch.setattr(
        guard,
        "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("база не должна дёргаться")),
    )

    with pytest.raises(ValueError, match="лимит"):
        guard.get_uncertain_lock_candidates(limit=limit)


def test_confirm_uncertain_lock_marks_lock_and_overnight_tail(monkeypatch):
    calls = []

    class FakeCursor:
        def __init__(self, row):
            self.row = row

        def fetchone(self):
            return self.row

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            calls.append((query, params))
            if "WHERE id = %s" in query:
                return FakeCursor((3,))
            return FakeCursor(None)

    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: FakeConnection())

    confirmed = guard.confirm_uncertain_lock(3, "attempt-1", "record-1", date(2026, 12, 10))

    assert confirmed is True
    assert len(calls) == 2
    assert calls[0][1] == ("record-1", date(2026, 12, 10), 3)
    assert "start_minute = 0" in calls[1][0]
    assert "booking_date = %s" in calls[1][0]
    assert calls[1][1] == (
        "record-1",
        date(2026, 12, 10),
        "attempt-1",
        date(2026, 12, 11),
    )


def test_confirm_uncertain_lock_returns_false_when_already_resolved(monkeypatch):
    class FakeCursor:
        def fetchone(self):
            return None

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            return FakeCursor()

    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: FakeConnection())

    assert guard.confirm_uncertain_lock(3, "attempt-1", "record-1", date(2026, 12, 10)) is False


def test_confirm_uncertain_lock_rejects_empty_record(monkeypatch):
    monkeypatch.setattr(
        guard,
        "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("база не должна дёргаться")),
    )

    with pytest.raises(ValueError, match="идентификатор"):
        guard.confirm_uncertain_lock(3, "attempt-1", "  ", date(2026, 12, 10))


def test_release_uncertain_locks_counts_removed_rows(monkeypatch):
    queries = []

    class FakeCursor:
        def fetchall(self):
            return [(3,), (4,)]

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            queries.append((query, params))
            return FakeCursor()

    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: FakeConnection())

    assert guard.release_uncertain_locks("attempt-1") == 2

    delete_query, delete_params = queries[0]
    assert delete_query.lstrip().startswith("DELETE")
    assert "status = 'uncertain'" in delete_query
    assert delete_params == ("attempt-1",)

    # Записи в журнале нет — напоминать администратору больше не о чем.
    mark_query, mark_params = queries[1]
    assert "escalated_at = COALESCE(escalated_at, %s)" in mark_query
    assert mark_params[1] == "attempt-1"
    assert isinstance(mark_params[0], datetime)


# ==============================================
# НАПОМИНАНИЯ О НЕПРОВЕРЕННЫХ ЗАЯВКАХ
# ==============================================


def test_get_escalation_candidates_returns_aged_attempts(monkeypatch):
    captured = {}
    finished = datetime(2026, 12, 20, 8, 0, tzinfo=UTC)

    class FakeCursor:
        def fetchall(self):
            return [
                (
                    "attempt-1",
                    42,
                    {"bookings": [{"date": "2026-12-22", "time": "14:00"}]},
                    [{"success": False, "rejected": False}],
                    finished,
                )
            ]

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

    assert guard.get_escalation_candidates(min_age_minutes=60) == [
        {
            "attempt_id": "attempt-1",
            "user_id": 42,
            "payload": {"bookings": [{"date": "2026-12-22", "time": "14:00"}]},
            "results": [{"success": False, "rejected": False}],
            "finished_at": finished,
        }
    ]
    assert "escalated_at IS NULL" in captured["query"]
    assert "finished_at <= %s" in captured["query"]

    cutoff, limit = captured["params"]
    assert limit == 50
    assert isinstance(cutoff, datetime)


@pytest.mark.parametrize("min_age", [True, -1, "10", 1.5])
def test_get_escalation_candidates_rejects_bad_age(monkeypatch, min_age):
    monkeypatch.setattr(
        guard,
        "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("база не должна дёргаться")),
    )

    with pytest.raises(ValueError, match="возраст"):
        guard.get_escalation_candidates(min_age_minutes=min_age)


@pytest.mark.parametrize("limit", [True, 0, 501, "10"])
def test_get_escalation_candidates_rejects_bad_limit(monkeypatch, limit):
    monkeypatch.setattr(
        guard,
        "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("база не должна дёргаться")),
    )

    with pytest.raises(ValueError, match="лимит"):
        guard.get_escalation_candidates(limit=limit)


def test_mark_escalated_returns_marked_count(monkeypatch):
    queries = []

    class FakeCursor:
        def fetchone(self):
            return ("attempt-1",)

    class FakeConnection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, query, params):
            queries.append((query, params))
            return FakeCursor()

    monkeypatch.setattr(guard, "init_db", lambda: None)
    monkeypatch.setattr(guard, "_connect", lambda: FakeConnection())

    assert guard.mark_escalated(["attempt-1", "attempt-2"]) == 2

    assert len(queries) == 2
    query, params = queries[0]
    assert "escalated_at = %s" in query
    assert params[1] == "attempt-1"
    assert isinstance(params[0], datetime)


def test_mark_escalated_skips_empty_list(monkeypatch):
    monkeypatch.setattr(
        guard,
        "_connect",
        lambda: (_ for _ in ()).throw(AssertionError("база не должна дёргаться")),
    )

    assert guard.mark_escalated([]) == 0
