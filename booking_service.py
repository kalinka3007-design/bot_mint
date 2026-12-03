from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any

from booking_guard import (
    SlotConflictError,
    create_attempt,
    finish_attempt,
)
from direct_booking import book_one, create_direct_booking_client

log = logging.getLogger(__name__)

_client = None
_client_lock = threading.Lock()


@dataclass
class BookingRegistrationResult:
    """Результат регистрации заявки и блокировки времени в Neon."""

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
    Регистрирует заявку в Neon и блокирует выбранные интервалы.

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
        log.exception("Не удалось зарегистрировать заявку в Neon")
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
    Выполняет уже зарегистрированную в Neon заявку.

    Вызывает DiKidi, собирает результаты и сохраняет итоговый статус
    в защитном журнале Neon.

    Функция синхронная. Из асинхронного Telegram вызывается
    через asyncio.to_thread().
    """

    operation = BookingOperationResult(registered=True)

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
        result = item.result

        record_id = None
        if item.success and result is not None:
            record_id = getattr(result, "record_id", None) or getattr(result, "id", None)

        stored_results.append(
            {
                "master_id": str(booking["master_id"]),
                "master_name": str(booking.get("master_name", "")),
                "service_name": str(booking.get("service_name", "")),
                "date": str(booking["date"]),
                "time": str(booking["time"]),
                "success": item.success,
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
            "Не удалось сохранить результат бронирования в Neon: %s",
            attempt_id,
        )

    return operation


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

    Сначала регистрирует заявку в Neon.
    Только после успешной регистрации обращается к DiKidi.
    Затем сохраняет результат в Neon.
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
