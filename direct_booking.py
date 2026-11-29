from __future__ import annotations

import json
import logging
import os
import secrets
import tempfile
import threading
from pathlib import Path
from typing import Any

import httpx

from dikidi.auth.flow import AuthFlow
from dikidi.core.config import (
    DEFAULT_USER_AGENT,
    NET_URL,
    QUERY_URL,
    DikidiConfig,
)
from dikidi.core.exceptions import DikidiAuthError
from dikidi.core.guards import guard_http_response
from dikidi.core.token_storage import TokenStorage
from dikidi.core.transport import DikidiTransport
from dikidi.appointments.parser import parse_reservation_response
from dikidi.appointments.service import AppointmentService

logger = logging.getLogger(__name__)


# SDK содержит журналы с телефоном, CSRF и фрагментами ответов.
for logger_name in (
    "DikidiAuth",
    "DikidiTokenStorage",
    "DikidiTransport",
    "DikidiAppointmentService",
    "dikidi.auth.flow",
    "dikidi.core.transport",
    "dikidi.core.token_storage",
):
    logging.getLogger(logger_name).disabled = True


class SecureTokenStorage(TokenStorage):
    """Защищённое хранилище cookies с атомарной записью."""

    def __init__(self, file_path: str | Path):
        super().__init__(file_path)
        self.file_path = Path(self.file_path).resolve()

    def save(
        self,
        cookies: httpx.Cookies,
        user_id: str | None = None,
    ) -> None:
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.file_path.parent, 0o700)

        cookies_list = [
            {
                "name": cookie.name,
                "value": cookie.value,
                "domain": cookie.domain,
                "path": cookie.path,
                "secure": cookie.secure,
                "expires": cookie.expires,
            }
            for cookie in cookies.jar
        ]

        data = {
            "user_id": user_id,
            "cookies": cookies_list,
        }

        fd, temp_path = tempfile.mkstemp(
            prefix=".dikidi_session_",
            suffix=".tmp",
            dir=self.file_path.parent,
        )

        try:
            os.fchmod(fd, 0o600)

            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump(data, file, ensure_ascii=False)
                file.flush()
                os.fsync(file.fileno())

            os.replace(temp_path, self.file_path)
            os.chmod(self.file_path, 0o600)

        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass

            try:
                os.unlink(temp_path)
            except OSError:
                pass

            raise

    def load(
        self,
        cookies: httpx.Cookies,
    ) -> tuple[bool, str | None]:
        if not self.file_path.exists():
            return False, None

        try:
            os.chmod(self.file_path, 0o600)

            with self.file_path.open("r", encoding="utf-8") as file:
                data = json.load(file)

            for item in data.get("cookies", []):
                cookies.set(
                    name=item["name"],
                    value=item["value"],
                    domain=item.get("domain", ".dikidi.net"),
                    path=item.get("path", "/"),
                )

            return True, data.get("user_id")

        except Exception:
            # Не выводим содержимое файла сессии.
            return False, None


class SafeDikidiTransport(DikidiTransport):
    """Транспорт без автоматического повтора запросов."""

    def __init__(self, config: DikidiConfig):
        # Не вызываем родительский __init__: он подключает обычный
        # TokenStorage до того, как можно заменить его защищённым.
        self.config = config
        self.storage = SecureTokenStorage(config.session_file)
        self.user_id: str | None = None

        self.session = httpx.Client(
            http2=True,
            timeout=config.timeout,
            headers={
                "User-Agent": DEFAULT_USER_AGENT,
                "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8",
                "Origin": NET_URL,
                "Referer": (
                    f"{NET_URL}/ru/owner/journal/"
                    f"?company={config.company_id}"
                ),
            },
        )

        self._init_session()

    def login(self) -> None:
        try:
            self.user_id = AuthFlow.login(
                client=self.session,
                phone=self.config.clean_phone,
                password=self.config.password,
                company_id=self.config.company_id,
            )
            self.storage.save(self.session.cookies, self.user_id)

        except Exception:
            raise DikidiAuthError(
                "Не удалось выполнить авторизацию в DiKidi."
            ) from None

    def is_session_alive(self) -> bool:
        try:
            response = self.session.get(
                f"{QUERY_URL}/timeline/count/",
                headers={
                    "Accept": "application/json, text/javascript, */*; q=0.01"
                },
            )
            return response.status_code == 200
        except Exception:
            return False

    def ensure_auth(self) -> None:
        has_session_cookie = any(
            cookie.name in ("session", "uac")
            for cookie in self.session.cookies.jar
        )

        if not has_session_cookie or not self.is_session_alive():
            self.login()

    def request(
        self,
        method: str,
        url: str,
        **kwargs: Any,
    ) -> httpx.Response:
        self.ensure_auth()

        # Один запрос — без автоматического повтора даже при 401/403.
        response = self.session.request(method, url, **kwargs)

        if "newrecord_record_save" in url:
            logger.info(
                "[DIKIDI_SAVE] HTTP status=%s content_type=%s response_bytes=%s",
                response.status_code,
                response.headers.get("content-type", ""),
                len(response.content),
            )

        guard_http_response(
            response,
            url=url,
            method=method,
        )

        return response


class SafeAppointmentService(AppointmentService):
    """Сервис записей с исправленной передачей списка услуг."""

    def reserve_time(
        self,
        master_id: str | int,
        service_ids: list[str | int],
        time_str: str,
        unique_key: str | None = None,
    ):
        if not service_ids:
            raise ValueError("Не указаны услуги для бронирования.")

        key = unique_key or str(secrets.randbelow(90000000) + 10000000)

        url = f"{NET_URL}/ajax/newrecord/time_reservation/"

        # Список пар сохраняет все повторяющиеся services_id[].
        params = [
            ("company_id", self.company_id),
            ("master_id", str(master_id)),
            ("time", time_str),
            ("action_source_id", "3"),
            ("is-from-journal", "1"),
            ("unique_key", key),
        ]

        params.extend(
            ("services_id[]", str(service_id))
            for service_id in service_ids
        )

        headers = self.transport.get_ajax_headers(
            f"/ru/owner/clients/?company={self.company_id}"
        )

        response = self.transport.request(
            "GET",
            url,
            headers=headers,
            params=params,
        )
        response.raise_for_status()

        payload = response.json()

        if not isinstance(payload, dict):
            raise RuntimeError("DiKidi вернул некорректный ответ резервирования.")

        raw_id = payload.get("record_id") or payload.get("id")

        if raw_id is None and isinstance(payload.get("data"), dict):
            raw_id = (
                payload["data"].get("record_id")
                or payload["data"].get("id")
            )

        if raw_id is None or not str(raw_id).strip() or str(raw_id).lower() == "none":
            raise RuntimeError("DiKidi не вернул действительный record_id.")

        from dikidi.appointments.schemas import ReservationResult

        return ReservationResult(
            record_id=str(raw_id),
            unique_key=key,
            raw_response=payload,
        )


class DirectBookingClient:
    """Отдельный клиент для прямого бронирования через DiKidi SDK."""

    def __init__(self):
        phone = os.getenv("DIKIDI_PHONE", "").strip()
        password = os.getenv("DIKIDI_PASSWORD", "").strip()

        company_id = (
            os.getenv("DIKIDI_COMPANY")
            or os.getenv("DIKIDI_COMPANY_ID")
            or "1330084"
        ).strip()

        if not phone or not password:
            raise RuntimeError(
                "Не заданы DIKIDI_PHONE и DIKIDI_PASSWORD."
            )

        if not company_id.isdigit():
            raise RuntimeError("Некорректный DIKIDI_COMPANY.")

        session_path = Path(
            os.getenv(
                "DIKIDI_SESSION_FILE",
                ".private/dikidi_session.json",
            )
        ).expanduser()

        if not session_path.is_absolute():
            session_path = Path.cwd() / session_path

        config = DikidiConfig(
            phone=phone,
            password=password,
            company_id=company_id,
            session_file=str(session_path),
            timeout=25.0,
        )

        self.transport = SafeDikidiTransport(config)
        self.appointments = SafeAppointmentService(self.transport)
        self.lock = threading.RLock()

    def close(self) -> None:
        self.transport.close()


def create_direct_booking_client() -> DirectBookingClient:
    """Создаёт клиента только по явному вызову."""
    return DirectBookingClient()



from dataclasses import dataclass
import re
import time
from datetime import datetime


@dataclass
class BookingResult:
    record_id: str
    master_id: str
    date: str
    time: str
    verified: bool
    message: str


def _normalize_booking_date(value: str) -> str:
    value = str(value).strip()

    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(value, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass

    return value


def _normalize_booking_phone(value: str | None) -> str:
    return re.sub(r"\D", "", value or "")


def _verify_saved_record(
    client: DirectBookingClient,
    record_id: str,
    master_id: str,
    date: str,
    time_str: str,
    client_name: str,
    client_phone: str,
) -> bool:
    expected_date = _normalize_booking_date(date)
    expected_time = time_str[:5]
    expected_phone = _normalize_booking_phone(client_phone)

    # Повторяются только безопасные запросы чтения журнала.
    for attempt in range(3):
        records = client.appointments.get_records(date, date)

        for record in records:
            if str(record.id) != str(record_id):
                continue

            if str(record.master_id) != str(master_id):
                continue

            if _normalize_booking_date(record.date) != expected_date:
                continue

            if str(record.time_start)[:5] != expected_time:
                continue

            actual_phone = _normalize_booking_phone(record.client_phone)
            actual_name = (record.client_name or "").strip().casefold()

            phone_matches = actual_phone == expected_phone
            name_matches = actual_name == client_name.strip().casefold()

            logger.info(
                "[DIKIDI_VERIFY] record_found name_present=%s phone_present=%s "
                "name_matches=%s phone_matches=%s",
                bool(actual_name),
                bool(actual_phone),
                name_matches,
                phone_matches,
            )

            if actual_phone and not phone_matches:
                continue

            if actual_name and not name_matches:
                continue

            return True

        if attempt < 2:
            time.sleep(1)

    return False


def book_one(
    client: DirectBookingClient,
    *,
    master_id: str,
    service_ids: list[str],
    date: str,
    time_value: str,
    client_name: str,
    client_phone: str,
    comment: str = "",
) -> BookingResult:
    """Создаёт одну запись и проверяет её наличие в журнале."""

    if not service_ids:
        raise ValueError("Не выбрана услуга.")

    if not master_id or not date or not time_value:
        raise ValueError("Не хватает данных для записи.")

    if len(client_name.strip()) < 3:
        raise ValueError("Проверьте имя клиента.")

    phone_digits = _normalize_booking_phone(client_phone)
    if len(phone_digits) not in (10, 11):
        raise ValueError("Проверьте номер телефона клиента.")

    try:
        date_obj = datetime.strptime(date, "%Y-%m-%d").date()
        time_obj = datetime.strptime(time_value[:5], "%H:%M").time()
    except ValueError:
        raise ValueError("Некорректная дата или время записи.") from None

    dikidi_time = f"{date_obj:%Y-%m-%d} {time_obj:%H:%M}:00"

    with client.lock:
        # Уникальный ключ создаётся один раз на попытку.
        unique_key = secrets.token_hex(16)

        reservation = client.appointments.reserve_time(
            master_id=master_id,
            service_ids=service_ids,
            time_str=dikidi_time,
            unique_key=unique_key,
        )

        record_id = str(reservation.record_id)

        if not record_id or record_id.lower() == "none":
            raise RuntimeError("Не удалось получить ID резервирования.")

        save_error = None

        try:
            save_response = client.appointments.save_appointment(
                record_id=record_id,
                unique_key=unique_key,
                client_name=client_name,
                client_phone=client_phone,
                comment=comment,
            )

            if isinstance(save_response, dict):
                logger.info(
                    "[DIKIDI_SAVE] response_keys=%s error_flag=%s message_present=%s",
                    sorted(str(key) for key in save_response.keys()),
                    save_response.get("error"),
                    bool(save_response.get("message")),
                )
            else:
                logger.info(
                    "[DIKIDI_SAVE] unexpected_response_type=%s",
                    type(save_response).__name__,
                )

        except Exception as exc:
            # Не выводим текст исключения: в нём могут быть данные запроса.
            logger.warning(
                "[DIKIDI_SAVE] request_failed exception_type=%s",
                type(exc).__name__,
            )
            # Ответ сохранения мог потеряться после фактического создания.
            # Сначала проверяем журнал, не повторяя POST.
            save_error = "Ответ DiKidi при сохранении не подтверждён."

        verified = _verify_saved_record(
            client,
            record_id,
            str(master_id),
            date,
            time_value,
            client_name,
            client_phone,
        )

        if not verified:
            if save_error:
                raise RuntimeError(
                    "Результат сохранения неоднозначен. "
                    "Запись не подтверждена журналом. "
                    "Повторять бронирование автоматически нельзя."
                )

            raise RuntimeError(
                "DiKidi принял запрос, но запись пока не найдена в журнале. "
                "Не повторяйте бронирование до ручной проверки."
            )

        return BookingResult(
            record_id=record_id,
            master_id=str(master_id),
            date=date,
            time=time_value[:5],
            verified=True,
            message="Запись найдена и проверена в журнале DiKidi.",
        )
