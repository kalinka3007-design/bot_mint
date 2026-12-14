from datetime import date
from types import SimpleNamespace

import pytest

import booking_service as service
from booking_guard import SlotConflictError


def sample_booking():
    return {
        "master_id": "master_1",
        "master_name": "Алла",
        "service_ids": ["service_1"],
        "service_name": "Тестовая услуга",
        "date": "2026-12-10",
        "time": "10:00",
        "duration_minutes": 60,
    }


def test_registration_success(monkeypatch):
    calls = []

    def fake_create_attempt(*args, **kwargs):
        calls.append((args, kwargs))
        return True

    monkeypatch.setattr(service, "create_attempt", fake_create_attempt)

    result = service.register_booking(
        attempt_id="attempt-1",
        user_id=123,
        bookings=[sample_booking()],
        client_phone="+79990000000",
        source="website",
    )

    assert result.registered is True
    assert result.duplicate is False
    assert result.conflict is False
    assert result.registration_error is False
    assert len(calls) == 1
    assert calls[0][1]["source"] == "website"


def test_registration_conflict_does_not_continue(monkeypatch):
    def fake_create_attempt(*args, **kwargs):
        raise SlotConflictError("time is occupied")

    def forbidden_client():
        raise AssertionError("DiKidi must not be called")

    monkeypatch.setattr(service, "create_attempt", fake_create_attempt)
    monkeypatch.setattr(service, "_get_client", forbidden_client)

    result = service.execute_booking(
        attempt_id="attempt-conflict",
        user_id=None,
        bookings=[sample_booking()],
        client_name="Тестовый клиент",
        client_phone="+79990000000",
        source="website",
    )

    assert result.registered is False
    assert result.conflict is True
    assert result.total == 0


def test_duplicate_registration_does_not_call_dikidi(monkeypatch):
    monkeypatch.setattr(service, "create_attempt", lambda *a, **k: False)

    def forbidden_client():
        raise AssertionError("DiKidi must not be called")

    monkeypatch.setattr(service, "_get_client", forbidden_client)

    result = service.execute_booking(
        attempt_id="attempt-duplicate",
        user_id=None,
        bookings=[sample_booking()],
        client_name="Тестовый клиент",
        client_phone="+79990000000",
        source="website",
    )

    assert result.registered is False
    assert result.duplicate is True
    assert result.total == 0


def test_registration_error_does_not_call_dikidi(monkeypatch):
    def fake_create_attempt(*args, **kwargs):
        raise RuntimeError("Neon unavailable")

    def forbidden_client():
        raise AssertionError("DiKidi must not be called")

    monkeypatch.setattr(service, "create_attempt", fake_create_attempt)
    monkeypatch.setattr(service, "_get_client", forbidden_client)

    result = service.execute_booking(
        attempt_id="attempt-error",
        user_id=None,
        bookings=[sample_booking()],
        client_name="Тестовый клиент",
        client_phone="+79990000000",
        source="website",
    )

    assert result.registered is False
    assert result.registration_error is True
    assert result.error_type == "RuntimeError"
    assert result.total == 0


def test_successful_execution_saves_confirmed_status(monkeypatch):
    booking = sample_booking()
    finish_calls = []

    monkeypatch.setattr(
        service,
        "_get_client",
        lambda: object(),
    )
    monkeypatch.setattr(
        service,
        "book_one",
        lambda *args, **kwargs: SimpleNamespace(record_id="record-123"),
    )
    monkeypatch.setattr(
        service,
        "finish_attempt",
        lambda *args: finish_calls.append(args),
    )

    result = service.execute_registered_booking(
        attempt_id="attempt-success",
        bookings=[booking],
        client_name="Тестовый клиент",
        client_phone="+79990000000",
    )

    assert result.registered is True
    assert result.success_count == 1
    assert result.total == 1
    assert result.final_status == "confirmed"
    assert result.journal_saved is True

    assert len(finish_calls) == 1
    assert finish_calls[0][0] == "attempt-success"
    assert finish_calls[0][1] == "confirmed"
    assert finish_calls[0][2][0]["record_id"] == "record-123"


def test_partial_execution_saves_uncertain_status(monkeypatch):
    bookings = [
        sample_booking(),
        {
            **sample_booking(),
            "master_id": "master_2",
            "master_name": "Мария",
            "time": "11:00",
        },
    ]
    finish_calls = []

    monkeypatch.setattr(service, "_get_client", lambda: object())

    def fake_book_one(client, *, master_id, **kwargs):
        if master_id == "master_2":
            raise RuntimeError("DiKidi error")
        return SimpleNamespace(record_id="record-123")

    monkeypatch.setattr(service, "book_one", fake_book_one)
    monkeypatch.setattr(
        service,
        "finish_attempt",
        lambda *args: finish_calls.append(args),
    )

    result = service.execute_registered_booking(
        attempt_id="attempt-partial",
        bookings=bookings,
        client_name="Тестовый клиент",
        client_phone="+79990000000",
    )

    assert result.success_count == 1
    assert result.total == 2
    assert result.final_status == "uncertain"
    assert result.journal_saved is True
    assert finish_calls[0][1] == "uncertain"
    assert [item["success"] for item in finish_calls[0][2]] == [True, False]


def test_client_creation_error_does_not_skip_journal(monkeypatch):
    finish_calls = []

    def fake_get_client():
        raise RuntimeError("Client initialization failed")

    monkeypatch.setattr(service, "_get_client", fake_get_client)
    monkeypatch.setattr(
        service,
        "finish_attempt",
        lambda *args: finish_calls.append(args),
    )

    result = service.execute_registered_booking(
        attempt_id="attempt-client-error",
        bookings=[sample_booking()],
        client_name="Тестовый клиент",
        client_phone="+79990000000",
    )

    assert result.success_count == 0
    assert result.total == 1
    assert result.final_status == "uncertain"
    assert result.journal_saved is True
    assert result.items[0].error_type == "RuntimeError"
    assert finish_calls[0][1] == "uncertain"


def test_journal_error_is_reported(monkeypatch):
    monkeypatch.setattr(service, "_get_client", lambda: object())
    monkeypatch.setattr(
        service,
        "book_one",
        lambda *args, **kwargs: SimpleNamespace(record_id="record-123"),
    )

    def fake_finish(*args):
        raise RuntimeError("Neon unavailable")

    monkeypatch.setattr(service, "finish_attempt", fake_finish)

    result = service.execute_registered_booking(
        attempt_id="attempt-journal-error",
        bookings=[sample_booking()],
        client_name="Тестовый клиент",
        client_phone="+79990000000",
    )

    assert result.success_count == 1
    assert result.final_status == "confirmed"
    assert result.journal_saved is False


def test_empty_booking_list_is_not_confirmed(monkeypatch):
    finish_calls = []

    monkeypatch.setattr(service, "_get_client", lambda: object())
    monkeypatch.setattr(
        service,
        "finish_attempt",
        lambda *args: finish_calls.append(args),
    )

    result = service.execute_registered_booking(
        attempt_id="attempt-empty",
        bookings=[],
        client_name="Тестовый клиент",
        client_phone="+79990000000",
    )

    assert result.total == 0
    assert result.final_status != "confirmed"
    assert finish_calls[0][1] != "confirmed"


def test_reconcile_deleted_bookings_checks_records_and_preserves_present_locks(monkeypatch):
    candidates = [
        {"lock_id": 1, "record_id": "record-present", "record_date": "2026-12-10"},
        {"lock_id": 2, "record_id": "record-deleted", "record_date": "2026-12-10"},
    ]
    updates = []

    class FakeAppointments:
        def get_records(self, date_from, date_to):
            assert date_from == date_to == "2026-12-10"
            return [SimpleNamespace(id="record-present")]

    monkeypatch.setattr(service, "get_reconciliation_candidates", lambda: candidates)
    monkeypatch.setattr(
        service,
        "update_record_presence",
        lambda lock_id, record_id, *, present: (
            updates.append((lock_id, record_id, present)) or ("present" if present else "waiting")
        ),
    )
    monkeypatch.setattr(
        service,
        "_get_client",
        lambda: SimpleNamespace(appointments=FakeAppointments()),
    )

    result = service.reconcile_deleted_bookings()

    assert result == {"skipped": False, "checked": 2, "released": 0, "errors": 0}
    assert updates == [
        (1, "record-present", True),
        (2, "record-deleted", False),
    ]


def test_reconcile_deleted_bookings_does_not_unlock_on_journal_error(monkeypatch):
    candidates = [{"lock_id": 1, "record_id": "record-1", "record_date": "2026-12-10"}]
    updates = []

    class FakeAppointments:
        def get_records(self, date_from, date_to):
            raise RuntimeError("API unavailable")

    monkeypatch.setattr(service, "get_reconciliation_candidates", lambda: candidates)
    monkeypatch.setattr(
        service,
        "update_record_presence",
        lambda *args, **kwargs: updates.append((args, kwargs)),
    )
    monkeypatch.setattr(
        service,
        "_get_client",
        lambda: SimpleNamespace(appointments=FakeAppointments()),
    )

    result = service.reconcile_deleted_bookings()

    assert result["checked"] == 0
    assert result["released"] == 0
    assert result["errors"] == 1
    assert updates == []


def uncertain_candidate(lock_id=1, master_id="master-1", day=date(2026, 12, 10), start=600):
    return {
        "lock_id": lock_id,
        "attempt_id": "attempt-1",
        "master_id": master_id,
        "booking_date": day,
        "start_minute": start,
    }


def test_reconcile_uncertain_locks_confirms_lock_found_in_journal(monkeypatch):
    confirms = []
    releases = []

    class FakeAppointments:
        def get_records(self, date_from, date_to):
            assert date_from == date_to == "2026-12-10"
            return [
                SimpleNamespace(id="record-1", master_id="master-1", time_start="10:00"),
                SimpleNamespace(id="record-2", master_id="master-2", time_start="10:00"),
            ]

    monkeypatch.setattr(
        service,
        "get_uncertain_lock_candidates",
        lambda **kwargs: [uncertain_candidate()],
    )
    monkeypatch.setattr(
        service,
        "confirm_uncertain_lock",
        lambda *args: confirms.append(args) or True,
    )
    monkeypatch.setattr(
        service, "release_uncertain_locks", lambda attempt_id: releases.append(attempt_id) or 1
    )
    monkeypatch.setattr(
        service,
        "_get_client",
        lambda: SimpleNamespace(appointments=FakeAppointments()),
    )

    result = service.reconcile_uncertain_locks()

    assert result == {"skipped": False, "checked": 1, "confirmed": 1, "released": 0, "errors": 0}
    assert confirms == [(1, "attempt-1", "record-1", date(2026, 12, 10))]
    assert releases == []


def test_reconcile_uncertain_locks_releases_lock_missing_from_journal(monkeypatch):
    class FakeAppointments:
        def get_records(self, date_from, date_to):
            return []

    monkeypatch.setattr(
        service,
        "get_uncertain_lock_candidates",
        lambda **kwargs: [uncertain_candidate()],
    )
    monkeypatch.setattr(
        service,
        "confirm_uncertain_lock",
        lambda *args: (_ for _ in ()).throw(AssertionError("Подтверждать нечего")),
    )
    monkeypatch.setattr(service, "release_uncertain_locks", lambda attempt_id: 2)
    monkeypatch.setattr(
        service,
        "_get_client",
        lambda: SimpleNamespace(appointments=FakeAppointments()),
    )

    result = service.reconcile_uncertain_locks()

    assert result == {"skipped": False, "checked": 1, "confirmed": 0, "released": 2, "errors": 0}


def test_reconcile_uncertain_locks_keeps_locks_on_journal_error(monkeypatch):
    class FakeAppointments:
        def get_records(self, date_from, date_to):
            raise RuntimeError("API unavailable")

    monkeypatch.setattr(
        service,
        "get_uncertain_lock_candidates",
        lambda **kwargs: [uncertain_candidate(), uncertain_candidate(lock_id=2)],
    )
    monkeypatch.setattr(
        service,
        "confirm_uncertain_lock",
        lambda *args: (_ for _ in ()).throw(AssertionError("Журнал недоступен")),
    )
    monkeypatch.setattr(
        service,
        "release_uncertain_locks",
        lambda attempt_id: (_ for _ in ()).throw(AssertionError("Журнал недоступен")),
    )
    monkeypatch.setattr(
        service,
        "_get_client",
        lambda: SimpleNamespace(appointments=FakeAppointments()),
    )

    result = service.reconcile_uncertain_locks()

    assert result == {"skipped": False, "checked": 2, "confirmed": 0, "released": 0, "errors": 2}


def test_reconcile_uncertain_locks_tolerates_record_without_time(monkeypatch):
    class FakeAppointments:
        def get_records(self, date_from, date_to):
            return [SimpleNamespace(id="record-1", master_id="master-1", time_start=None)]

    monkeypatch.setattr(
        service,
        "get_uncertain_lock_candidates",
        lambda **kwargs: [uncertain_candidate()],
    )
    monkeypatch.setattr(service, "confirm_uncertain_lock", lambda *args: True)
    monkeypatch.setattr(service, "release_uncertain_locks", lambda attempt_id: 1)
    monkeypatch.setattr(
        service,
        "_get_client",
        lambda: SimpleNamespace(appointments=FakeAppointments()),
    )

    result = service.reconcile_uncertain_locks()

    assert result["confirmed"] == 0
    assert result["released"] == 0
    assert result["errors"] == 1


def test_reconcile_uncertain_locks_reads_age_from_env(monkeypatch):
    seen = {}

    class FakeAppointments:
        def get_records(self, date_from, date_to):
            return []

    def fake_candidates(**kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setenv("BOOKING_UNCERTAIN_RECONCILE_MINUTES", "3")
    monkeypatch.setattr(service, "get_uncertain_lock_candidates", fake_candidates)
    monkeypatch.setattr(
        service,
        "_get_client",
        lambda: SimpleNamespace(appointments=FakeAppointments()),
    )

    result = service.reconcile_uncertain_locks()

    assert seen == {"min_age_minutes": 3}
    assert result == {"skipped": False, "checked": 0, "confirmed": 0, "released": 0, "errors": 0}


@pytest.mark.parametrize("raw", ["", "не число", "-5"])
def test_reconcile_uncertain_locks_falls_back_to_default_age(monkeypatch, raw):
    seen = {}

    def fake_candidates(**kwargs):
        seen.update(kwargs)
        return []

    monkeypatch.setenv("BOOKING_UNCERTAIN_RECONCILE_MINUTES", raw)
    monkeypatch.setattr(service, "get_uncertain_lock_candidates", fake_candidates)
    monkeypatch.setattr(
        service,
        "_get_client",
        lambda: SimpleNamespace(appointments=SimpleNamespace(get_records=lambda a, b: [])),
    )

    service.reconcile_uncertain_locks()

    assert seen == {"min_age_minutes": 10}


def test_reconcile_uncertain_locks_skips_when_already_running(monkeypatch):
    acquired = service._uncertain_reconcile_lock.acquire(blocking=False)
    assert acquired is True

    try:
        monkeypatch.setattr(
            service,
            "get_uncertain_lock_candidates",
            lambda **kwargs: (_ for _ in ()).throw(AssertionError("Второй проход не нужен")),
        )

        result = service.reconcile_uncertain_locks()
    finally:
        service._uncertain_reconcile_lock.release()

    assert result == {"skipped": True, "checked": 0, "confirmed": 0, "released": 0, "errors": 0}
