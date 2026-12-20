"""Логика записи: контакты, длительность, итоговые тексты и сводка админу."""

from datetime import UTC, datetime

import pytest

from booking_flow import (
    DurationError,
    admin_summary,
    build_booking,
    build_four_hands_bookings,
    escalation_message,
    is_four_hands_booking,
    is_full_success,
    matching_duration,
    needs_escalation,
    outcome_message,
    outcome_status,
    parse_booking_contact_message,
    registration_failure_message,
    service_duration_minutes,
)

BOOKING = {
    "master_id": "1",
    "master_name": "Алла",
    "service_ids": ["21047026"],
    "service_name": "Лазерная эпиляция",
    "date": "2026-12-20",
    "time": "10:00",
    "duration_minutes": 30,
}


class Result:
    def __init__(self, record_id=None, **extra):
        if record_id is not None:
            self.record_id = record_id
        for key, value in extra.items():
            setattr(self, key, value)


class Item:
    def __init__(self, booking, success, result=None):
        self.booking = booking
        self.success = success
        self.result = result if result is not None else Result("777")


class Operation:
    def __init__(self, items, success_count=None, journal_saved=True):
        self.items = items
        self.success_count = (
            success_count if success_count is not None else sum(1 for i in items if i.success)
        )
        self.total = len(items)
        self.journal_saved = journal_saved


class Registration:
    def __init__(self, registered=True, conflict=False, duplicate=False, error_type=None):
        self.registered = registered
        self.conflict = conflict
        self.duplicate = duplicate
        self.error_type = error_type


# ==============================================
# КОНТАКТЫ
# ==============================================


@pytest.mark.parametrize(
    ("message", "expected_name", "expected_phone"),
    [
        ("Иван 89991234567", "Иван", "+79991234567"),
        ("Анна-Мария +7 999 123-45-67", "Анна Мария", "+79991234567"),
        ("+7 (999) 123-45-67", None, "+79991234567"),
        ("9991234567", None, "+79991234567"),
        ("Анна", "Анна", None),
        ("без контактов", "без контактов", None),
        ("Я", None, None),
        ("", None, None),
    ],
)
def test_parse_booking_contact_message(message, expected_name, expected_phone):
    assert parse_booking_contact_message(message) == (expected_name, expected_phone)


def test_parse_booking_contact_message_handles_none():
    assert parse_booking_contact_message(None) == (None, None)


def test_parse_booking_contact_message_ignores_foreign_numbers():
    assert parse_booking_contact_message("+1 202 555 0147")[1] is None


# ==============================================
# ДЛИТЕЛЬНОСТЬ
# ==============================================


def test_service_duration_returns_valid_minutes():
    assert service_duration_minutes({"time": 45}, service_id="1", master_id="2") == 45


@pytest.mark.parametrize("duration", [True, False, "30", None, 0, -10, 1441, 3.5])
def test_service_duration_rejects_broken_values(duration):
    with pytest.raises(DurationError):
        service_duration_minutes({"time": duration}, service_id="1", master_id="2")


def test_service_duration_rejects_missing_service():
    with pytest.raises(DurationError, match="не найдена в каталоге мастера"):
        service_duration_minutes(None, service_id="21047026", master_id="15")


def test_matching_duration_returns_shared_value():
    assert matching_duration(30, 30) == 30


def test_matching_duration_rejects_difference():
    with pytest.raises(DurationError, match="различается"):
        matching_duration(30, 60)


# ==============================================
# ДАННЫЕ ЗАПИСИ
# ==============================================


def test_build_booking_fills_all_fields():
    booking = build_booking(
        master_id="1",
        master_name="Алла",
        service_ids=["21047026"],
        service_name="Лазерная эпиляция",
        date_str="2026-12-20",
        time_str="10:00",
        duration_minutes=30,
    )

    assert booking == BOOKING


def test_build_four_hands_bookings_creates_two_records():
    option = {
        "mid_a": "1",
        "name_a": "Алла",
        "mid_b": "2",
        "name_b": "Мария",
        "date": "2026-12-20",
        "time": "10:00",
    }

    bookings = build_four_hands_bookings(
        option, service_ids=["21047026"], service_name="4 руки", duration_minutes=120
    )

    assert [b["master_id"] for b in bookings] == ["1", "2"]
    assert [b["master_name"] for b in bookings] == ["Алла", "Мария"]
    assert {b["time"] for b in bookings} == {"10:00"}
    assert bookings[0]["service_ids"] is not bookings[1]["service_ids"]


@pytest.mark.parametrize(
    ("kind", "total", "expected"),
    [("4hands", 2, True), ("4hands", 1, False), ("regular", 2, False)],
)
def test_is_four_hands_booking(kind, total, expected):
    assert is_four_hands_booking(kind, total) is expected


@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        (Operation([Item(BOOKING, True)]), True),
        (Operation([Item(BOOKING, True)], journal_saved=False), False),
        (Operation([Item(BOOKING, True), Item(BOOKING, False)]), False),
        (Operation([Item(BOOKING, False)]), False),
        (Operation([]), False),
    ],
)
def test_is_full_success(operation, expected):
    assert is_full_success(operation) is expected


# ==============================================
# ОШИБКИ БЛОКИРОВКИ
# ==============================================


def test_registration_failure_message_is_none_on_success():
    assert registration_failure_message(Registration()) is None


def test_registration_failure_message_for_conflict():
    message = registration_failure_message(Registration(registered=False, conflict=True))

    assert "время уже занято" in message


def test_registration_failure_message_for_duplicate():
    message = registration_failure_message(Registration(registered=False, duplicate=True))

    assert "уже была отправлена" in message


def test_registration_failure_message_for_error():
    message = registration_failure_message(
        Registration(registered=False, error_type="OperationalError")
    )

    assert "Не удалось безопасно начать оформление" in message


# ==============================================
# ИТОГ ЗАПИСИ
# ==============================================


def test_outcome_message_for_full_success_lists_bookings_and_phone():
    operation = Operation([Item(BOOKING, True)])

    text = outcome_message(operation, "+79991234567")

    assert text.startswith("✅ Готово! Запись подтверждена в DiKidi (1 запись):")
    assert "• Лазерная эпиляция — Алла, 20.12.2026 в 10:00" in text
    assert text.endswith("📞 +79991234567")


def test_outcome_message_uses_correct_plural_for_two_records():
    operation = Operation(
        [Item(BOOKING, True), Item({**BOOKING, "master_id": "2", "master_name": "Мария"}, True)]
    )

    text = outcome_message(operation, "+79991234567")

    assert "(2 записи)" in text


def test_outcome_message_warns_about_missing_journal():
    operation = Operation([Item(BOOKING, True)], journal_saved=False)

    text = outcome_message(operation, "+79991234567")

    assert "не удалось сохранить итог" in text
    assert "Не отправляйте повторную заявку" in text


def test_outcome_message_for_partial_success_marks_each_booking():
    operation = Operation(
        [
            Item(BOOKING, True),
            Item({**BOOKING, "master_id": "2", "master_name": "Мария"}, False),
        ]
    )

    text = outcome_message(operation, "+79991234567")

    assert "Подтверждена только часть записи: 1 из 2." in text
    assert text.count("✅ Лазерная эпиляция — Алла") == 1
    assert text.count("❌ Лазерная эпиляция — Мария") == 1


def test_outcome_message_for_failure_asks_to_contact_admin():
    operation = Operation([Item(BOOKING, False)])

    text = outcome_message(operation, "+79991234567")

    assert "Не удалось подтвердить запись в DiKidi." in text
    assert "❌ Алла — Лазерная эпиляция" in text
    assert "напишите администратору" in text


def test_outcome_message_for_empty_operation_reports_failure():
    text = outcome_message(Operation([], success_count=0), "+79991234567")

    assert "Не удалось подтвердить запись в DiKidi." in text


@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        (Operation([Item(BOOKING, True)]), "УСПЕШНО"),
        (Operation([Item(BOOKING, True)], journal_saved=False), "ТРЕБУЕТ ПРОВЕРКИ"),
        (Operation([Item(BOOKING, True), Item(BOOKING, False)]), "ЧАСТИЧНО: 1/2"),
        (Operation([Item(BOOKING, False)]), "НЕ ПОДТВЕРЖДЕНА"),
    ],
)
def test_outcome_status(operation, expected):
    assert outcome_status(operation).startswith(expected)


# ==============================================
# СВОДКА АДМИНУ
# ==============================================


def summary(operation, **overrides):
    params = {
        "attempt_id": "attempt-1",
        "name": "Анна",
        "phone": "+79991234567",
        "username": "@anna",
        "user_id": 42,
        "operation": operation,
    }
    params.update(overrides)
    return admin_summary(**params)


def test_admin_summary_lists_client_and_record_id():
    text = summary(Operation([Item(BOOKING, True)]))

    assert text.splitlines()[0] == "📋 Прямая запись DiKidi: УСПЕШНО"
    assert "ID операции: attempt-1" in text
    assert "👤 Клиент: Анна" in text
    assert "📱 Телефон: +79991234567" in text
    assert "Telegram: @anna" in text
    assert "Telegram ID: 42" in text
    assert "✅ Лазерная эпиляция — Алла, 20.12.2026 в 10:00 (ID: 777)" in text


def test_admin_summary_uses_id_attribute_when_record_id_missing():
    text = summary(Operation([Item(BOOKING, True, result=Result(id="12345"))]))

    assert "(ID: 12345)" in text


def test_admin_summary_marks_failures_without_record_id():
    text = summary(Operation([Item(BOOKING, False, result=Result("777"))]))

    assert "❌ Лазерная эпиляция — Алла, 20.12.2026 в 10:00" in text
    assert "(ID:" not in text


def test_admin_summary_reports_partial_status():
    operation = Operation([Item(BOOKING, True), Item({**BOOKING, "master_id": "2"}, False)])

    text = summary(operation)

    assert "ЧАСТИЧНО: 1/2" in text


# ==============================================
# НАПОМИНАНИЯ О НЕПРОВЕРЕННЫХ ЗАЯВКАХ
# ==============================================


def test_needs_escalation_for_unknown_outcome():
    assert needs_escalation([]) is True
    assert needs_escalation([{"success": False, "rejected": False}]) is True
    assert needs_escalation([{"success": True}, {"success": False, "rejected": False}]) is True


def test_needs_escalation_skips_definite_refusal():
    assert needs_escalation([{"success": False, "rejected": True}]) is False


def test_escalation_message_marks_repeat_and_lists_records():
    attempt = {
        "attempt_id": "abc123",
        "user_id": 4242,
        "finished_at": datetime(2026, 12, 20, 11, 5, tzinfo=UTC),
        "payload": {"bookings": []},
        "results": [
            {
                "date": "2026-12-22",
                "time": "14:00",
                "master_name": "Алла",
                "service_name": "Электроэпиляция",
                "success": False,
            }
        ],
    }

    text = escalation_message(attempt)

    assert "НАПОМИНАНИЕ" in text
    assert "требует проверки" in text
    assert "abc123" in text
    assert "20.12 в 14:05 МСК" in text
    assert "4242" in text
    assert "22.12.2026 в 14:00 — Алла, Электроэпиляция" in text


def test_escalation_message_works_without_saved_journal():
    attempt = {
        "attempt_id": "abc123",
        "user_id": None,
        "finished_at": None,
        "payload": {"bookings": [{"date": "2026-12-22", "time": "14:00"}]},
        "results": [],
    }

    text = escalation_message(attempt)

    assert "Деталей в журнале нет" not in text
    assert "22.12.2026 в 14:00" in text
    assert "Telegram ID: —" in text
