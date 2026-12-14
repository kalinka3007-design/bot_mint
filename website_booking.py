"""Безопасная подготовка и обработка онлайн-записи MintGlow."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import time
import uuid
from datetime import date, datetime, timedelta
from itertools import combinations
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from booking_guard import get_active_locks
from content import BOOKING
from dikidi_client import DikidiClient

log = logging.getLogger(__name__)

TOKEN_LIFETIME_SECONDS = 300
STUDIO_TIMEZONE = ZoneInfo("Europe/Moscow")


class WebsiteBookingError(Exception):
    """Ошибка, которую можно безопасно показать посетителю сайта."""

    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _token_secret() -> bytes:
    secret = os.getenv("BOOKING_TOKEN_SECRET", "").strip()

    if len(secret) < 32:
        raise WebsiteBookingError(
            "Онлайн-запись временно недоступна. Попробуйте позже.",
            503,
        )

    return secret.encode("utf-8")


def _catalog_services() -> dict[str, dict[str, Any]]:
    """Строит разрешённый список услуг только из серверного каталога."""

    result: dict[str, dict[str, Any]] = {}
    company_id = os.getenv("DIKIDI_COMPANY_ID", "1330084")

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            virtual = node.get("virtual")

            if isinstance(virtual, str) and virtual in {
                "4hands_2h",
                "4hands_3h",
            }:
                result[virtual] = node

            url = node.get("url")
            if isinstance(url, str):
                match = re.fullmatch(
                    rf"https://dkd\.su/{re.escape(company_id)}/s/(\d+)",
                    url.strip(),
                )
                if match:
                    service_id = match.group(1)
                    result[f"slots_{service_id}"] = node

            for value in node.values():
                if isinstance(value, dict | list):
                    walk(value)

        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(BOOKING)
    return result


def _parse_date(value: Any) -> date:
    if not isinstance(value, str):
        raise WebsiteBookingError("Некорректная дата.")

    try:
        result = date.fromisoformat(value)
    except ValueError:
        raise WebsiteBookingError("Некорректная дата.") from None

    today = datetime.now(STUDIO_TIMEZONE).date()

    if result < today or result > today + timedelta(days=90):
        raise WebsiteBookingError("Выберите дату в пределах ближайших 90 дней.")

    return result


def _duration(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 1440:
        raise WebsiteBookingError(
            "Для этой услуги не удалось определить точную длительность.",
            503,
        )
    return value


def _normalize_russian_phone(value: str) -> str:
    """Нормализует российский телефон к формату +7XXXXXXXXXX."""
    digits = re.sub(r"\D", "", value or "")

    if len(digits) == 10:
        digits = "7" + digits
    elif len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]
    elif len(digits) == 11 and digits.startswith("7"):
        pass
    else:
        raise WebsiteBookingError("Укажите российский номер телефона.")

    return "+" + digits


def _normalize_time(value: Any) -> str | None:
    """Понимает HH:MM и дату со временем из ответа DiKidi."""

    if not isinstance(value, str):
        return None

    match = re.search(r"(?:^|[ T])(\d{2}):(\d{2})(?:$|[^\d])", value.strip())
    if not match:
        return None

    hour = int(match.group(1))
    minute = int(match.group(2))

    if hour > 23 or minute > 59:
        return None

    return f"{hour:02d}:{minute:02d}"


def _sign_payload(payload: dict[str, Any]) -> str:
    secret = _token_secret()
    raw = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")

    encoded = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    signature = hmac.new(
        secret,
        encoded.encode("ascii"),
        hashlib.sha256,
    ).digest()

    signature_text = base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")

    return f"{encoded}.{signature_text}"


def _validate_token_payload(
    payload: dict[str, Any],
    now: int,
) -> None:
    """Проверяет структуру и согласованность подписанного токена."""

    issued_at = payload.get("iat")
    expires_at = payload.get("exp")

    if (
        not isinstance(issued_at, int)
        or isinstance(issued_at, bool)
        or not isinstance(expires_at, int)
        or isinstance(expires_at, bool)
    ):
        raise ValueError("Invalid token timestamps")

    if (
        issued_at > now + 30
        or expires_at <= now
        or expires_at <= issued_at
        or expires_at - issued_at > TOKEN_LIFETIME_SECONDS
        or issued_at < now - TOKEN_LIFETIME_SECONDS
    ):
        raise ValueError("Invalid token lifetime")

    service_code = payload.get("service_code")
    catalog = _catalog_services()

    if not isinstance(service_code, str) or service_code not in catalog:
        raise ValueError("Unknown service")

    service = catalog[service_code]
    bookings = payload.get("bookings")

    expected_count = 2 if service_code.startswith("4hands_") else 1

    if not isinstance(bookings, list) or len(bookings) != expected_count:
        raise ValueError("Invalid booking count")

    if service_code.startswith("slots_"):
        expected_service_id = service_code.removeprefix("slots_")
        expected_duration = None
    elif service_code in {"4hands_2h", "4hands_3h"}:
        expected_service_id = str(service.get("base_service_id", ""))
        expected_duration = _duration(service.get("duration_minutes"))

        expected_virtual_duration = 120 if service_code == "4hands_2h" else 180
        if not expected_service_id or expected_duration != expected_virtual_duration:
            raise ValueError("Invalid four-hands service configuration")
    else:
        raise ValueError("Unsupported service")

    normalized = []

    for booking in bookings:
        if not isinstance(booking, dict):
            raise ValueError("Invalid booking")

        master_id = booking.get("master_id")
        master_name = booking.get("master_name")
        service_ids = booking.get("service_ids")
        service_name = booking.get("service_name")
        booking_date = booking.get("date")
        booking_time = booking.get("time")
        duration = booking.get("duration_minutes")

        if not isinstance(master_id, str) or not master_id.strip():
            raise ValueError("Invalid master")

        if not isinstance(master_name, str) or not master_name.strip():
            raise ValueError("Invalid master name")

        if not isinstance(service_name, str):
            raise ValueError("Invalid service name")

        if not isinstance(service_ids, list) or service_ids != [expected_service_id]:
            raise ValueError("Invalid service ID")

        if (
            not isinstance(booking_date, str)
            or not isinstance(booking_time, str)
            or not re.fullmatch(r"\d{2}:\d{2}", booking_time)
        ):
            raise ValueError("Invalid date or time")

        _parse_date(booking_date)

        hour, minute = map(int, booking_time.split(":"))
        if hour > 23 or minute > 59:
            raise ValueError("Invalid time")

        duration = _duration(duration)

        if expected_duration is not None and duration != expected_duration:
            raise ValueError("Invalid four-hands duration")

        normalized.append(
            {
                "master_id": master_id,
                "date": booking_date,
                "time": booking_time,
                "service_ids": service_ids,
                "duration_minutes": duration,
            }
        )

    if expected_count == 2:
        first, second = normalized

        if (
            first["master_id"] == second["master_id"]
            or first["date"] != second["date"]
            or first["time"] != second["time"]
            or first["service_ids"] != second["service_ids"]
            or first["duration_minutes"] != second["duration_minutes"]
        ):
            raise ValueError("Inconsistent four-hands bookings")


def _read_token(token: Any) -> dict[str, Any]:
    if not isinstance(token, str) or len(token) > 12000:
        raise WebsiteBookingError("Время устарело. Выберите слот заново.")

    try:
        encoded, supplied_signature = token.split(".", 1)

        expected_signature = (
            base64.urlsafe_b64encode(
                hmac.new(
                    _token_secret(),
                    encoded.encode("ascii"),
                    hashlib.sha256,
                ).digest()
            )
            .decode("ascii")
            .rstrip("=")
        )

        if not hmac.compare_digest(
            supplied_signature,
            expected_signature,
        ):
            raise ValueError("Invalid signature")

        padded = encoded + "=" * (-len(encoded) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))

        if not isinstance(payload, dict):
            raise ValueError("Invalid payload")

        _validate_token_payload(payload, int(time.time()))

        return payload

    except WebsiteBookingError:
        raise
    except Exception:
        raise WebsiteBookingError(
            "Время устарело или недействительно. Выберите слот заново."
        ) from None


async def _with_dikidi(callback):
    """Создаёт отдельный HTTP-клиент на один запрос и закрывает его."""

    company_id = os.getenv("DIKIDI_COMPANY_ID", "1330084")
    client = DikidiClient(company_id)

    try:
        return await callback(client)
    finally:
        await client.close()


def _run_dikidi(callback):
    try:
        return asyncio.run(_with_dikidi(callback))
    except WebsiteBookingError:
        raise
    except Exception:
        log.exception("Ошибка получения данных DiKidi для сайта")
        raise WebsiteBookingError(
            "Не удалось получить расписание. Попробуйте позже.",
            503,
        ) from None


def _overlaps_active_lock(
    master_id: str,
    booking_date: str,
    booking_time: str,
    duration_minutes: int,
) -> bool:
    start = int(booking_time[:2]) * 60 + int(booking_time[3:5])
    end = start + duration_minutes

    intervals = [(booking_date, start, min(end, 1440))]

    if end > 1440:
        next_day = (date.fromisoformat(booking_date) + timedelta(days=1)).isoformat()
        intervals.append((next_day, 0, end - 1440))

    for day, requested_start, requested_end in intervals:
        locks = get_active_locks(master_id, day)

        for lock in locks:
            if requested_start < lock["end_minute"] and requested_end > lock["start_minute"]:
                return True

    return False


def _make_slot(
    service_code: str,
    bookings: list[dict[str, Any]],
    label: str,
) -> dict[str, Any]:
    payload = {
        "service_code": service_code,
        "bookings": bookings,
        "iat": int(time.time()),
        "exp": int(time.time()) + TOKEN_LIFETIME_SECONDS,
    }

    return {
        "time": bookings[0]["time"],
        "label": label,
        "slot_token": _sign_payload(payload),
    }


def get_available_slots(
    service_code: str,
    target_date: str,
) -> dict[str, Any]:
    """Возвращает свободные слоты с подписанными токенами."""

    _token_secret()

    catalog = _catalog_services()
    service = catalog.get(service_code)

    if service is None:
        raise WebsiteBookingError("Услуга не найдена.")

    day = _parse_date(target_date)
    day_text = day.isoformat()

    if service_code.startswith("slots_"):
        service_id = service_code.removeprefix("slots_")

        async def load_regular(client):
            masters = await client.get_masters()
            slots = []

            for master_id, master_name in masters.items():
                services = await client.get_services(master_id)
                item = services.get(service_id)

                if not isinstance(item, dict):
                    continue

                duration = _duration(item.get("time"))

                dates = await client.get_dates([service_id], master_id, day, day)
                if day_text not in dates:
                    continue

                raw_times = await client.get_times(day_text, [service_id], master_id)

                for raw_time in raw_times:
                    slot_time = _normalize_time(raw_time)
                    if slot_time is None:
                        continue

                    if _overlaps_active_lock(master_id, day_text, slot_time, duration):
                        continue

                    booking = {
                        "master_id": str(master_id),
                        "master_name": str(master_name),
                        "service_ids": [service_id],
                        "service_name": str(service.get("name", "")),
                        "date": day_text,
                        "time": slot_time,
                        "duration_minutes": duration,
                    }

                    slots.append(
                        _make_slot(
                            service_code,
                            [booking],
                            str(master_name),
                        )
                    )

            return slots

        slots = _run_dikidi(load_regular)

    else:
        base_service_id = str(service.get("base_service_id", ""))
        expected_duration = _duration(service.get("duration_minutes"))

        if (service_code == "4hands_2h" and expected_duration != 120) or (
            service_code == "4hands_3h" and expected_duration != 180
        ):
            raise WebsiteBookingError(
                "Настройки услуги в четыре руки некорректны.",
                503,
            )

        async def load_four_hands(client):
            masters = await client.get_masters()
            eligible = []

            for master_id, master_name in masters.items():
                services = await client.get_services(master_id)
                item = services.get(base_service_id)

                if not isinstance(item, dict):
                    continue

                duration = _duration(item.get("time"))

                if duration != expected_duration:
                    continue

                dates = await client.get_dates([base_service_id], master_id, day, day)
                if day_text not in dates:
                    continue

                raw_times = await client.get_times(day_text, [base_service_id], master_id)

                times = {
                    normalized
                    for raw in raw_times
                    if (normalized := _normalize_time(raw)) is not None
                }

                eligible.append((str(master_id), str(master_name), duration, times))

            slots = []

            for first, second in combinations(eligible, 2):
                first_id, first_name, first_duration, first_times = first
                second_id, second_name, second_duration, second_times = second

                if first_duration != second_duration:
                    continue

                for slot_time in sorted(first_times & second_times):
                    if _overlaps_active_lock(first_id, day_text, slot_time, first_duration):
                        continue

                    if _overlaps_active_lock(second_id, day_text, slot_time, second_duration):
                        continue

                    bookings = []

                    for master_id, master_name in (
                        (first_id, first_name),
                        (second_id, second_name),
                    ):
                        bookings.append(
                            {
                                "master_id": master_id,
                                "master_name": master_name,
                                "service_ids": [base_service_id],
                                "service_name": str(service.get("name", "")),
                                "date": day_text,
                                "time": slot_time,
                                "duration_minutes": expected_duration,
                            }
                        )

                    slots.append(
                        _make_slot(
                            service_code,
                            bookings,
                            f"{first_name} + {second_name}",
                        )
                    )

            return slots

        slots = _run_dikidi(load_four_hands)

    slots.sort(key=lambda item: (item["time"], item["label"]))

    return {
        "ok": True,
        "date": day_text,
        "slots": slots,
    }


def _recheck_bookings(bookings: list[dict[str, Any]]) -> bool:
    """Повторно проверяет расписание и блокировки непосредственно перед записью."""

    async def check(client):
        masters = await client.get_masters()

        for booking in bookings:
            master_id = str(booking["master_id"])
            service_ids = booking["service_ids"]
            day = date.fromisoformat(booking["date"])
            slot_time = booking["time"]
            duration = _duration(booking.get("duration_minutes"))

            if master_id not in masters:
                return False

            services = await client.get_services(master_id)

            for service_id in service_ids:
                item = services.get(str(service_id))
                if not isinstance(item, dict):
                    return False

                if _duration(item.get("time")) != duration:
                    return False

            dates = await client.get_dates(service_ids, master_id, day, day)
            if day.isoformat() not in dates:
                return False

            times = await client.get_times(day.isoformat(), service_ids, master_id)
            normalized_times = {
                normalized for raw in times if (normalized := _normalize_time(raw)) is not None
            }

            if slot_time not in normalized_times:
                return False

        return True

    if not _run_dikidi(check):
        return False

    for booking in bookings:
        if _overlaps_active_lock(
            str(booking["master_id"]),
            booking["date"],
            booking["time"],
            _duration(booking.get("duration_minutes")),
        ):
            return False

    return True


def _notify_website_booking_admin(
    bookings: list[dict[str, Any]],
    client_name: str,
    client_phone: str,
    requires_review: bool = False,
) -> None:
    """Отправляет администратору уведомление о записи с сайта."""

    token = os.getenv("TELEGRAM_TOKEN", "").strip()
    admin_chat_id = os.getenv("ADMIN_CHAT_ID", "").strip()

    if not token or not admin_chat_id:
        log.error("Уведомление с сайта не отправлено: отсутствуют настройки Telegram.")
        return

    if requires_review:
        lines = [
            "⚠️ ЗАЯВКА С САЙТА — ТРЕБУЕТ ПРОВЕРКИ В DIKIDI",
            "",
            "Результат записи не удалось полностью подтвердить.",
            "Проверьте наличие записи в DiKidi.",
            "Не создавайте повторную запись до проверки.",
            "",
            f"👤 Клиент: {client_name}",
            f"📞 Телефон: {client_phone}",
            "",
        ]
    else:
        lines = [
            "🌐 НОВАЯ ЗАПИСЬ С САЙТА MINTGLOW",
            "",
            f"👤 Клиент: {client_name}",
            f"📞 Телефон: {client_phone}",
            "",
        ]

    for index, booking in enumerate(bookings, start=1):
        if len(bookings) > 1:
            lines.append(f"Запись {index}:")

        try:
            formatted_date = datetime.strptime(str(booking.get("date", "")), "%Y-%m-%d").strftime(
                "%d.%m.%Y"
            )
        except ValueError:
            formatted_date = str(booking.get("date", "не указана"))

        lines.extend(
            [
                f"💆 Услуга: {booking.get('service_name', booking.get('service', 'не указана'))}",
                f"👩‍💼 Мастер: {booking.get('master_name', booking.get('master', 'не указан'))}",
                f"📅 Дата: {formatted_date}",
                f"🕒 Время: {booking.get('time', 'не указано')}",
                "",
            ]
        )

    try:
        response = httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": admin_chat_id, "text": "\n".join(lines).strip()},
            timeout=8.0,
        )
        response.raise_for_status()

        if not response.json().get("ok"):
            raise RuntimeError("Telegram API не подтвердил отправку")

        log.info("Уведомление о записи с сайта отправлено администратору")

    except Exception as exc:
        # Текст httpx-ошибки содержит URL с токеном бота, поэтому
        # логируем только тип исключения.
        log.warning(
            "Не удалось отправить уведомление о записи с сайта (%s)",
            type(exc).__name__,
        )


def submit_website_booking(
    *,
    slot_token: str,
    attempt_id: str,
    client_name: str,
    client_phone: str,
    consent: bool,
) -> dict[str, Any]:
    """Проверяет токен, заново проверяет слот и передаёт заявку общему сервису."""

    from booking_service import execute_booking

    payload = _read_token(slot_token)
    bookings = payload["bookings"]
    service_code = payload.get("service_code")

    if service_code not in _catalog_services():
        raise WebsiteBookingError("Услуга больше недоступна.")

    try:
        parsed_attempt_id = uuid.UUID(attempt_id)
        if str(parsed_attempt_id) != attempt_id.lower():
            raise ValueError("Non-canonical UUID")
    except (ValueError, TypeError, AttributeError):
        raise WebsiteBookingError("Некорректный номер заявки.") from None

    if not isinstance(client_name, str):
        raise WebsiteBookingError("Укажите ваше имя.")

    client_name = " ".join(client_name.split())
    if (
        not 2 <= len(client_name) <= 80
        or re.fullmatch(
            r"[^\W\d_]+(?:[ '-][^\W\d_]+)*",
            client_name,
            flags=re.UNICODE,
        )
        is None
    ):
        raise WebsiteBookingError(
            "Укажите имя от 2 до 80 символов: только буквы, пробелы, дефис или апостроф."
        )

    if not isinstance(client_phone, str):
        raise WebsiteBookingError("Укажите номер телефона.")

    client_phone = _normalize_russian_phone(client_phone)

    if consent is not True:
        raise WebsiteBookingError("Для записи необходимо согласие на обработку данных.")

    # Не принимаем произвольные поля бронирования от браузера:
    # bookings поступают только из проверенного подписанного токена.
    if not _recheck_bookings(bookings):
        raise WebsiteBookingError(
            "Это время уже недоступно. Пожалуйста, выберите другой слот.",
            409,
        )

    operation = execute_booking(
        attempt_id=attempt_id,
        user_id=None,
        bookings=bookings,
        client_name=client_name,
        client_phone=client_phone,
        source="website",
    )

    is_confirmed = (
        operation.registered
        and operation.final_status == "confirmed"
        and operation.journal_saved
        and operation.total > 0
        and operation.success_count == operation.total
    )

    # Уведомляем администратора о каждой зарегистрированной заявке.
    # Если результат сомнительный — отправляем предупреждение для проверки.
    if operation.registered:
        _notify_website_booking_admin(
            bookings=bookings,
            client_name=client_name,
            client_phone=client_phone,
            requires_review=not is_confirmed,
        )

    if is_confirmed:
        return {
            "ok": True,
            "status": "confirmed",
            "message": "Запись создана!",
        }

    if operation.conflict:
        raise WebsiteBookingError(
            "Это время только что заняли. Выберите другой слот.",
            409,
        )

    if operation.duplicate:
        raise WebsiteBookingError(
            "Эта заявка уже обрабатывается. Не отправляйте её повторно.",
            409,
        )

    if operation.registration_error:
        raise WebsiteBookingError(
            "Не удалось безопасно зарегистрировать заявку. Попробуйте позже.",
            503,
        )

    if operation.registered:
        return {
            "ok": False,
            "status": "uncertain",
            "message": (
                "Заявка передана на проверку администратору. "
                "Пожалуйста, не отправляйте её повторно."
            ),
        }

    raise WebsiteBookingError(
        "Не удалось оформить запись. Попробуйте позже.",
        503,
    )
