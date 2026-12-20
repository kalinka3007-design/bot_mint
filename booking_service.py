from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from booking_flow import needs_escalation
from booking_guard import (
    SlotConflictError,
    confirm_uncertain_lock,
    create_attempt,
    finish_attempt,
    get_escalation_candidates,
    get_reconciliation_candidates,
    get_uncertain_lock_candidates,
    mark_escalated,
    release_stale_locks,
    release_uncertain_locks,
    update_record_presence,
)
from direct_booking import (
    BookingRejectedError,
    _normalize_booking_time,
    book_one,
    create_direct_booking_client,
)

log = logging.getLogger(__name__)

_client = None
_client_lock = threading.Lock()
_reconcile_lock = threading.Lock()
_uncertain_reconcile_lock = threading.Lock()


@dataclass
class BookingRegistrationResult:
    """Результат регистрации заявки и блокировки времени в защитном журнале."""

    registered: bool = False
    duplicate: bool = False
    conflict: bool = False
    registration_error: bool = False
    error_type: str | None = None


@dataclass
class BookingItemResult:
    """Результат одной записи в DiKidi."""

    booking: dict[str, Any]
    success: bool
    result: Any | None = None
    error_type: str | None = None
    rejected: bool = False


@dataclass
class BookingOperationResult:
    """Итог всей операции бронирования."""

    registered: bool = False
    duplicate: bool = False
    conflict: bool = False
    registration_error: bool = False
    journal_saved: bool = False
    final_status: str | None = None
    items: list[BookingItemResult] = field(default_factory=list)
    error_type: str | None = None

    @property
    def total(self) -> int:
        return len(self.items)

    @property
    def success_count(self) -> int:
        return sum(1 for item in self.items if item.success)


def _get_client():
    """Создаёт общий клиент DiKidi только при первом обращении."""
    global _client

    with _client_lock:
        if _client is None:
            _client = create_direct_booking_client()
        return _client


def close_booking_client() -> None:
    """Закрывает общий клиент DiKidi при остановке приложения."""
    global _client

    with _client_lock:
        client = _client
        _client = None

    if client is not None:
        client.close()


def register_booking(
    *,
    attempt_id: str,
    user_id: int | None,
    bookings: list[dict[str, Any]],
    client_phone: str,
    source: str,
) -> BookingRegistrationResult:
    """
    Регистрирует заявку в базе и блокирует выбранные интервалы.

    DiKidi на этом этапе не вызывается.
    """

    result = BookingRegistrationResult()

    try:
        is_new = create_attempt(
            attempt_id,
            user_id,
            bookings,
            client_phone,
            source=source,
        )
    except SlotConflictError:
        log.warning("Конфликт времени при регистрации заявки: %s", attempt_id)
        result.conflict = True
        return result
    except Exception as exc:
        log.exception("Не удалось зарегистрировать заявку в базе")
        result.registration_error = True
        result.error_type = type(exc).__name__
        return result

    if not is_new:
        log.warning("Повторная заявка заблокирована: %s", attempt_id)
        result.duplicate = True
        return result

    result.registered = True
    return result


def execute_registered_booking(
    *,
    attempt_id: str,
    bookings: list[dict[str, Any]],
    client_name: str,
    client_phone: str,
) -> BookingOperationResult:
    """
    Выполняет уже зарегистрированную в базе заявку.

    Вызывает DiKidi, собирает результаты и сохраняет итоговый статус
    в защитном журнале.

    Функция синхронная. Из асинхронного Telegram вызывается
    через asyncio.to_thread().
    """

    operation = BookingOperationResult(registered=True)
    client_error_type: str | None = None

    try:
        client = _get_client()
    except Exception as exc:
        log.exception("Не удалось создать клиента DiKidi")
        client = None
        client_error_type = type(exc).__name__
    else:
        client_error_type = None

    for booking in bookings:
        if client is None:
            operation.items.append(
                BookingItemResult(
                    booking=booking,
                    success=False,
                    error_type=client_error_type,
                )
            )
            continue

        try:
            result = book_one(
                client,
                master_id=booking["master_id"],
                service_ids=booking["service_ids"],
                date=booking["date"],
                time_value=booking["time"],
                client_name=client_name,
                client_phone=client_phone,
            )
            operation.items.append(
                BookingItemResult(
                    booking=booking,
                    success=True,
                    result=result,
                )
            )
        except (BookingRejectedError, ValueError) as exc:
            # DiKidi отказал до сохранения: записи в журнале нет,
            # поэтому блокировку нужно снять сразу, а не ждать TTL.
            log.warning(
                "DiKidi отклонил запись для мастера %s (%s)",
                booking.get("master_name", "unknown"),
                type(exc).__name__,
            )
            operation.items.append(
                BookingItemResult(
                    booking=booking,
                    success=False,
                    error_type=type(exc).__name__,
                    rejected=True,
                )
            )
        except Exception as exc:
            log.warning(
                "Direct booking failed for master %s (%s)",
                booking.get("master_name", "unknown"),
                type(exc).__name__,
            )
            operation.items.append(
                BookingItemResult(
                    booking=booking,
                    success=False,
                    error_type=type(exc).__name__,
                )
            )

    operation.final_status = (
        "confirmed" if bookings and operation.success_count == len(bookings) else "uncertain"
    )

    stored_results = []

    for item in operation.items:
        booking = item.booking
        item_result: Any | None = item.result

        record_id = None
        if item.success and item_result is not None:
            record_id = getattr(item_result, "record_id", None) or getattr(item_result, "id", None)

        stored_results.append(
            {
                "master_id": str(booking["master_id"]),
                "master_name": str(booking.get("master_name", "")),
                "service_name": str(booking.get("service_name", "")),
                "date": str(booking["date"]),
                "time": str(booking["time"]),
                "success": item.success,
                "rejected": item.rejected,
                "record_id": (str(record_id) if record_id is not None else None),
            }
        )

    try:
        finish_attempt(
            attempt_id,
            operation.final_status,
            stored_results,
        )
        operation.journal_saved = True
    except Exception:
        log.exception(
            "Не удалось сохранить результат бронирования в базе: %s",
            attempt_id,
        )

    return operation


def reconcile_deleted_bookings() -> dict[str, int | bool]:
    """
    Проверяет подтверждённые записи по журналу DiKidi.

    Если запись отсутствует в успешных проверках не менее пяти минут,
    её локальная блокировка снимается. Ошибки и неполные ответы ничего
    не разблокируют.
    """
    if not _reconcile_lock.acquire(blocking=False):
        return {"skipped": True, "checked": 0, "released": 0, "errors": 0}

    checked = 0
    released = 0
    errors = 0

    try:
        candidates = get_reconciliation_candidates()
        if not candidates:
            return {"skipped": False, "checked": 0, "released": 0, "errors": 0}

        client = _get_client()
        by_date: dict[str, list[dict[str, Any]]] = {}

        for item in candidates:
            day = str(item["record_date"])
            by_date.setdefault(day, []).append(item)

        for day, day_items in by_date.items():
            try:
                records = client.appointments.get_records(day, day)
                if not isinstance(records, list | tuple):
                    raise RuntimeError("DiKidi returned an incomplete journal result")

                record_ids = set()
                for record in records:
                    record_id = getattr(record, "id", None)
                    if record_id is None or not str(record_id).strip():
                        raise RuntimeError("DiKidi returned a record without an ID")
                    record_ids.add(str(record_id))

            except Exception as exc:
                log.warning(
                    "Не удалось безопасно проверить журнал DiKidi за дату %s (%s)",
                    day,
                    type(exc).__name__,
                )
                errors += len(day_items)
                continue

            for item in day_items:
                checked += 1
                try:
                    state = update_record_presence(
                        item["lock_id"],
                        item["record_id"],
                        present=item["record_id"] in record_ids,
                    )
                    if state == "released":
                        released += 1
                except Exception as exc:
                    log.warning(
                        "Не удалось обновить блокировку записи (%s)",
                        type(exc).__name__,
                    )
                    errors += 1

        if released:
            log.info("Освобождено блокировок после подтверждённого удаления: %s", released)

        return {
            "skipped": False,
            "checked": checked,
            "released": released,
            "errors": errors,
        }

    finally:
        _reconcile_lock.release()


def _env_minutes(name: str, default: int) -> int:
    """Читает возраст блокировки из окружения, не падая на мусоре."""
    raw = os.getenv(name, "").strip()

    if not raw:
        return default

    try:
        value = int(raw)
    except ValueError:
        return default

    return value if value >= 0 else default


def _minutes_of(value: Any) -> int | None:
    """Переводит время из журнала DiKidi в минуты от полуночи."""
    normalized = _normalize_booking_time(value)

    if normalized is None:
        return None

    hour_text, minute_text = normalized.split(":")
    return int(hour_text) * 60 + int(minute_text)


def reconcile_uncertain_locks() -> dict[str, int | bool]:
    """
    Сверяет неподтверждённые блокировки с журналом DiKidi.

    Найденная по мастеру, дате и времени запись подтверждает блокировку, а
    прочитанный журнал без такой записи снимает её. Ошибки чтения ничего не
    меняют: по TTL блокировка снимется позже.
    """
    if not _uncertain_reconcile_lock.acquire(blocking=False):
        return {
            "skipped": True,
            "checked": 0,
            "confirmed": 0,
            "released": 0,
            "errors": 0,
        }

    checked = 0
    confirmed = 0
    released = 0
    errors = 0

    try:
        min_age = _env_minutes("BOOKING_UNCERTAIN_RECONCILE_MINUTES", 10)
        candidates = get_uncertain_lock_candidates(min_age_minutes=min_age)

        if not candidates:
            return {
                "skipped": False,
                "checked": 0,
                "confirmed": 0,
                "released": 0,
                "errors": 0,
            }

        by_attempt: dict[str, list[dict[str, Any]]] = {}
        for item in candidates:
            by_attempt.setdefault(str(item["attempt_id"]), []).append(item)

        client = _get_client()
        journals: dict[date, dict[tuple[str, int], str] | None] = {}

        def journal_for(day: date) -> dict[tuple[str, int], str] | None:
            """Читает журнал за дату один раз; None — проверять её нельзя."""
            if day in journals:
                return journals[day]

            try:
                records = client.appointments.get_records(str(day), str(day))
                if not isinstance(records, list | tuple):
                    raise RuntimeError("DiKidi returned an incomplete journal result")

                index: dict[tuple[str, int], str] = {}
                for record in records:
                    record_id = getattr(record, "id", None)
                    master_id = getattr(record, "master_id", None)
                    start_minute = _minutes_of(getattr(record, "time_start", None))

                    if record_id is None or not str(record_id).strip():
                        raise RuntimeError("DiKidi returned a record without an ID")
                    if master_id is None or start_minute is None:
                        raise RuntimeError("DiKidi returned a record without time or master")

                    index.setdefault((str(master_id), start_minute), str(record_id))
            except Exception as exc:
                log.warning(
                    "Не удалось прочитать журнал DiKidi за %s (%s)",
                    day,
                    type(exc).__name__,
                )
                journals[day] = None
            else:
                journals[day] = index

            return journals[day]

        for attempt_id, locks in by_attempt.items():
            checked += len(locks)

            indexes = [journal_for(lock["booking_date"]) for lock in locks]

            if any(index is None for index in indexes):
                errors += len(locks)
                continue

            matched = False

            for lock, index in zip(locks, indexes, strict=True):
                assert index is not None
                record_id = index.get((lock["master_id"], lock["start_minute"]))

                if record_id is None:
                    continue

                matched = True

                try:
                    if confirm_uncertain_lock(
                        lock["lock_id"],
                        attempt_id,
                        record_id,
                        lock["booking_date"],
                    ):
                        confirmed += 1
                except Exception as exc:
                    log.warning(
                        "Не удалось подтвердить блокировку по журналу (%s)",
                        type(exc).__name__,
                    )
                    errors += 1

            if matched:
                continue

            try:
                released += release_uncertain_locks(attempt_id)
            except Exception as exc:
                log.warning(
                    "Не удалось снять неподтверждённые блокировки (%s)",
                    type(exc).__name__,
                )
                errors += 1

        if confirmed or released:
            log.info(
                "Сверка журнала DiKidi: подтверждено блокировок %s, снято %s",
                confirmed,
                released,
            )

        return {
            "skipped": False,
            "checked": checked,
            "confirmed": confirmed,
            "released": released,
            "errors": errors,
        }

    finally:
        _uncertain_reconcile_lock.release()


def execute_booking(
    *,
    attempt_id: str,
    user_id: int | None,
    bookings: list[dict[str, Any]],
    client_name: str,
    client_phone: str,
    source: str,
) -> BookingOperationResult:
    """
    Полный цикл бронирования для сайта и других синхронных вызовов.

    Сначала регистрирует заявку в базе.
    Только после успешной регистрации обращается к DiKidi.
    Затем сохраняет результат в базе.
    """

    registration = register_booking(
        attempt_id=attempt_id,
        user_id=user_id,
        bookings=bookings,
        client_phone=client_phone,
        source=source,
    )

    if not registration.registered:
        return BookingOperationResult(
            duplicate=registration.duplicate,
            conflict=registration.conflict,
            registration_error=registration.registration_error,
            error_type=registration.error_type,
        )

    return execute_registered_booking(
        attempt_id=attempt_id,
        bookings=bookings,
        client_name=client_name,
        client_phone=client_phone,
    )


def list_escalations(limit: int = 20) -> list[dict[str, Any]]:
    """Заявки «требует проверки», о которых пора напомнить администратору."""
    min_age = _env_minutes("BOOKING_ESCALATION_MINUTES", 60)

    try:
        candidates = get_escalation_candidates(min_age_minutes=min_age, limit=limit)
    except Exception as exc:
        log.warning("Не удалось получить заявки для напоминания (%s)", type(exc).__name__)
        return []

    return [item for item in candidates if needs_escalation(item.get("results") or [])]


def mark_escalations(attempt_ids: list[str]) -> int:
    """Помечает заявки, о которых администратор уже получил напоминание."""
    try:
        return mark_escalated(attempt_ids)
    except Exception as exc:
        log.warning("Не удалось отметить напоминания (%s)", type(exc).__name__)
        return 0


def release_stale_booking_locks() -> dict[str, int]:
    """Снимает зависшие блокировки, не прерывая работу бота при ошибке."""
    try:
        return release_stale_locks()
    except Exception as exc:
        log.warning("Не удалось снять зависшие блокировки (%s)", type(exc).__name__)
        return {"released": 0, "attempts": 0}
