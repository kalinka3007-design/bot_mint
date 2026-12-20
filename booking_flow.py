"""Логика оформления записи: разбор контактов, проверки длительности,
тексты результата и сводка для администратора.

Модуль не обращается ни к Telegram, ни к DiKidi — только чистые функции,
которые можно проверить тестом.
"""

from __future__ import annotations

import re
from datetime import date, timedelta, timezone

from slot_logic import _plural_bookings

MAX_SERVICE_DURATION_MINUTES = 1440
MIN_SERVICE_DURATION_MINUTES = 1

# Москва: администратор сравнивает время напоминания с журналом DiKidi.
_MSK = timezone(timedelta(hours=3))


def parse_booking_contact_message(value: str) -> tuple[str | None, str | None]:
    """Извлекает имя и российский телефон из сообщения в любом порядке."""
    digits = re.sub(r"\D", "", value or "")
    phone = None

    if len(digits) == 10:
        phone = "+7" + digits
    elif len(digits) == 11 and digits.startswith("8"):
        phone = "+7" + digits[1:]
    elif len(digits) == 11 and digits.startswith("7"):
        phone = "+" + digits

    name_candidate = re.sub(r"\d", "", value or "")
    name_candidate = re.sub(r"[+().,\-/]+", " ", name_candidate)
    name_candidate = " ".join(name_candidate.split()).strip()

    valid_name = (
        2 <= len(name_candidate) <= 80
        and re.fullmatch(
            r"[^\W\d_]+(?:[ '-][^\W\d_]+)*",
            name_candidate,
            flags=re.UNICODE,
        )
        is not None
    )
    return (name_candidate if valid_name else None), phone


# ==============================================
# ДЛИТЕЛЬНОСТЬ УСЛУГИ
# ==============================================


class DurationError(ValueError):
    """DiKidi вернул непригодную длительность услуги."""


def service_duration_minutes(service, *, service_id, master_id) -> int:
    """Проверяет длительность услуги из каталога DiKidi."""
    if not isinstance(service, dict):
        raise DurationError(f"Услуга {service_id} не найдена в каталоге мастера {master_id}")

    duration = service.get("time")

    if (
        isinstance(duration, bool)
        or not isinstance(duration, int)
        or duration < MIN_SERVICE_DURATION_MINUTES
        or duration > MAX_SERVICE_DURATION_MINUTES
    ):
        raise DurationError(
            f"DiKidi вернул некорректную длительность услуги {service_id}: {duration!r}"
        )

    return duration


def matching_duration(duration_a: int, duration_b: int) -> int:
    """Длительность для записи в 4 руки: у обоих мастеров она должна совпадать."""
    if duration_a != duration_b:
        raise DurationError(
            f"Длительность услуги у двух мастеров различается: {duration_a} и {duration_b} минут"
        )
    return duration_a


# ==============================================
# ДАННЫЕ ЗАПИСИ
# ==============================================


def build_booking(
    *,
    master_id: str,
    master_name: str,
    service_ids: list[str],
    service_name: str,
    date_str: str,
    time_str: str,
    duration_minutes: int,
) -> dict:
    return {
        "master_id": master_id,
        "master_name": master_name,
        "service_ids": service_ids,
        "service_name": service_name,
        "date": date_str,
        "time": time_str,
        "duration_minutes": duration_minutes,
    }


def build_four_hands_bookings(
    option: dict,
    *,
    service_ids: list[str],
    service_name: str,
    duration_minutes: int,
) -> list[dict]:
    """Две записи на одно время — по одной на каждого мастера."""
    return [
        build_booking(
            master_id=option["mid_a"],
            master_name=option["name_a"],
            service_ids=list(service_ids),
            service_name=service_name,
            date_str=option["date"],
            time_str=option["time"],
            duration_minutes=duration_minutes,
        ),
        build_booking(
            master_id=option["mid_b"],
            master_name=option["name_b"],
            service_ids=list(service_ids),
            service_name=service_name,
            date_str=option["date"],
            time_str=option["time"],
            duration_minutes=duration_minutes,
        ),
    ]


def is_four_hands_booking(booking_kind: str, total: int) -> bool:
    return booking_kind == "4hands" and total == 2


# ==============================================
# РЕЗУЛЬТАТ ЗАПИСИ
# ==============================================


def booking_results(operation) -> list[tuple[dict, bool, object]]:
    return [(item.booking, item.success, item.result) for item in operation.items]


def is_full_success(operation) -> bool:
    """Все записи подтверждены и итог сохранён в защитный журнал."""
    return (
        operation.total > 0
        and operation.success_count == operation.total
        and operation.journal_saved
    )


def registration_failure_message(registration) -> str | None:
    """Текст для клиента, если блокировка времени не удалась. None — всё хорошо."""
    if registration.registered:
        return None
    if registration.conflict:
        return (
            "⚠️ К сожалению, это время уже занято. "
            "Вернитесь к выбору времени и выберите другой вариант."
        )
    if registration.duplicate:
        return (
            "⚠️ Эта операция уже была отправлена или обрабатывается. "
            "Повторный запрос не отправлен. Пожалуйста, обратитесь "
            "к администратору для проверки записи."
        )
    return (
        "⚠️ Не удалось безопасно начать оформление записи. "
        "Запрос в DiKidi не отправлялся. Попробуйте позже."
    )


def _booking_line(booking: dict, mark: str = "") -> str:
    day = date.fromisoformat(booking["date"]).strftime("%d.%m.%Y")
    line = f"{booking['service_name']} — {booking['master_name']}, {day} в {booking['time']}"
    return f"{mark} {line}" if mark else line


def outcome_message(operation, phone: str) -> str:
    """Итог записи для клиента."""
    results = booking_results(operation)
    ok_count = operation.success_count
    total = operation.total

    if is_full_success(operation):
        lines = [
            f"✅ Готово! Запись подтверждена в DiKidi "
            f"({ok_count} {_plural_bookings(ok_count)}):\n"
        ]
        for booking, _, _ in results:
            lines.append(f"• {_booking_line(booking)}")
        lines.append(f"\n📞 {phone}")
        return "\n".join(lines)

    if not operation.journal_saved:
        return (
            "⚠️ DiKidi обработал запрос, но не удалось сохранить итог "
            "в защитный журнал. Запись могла быть создана. "
            "Не отправляйте повторную заявку — администратор должен "
            "проверить её вручную."
        )

    if ok_count > 0:
        lines = [f"⚠️ Подтверждена только часть записи: {ok_count} из {total}.\n"]
        for booking, ok, _ in results:
            lines.append(_booking_line(booking, "✅" if ok else "❌"))
        lines.append(
            "\nНе создавайте повторную запись самостоятельно. "
            "Напишите администратору — он проверит ситуацию и поможет."
        )
        return "\n".join(lines)

    lines = ["⚠️ Не удалось подтвердить запись в DiKidi.\n"]
    for booking, _, _ in results:
        lines.append(f"❌ {booking['master_name']} — {booking['service_name']}")
    lines.append(
        "\nПожалуйста, напишите администратору. "
        "Перед повторной попыткой нужно проверить журнал записей."
    )
    return "\n".join(lines)


def needs_escalation(results: list[dict]) -> bool:
    """Нужно ли напоминать администратору о заявке.

    Отказ DiKidi — это не потерянная запись: клиент уже получил ответ, а время
    не заблокировано. Напоминание нужно там, где итог неизвестен: ошибка сети
    или несохранённый журнал.
    """
    if not results:
        return True
    return any(not item.get("rejected") for item in results)


def _escalation_lines(attempt: dict) -> list[str]:
    """Строки «дата в время — мастер, услуга» по сохранённым результатам."""
    results = attempt.get("results") or []
    bookings = (attempt.get("payload") or {}).get("bookings") or []

    lines: list[str] = []

    for item in results:
        if not isinstance(item, dict):
            continue
        day = str(item.get("date", ""))
        time_text = str(item.get("time", ""))[:5]
        try:
            day_text = date.fromisoformat(day).strftime("%d.%m.%Y")
        except ValueError:
            day_text = day
        master = str(item.get("master_name") or "")
        service = str(item.get("service_name") or "")
        mark = "✅" if item.get("success") else "❌"
        lines.append(f"{mark} {day_text} в {time_text} — {master}, {service}")

    if lines:
        return lines

    # Журнал не сохранился: восстанавливаем хотя бы дату и время из заявки.
    for item in bookings:
        if not isinstance(item, dict):
            continue
        day = str(item.get("date", ""))
        time_text = str(item.get("time", ""))[:5]
        try:
            day_text = date.fromisoformat(day).strftime("%d.%m.%Y")
        except ValueError:
            day_text = day
        lines.append(f"• {day_text} в {time_text}")

    return lines


def escalation_message(attempt: dict) -> str:
    """Напоминание администратору о заявке, которая так и не проверена."""
    attempt_id = str(attempt.get("attempt_id", ""))
    user_id = attempt.get("user_id")
    finished_at = attempt.get("finished_at")

    when = ""
    if finished_at is not None:
        try:
            when = finished_at.astimezone(_MSK).strftime("%d.%m в %H:%M")
        except (AttributeError, ValueError, OverflowError):
            when = ""

    lines = [
        "🔔 НАПОМИНАНИЕ: запись так и не проверена",
        "",
        "Первое уведомление осталось без ответа, а заявка всё ещё "
        "«требует проверки». Проверьте журнал DiKidi на эту дату:",
        "• если запись создалась — оставьте её и отметьте уведомление;",
        "• если записи нет — запишите клиента заново и напишите ему.",
        "",
        f"ID операции: {attempt_id}" + (f" (с {when} МСК)" if when else ""),
        f"👤 Telegram ID: {user_id if user_id is not None else '—'}",
    ]

    records = _escalation_lines(attempt)
    if records:
        lines.append("")
        lines.extend(records)
    else:
        lines.extend(["", "Деталей в журнале нет: результат не сохранился."])

    return "\n".join(lines)


def outcome_status(operation) -> str:
    if not operation.journal_saved:
        return "ТРЕБУЕТ ПРОВЕРКИ: НЕ СОХРАНЁН РЕЗУЛЬТАТ В NEON"
    if operation.success_count == operation.total:
        return "УСПЕШНО"
    if operation.success_count > 0:
        return f"ЧАСТИЧНО: {operation.success_count}/{operation.total}"
    return "НЕ ПОДТВЕРЖДЕНА"


def _record_id(result) -> object:
    return getattr(result, "record_id", None) or getattr(result, "id", None)


def admin_summary(
    *,
    attempt_id: str,
    name: str,
    phone: str,
    username: str,
    user_id: int,
    operation,
) -> str:
    """Сводка для администратора по результату прямой записи."""
    lines = [
        f"📋 Прямая запись DiKidi: {outcome_status(operation)}",
        f"ID операции: {attempt_id}",
        f"👤 Клиент: {name}",
        f"📱 Телефон: {phone}",
        f"Telegram: {username}",
        f"Telegram ID: {user_id}",
        "",
    ]

    for booking, ok, result in booking_results(operation):
        line = _booking_line(booking, "✅" if ok else "❌")
        record_id = _record_id(result) if ok else None
        if record_id:
            line += f" (ID: {record_id})"
        lines.append(line)

    return "\n".join(lines)
