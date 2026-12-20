from __future__ import annotations

import json
import logging
import os
import re
import secrets
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
from dikidi.appointments.parser import parse_records
from dikidi.appointments.service import AppointmentService
from dikidi.auth.flow import AuthFlow
from dikidi.clients.parser import parse_client_form_data
from dikidi.clients.schemas import ClientCreate
from dikidi.clients.service import ClientService
from dikidi.core.config import (
    DEFAULT_USER_AGENT,
    NET_URL,
    QUERY_URL,
    DikidiConfig,
)
from dikidi.core.exceptions import DikidiAPIError, DikidiAuthError
from dikidi.core.guards import guard_http_response
from dikidi.core.token_storage import TokenStorage
from dikidi.core.transport import DikidiTransport

from booking_guard import lock_client_phone

logger = logging.getLogger(__name__)


# SDK содержит журналы с телефоном, CSRF и фрагментами ответов.
for logger_name in (
    "DikidiAuth",
    "DikidiTokenStorage",
    "DikidiTransport",
    "DikidiAppointmentService",
    "DikidiClientService",
    "dikidi.auth.flow",
    "dikidi.core.transport",
    "dikidi.core.token_storage",
):
    logging.getLogger(logger_name).disabled = True


class SecureTokenStorage(TokenStorage):
    """Защищённое хранилище cookies с атомарной записью."""

    def __init__(self, file_path: str | Path):
        super().__init__(file_path)
        self.file_path: Path = Path(file_path).resolve()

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
                "Referer": (f"{NET_URL}/ru/owner/journal/?company={config.company_id}"),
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
            raise DikidiAuthError("Не удалось выполнить авторизацию в DiKidi.") from None

    def is_session_alive(self) -> bool:
        try:
            response = self.session.get(
                f"{QUERY_URL}/timeline/count/",
                headers={"Accept": "application/json, text/javascript, */*; q=0.01"},
            )
            return response.status_code == 200
        except Exception:
            return False

    def ensure_auth(self) -> None:
        has_session_cookie = any(
            cookie.name in ("session", "uac") for cookie in self.session.cookies.jar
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


def _parse_booking_records(payload: dict[str, Any]):
    """
    Подготавливает ответ журнала для SDK-парсера.

    Поддерживает client_id в info.client_id, info.client.id,
    record.client_id и record.client.id.
    """
    if not isinstance(payload, dict):
        raise RuntimeError("DiKidi вернул некорректный журнал записей.")

    journal_data = None
    for root_key in ("masters", "master"):
        root = payload.get(root_key)
        if (
            isinstance(root, dict)
            and isinstance(root.get("records"), dict)
            and isinstance(root["records"].get("data"), dict)
        ):
            journal_data = root["records"]["data"]
            break

    if journal_data is None:
        raise RuntimeError("DiKidi вернул неполный журнал записей.")

    for master_dates in journal_data.values():
        if not isinstance(master_dates, dict):
            raise RuntimeError("DiKidi вернул неполную структуру журнала.")
        for appointments in master_dates.values():
            if not isinstance(appointments, dict):
                raise RuntimeError("DiKidi вернул неполную структуру журнала.")
            for record in appointments.values():
                if not isinstance(record, dict) or not record.get("id"):
                    raise RuntimeError("DiKidi вернул неполную запись журнала.")

    for root_key in ("masters", "master"):
        root = payload.get(root_key)
        if not isinstance(root, dict):
            continue

        records_section = root.get("records")
        if not isinstance(records_section, dict):
            continue

        records_data = records_section.get("data")
        if not isinstance(records_data, dict):
            continue

        for dates in records_data.values():
            if not isinstance(dates, dict):
                continue

            for appointments in dates.values():
                if not isinstance(appointments, dict):
                    continue

                for record in appointments.values():
                    if not isinstance(record, dict):
                        continue

                    info = record.get("info")
                    info = info if isinstance(info, dict) else {}

                    info_client = info.get("client")
                    info_client = info_client if isinstance(info_client, dict) else {}

                    record_client = record.get("client")
                    record_client = record_client if isinstance(record_client, dict) else {}

                    # Не заменяем ID, уже найденный внутри info.
                    existing_id = info.get("client_id") or info_client.get("id")

                    if existing_id:
                        continue

                    fallback_id = record.get("client_id") or record_client.get("id")

                    if fallback_id:
                        updated_info = dict(info)
                        updated_info["client_id"] = str(fallback_id)
                        record["info"] = updated_info

    return parse_records(payload)


class SafeAppointmentService(AppointmentService):
    """Сервис записей с безопасной обработкой client_id."""

    def get_records(self, date_from: str, date_to: str):
        """Получает журнал и сохраняет client_id из всех известных полей."""
        url = f"{NET_URL}/ru/owner/ajax/journal/api/?company={self.company_id}"
        headers = self.transport.get_ajax_headers(f"/ru/owner/journal/?company={self.company_id}")
        data = {
            "request[get][]": [
                "masters.info",
                "masters.records",
                "masters.schedules",
            ],
            "request[options][masters][records][0][date_from]": date_from,
            "request[options][masters][records][0][date_to]": date_to,
            "request[options][masters][schedules][0][date_from]": date_from,
            "request[options][masters][schedules][0][date_to]": date_to,
        }

        response = self.transport.request(
            "POST",
            url,
            headers=headers,
            data=data,
        )
        response.raise_for_status()

        return _parse_booking_records(response.json())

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

        params.extend(("services_id[]", str(service_id)) for service_id in service_ids)

        headers = self.transport.get_ajax_headers(f"/ru/owner/clients/?company={self.company_id}")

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
            raw_id = payload["data"].get("record_id") or payload["data"].get("id")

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
            os.getenv("DIKIDI_COMPANY") or os.getenv("DIKIDI_COMPANY_ID") or "1330084"
        ).strip()

        if not phone or not password:
            raise RuntimeError("Не заданы DIKIDI_PHONE и DIKIDI_PASSWORD.")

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

        # Клиенты и записи используют одну авторизованную сессию.
        self.clients = ClientService(self.transport)

        self.lock = threading.RLock()

    def close(self) -> None:
        self.transport.close()


def create_direct_booking_client() -> DirectBookingClient:
    """Создаёт клиента только по явному вызову."""
    return DirectBookingClient()


@dataclass
class BookingResult:
    record_id: str
    master_id: str
    date: str
    time: str
    verified: bool
    message: str


class BookingRejectedError(RuntimeError):
    """DiKidi отклонил запись до сохранения: в журнале её точно нет."""


def _normalize_booking_date(value: str) -> str:
    value = str(value).strip()

    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(value, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass

    return value


def _normalize_booking_phone(value: str | None) -> str:
    """Приводит российский номер к единому виду: 7XXXXXXXXXX."""

    digits = re.sub(r"\D", "", value or "")

    if len(digits) == 10:
        return "7" + digits

    if len(digits) == 11 and digits.startswith("8"):
        return "7" + digits[1:]

    if len(digits) == 11 and not digits.startswith("7"):
        return ""

    return digits


def _normalize_booking_time(value: Any) -> str | None:
    """Приводит время к виду HH:MM независимо от формата источника."""
    found = re.findall(r"\d{1,2}:\d{2}", str(value or ""))

    if not found:
        return None

    hour_text, minute_text = found[-1].split(":")
    hour = int(hour_text)
    minute = int(minute_text)

    if hour > 23 or minute > 59:
        return None

    return f"{hour:02d}:{minute:02d}"


def _find_existing_client(
    client: DirectBookingClient,
    phone: str,
) -> Any | None:
    """
    Ищет клиента по точному номеру телефона.

    Если SDK не вернул телефон в списке клиентов,
    проверяет полную HTML-карточку DiKidi.
    """

    expected_phone = _normalize_booking_phone(phone)

    if len(expected_phone) != 11:
        raise ValueError("Некорректный номер телефона клиента.")

    search_query = expected_phone[-10:]

    found_clients = client.clients.search(
        query=search_query,
        limit=100,
    )

    matches: dict[str, Any] = {}

    for candidate in found_clients:
        candidate_id = str(getattr(candidate, "id", "") or "").strip()

        if not candidate_id or candidate_id == "0":
            continue

        candidate_phone = _normalize_booking_phone(getattr(candidate, "phone", ""))

        if candidate_phone == expected_phone:
            matches[candidate_id] = candidate
            continue

        if candidate_phone:
            continue

        # В списке DiKidi телефон может отсутствовать.
        # Проверяем полную карточку клиента.
        try:
            card = client.clients.get_card(candidate_id)
        except Exception as exc:
            logger.warning(
                "[DIKIDI_CLIENT] full_card_lookup_failed client_id=%s error_type=%s",
                candidate_id,
                type(exc).__name__,
            )
            raise RuntimeError(
                "Не удалось проверить полную карточку клиента DiKidi. "
                "Создание новой карточки остановлено во избежание дубликата."
            ) from None

        html_sources: list[str] = []
        pending_values = [card]

        while pending_values:
            value = pending_values.pop()

            if isinstance(value, dict):
                for key, item in value.items():
                    if (
                        str(key).lower() in {"html", "dialog"}
                        and isinstance(item, str)
                        and "<" in item
                    ):
                        if item not in html_sources:
                            html_sources.append(item)
                    else:
                        pending_values.append(item)

            elif isinstance(value, list):
                pending_values.extend(value)

        if not html_sources:
            logger.warning(
                "[DIKIDI_CLIENT] full_card_html_missing client_id=%s",
                candidate_id,
            )
            raise RuntimeError(
                "Не удалось проверить телефон в полной карточке DiKidi. "
                "Создание новой карточки остановлено во избежание дубликата."
            )

        parsed_phone = ""

        try:
            for html in html_sources:
                form_data = parse_client_form_data(html)
                parsed_phone = _normalize_booking_phone(form_data.get("number", ""))

                if parsed_phone:
                    break
        except Exception as exc:
            logger.warning(
                "[DIKIDI_CLIENT] full_card_parse_failed client_id=%s error_type=%s",
                candidate_id,
                type(exc).__name__,
            )
            raise RuntimeError(
                "Не удалось прочитать телефон из карточки DiKidi. "
                "Создание новой карточки остановлено."
            ) from None

        if not parsed_phone:
            logger.warning(
                "[DIKIDI_CLIENT] full_card_phone_missing client_id=%s",
                candidate_id,
            )
            raise RuntimeError(
                "В найденной карточке не удалось проверить телефон. "
                "Создание новой карточки остановлено во избежание дубликата."
            )

        if parsed_phone == expected_phone:
            # В списке клиентов телефона не было: подставляем номер,
            # подтверждённый полной карточкой, иначе сохранение записи
            # остановится на проверке данных клиента.
            matches[candidate_id] = SimpleNamespace(
                id=candidate_id,
                name=getattr(candidate, "name", "") or "",
                phone="+" + parsed_phone,
            )

    if len(matches) > 1:
        logger.warning(
            "[DIKIDI_CLIENT] ambiguous_phone_matches count=%s",
            len(matches),
        )
        raise RuntimeError(
            "В DiKidi найдено несколько карточек с этим номером. Нужна проверка администратором."
        )

    if not matches:
        return None

    matched = next(iter(matches.values()))
    matched_name = str(getattr(matched, "name", "") or "").strip()

    if not matched_name:
        raise RuntimeError("У найденной карточки DiKidi отсутствует имя клиента.")

    logger.info(
        "[DIKIDI_CLIENT] existing_client_found client_id=%s",
        str(matched.id),
    )

    return matched


def _create_and_confirm_client(
    client: DirectBookingClient,
    client_name: str,
    client_phone: str,
) -> Any:
    """
    Создаёт новую карточку один раз и подтверждает её поиском.

    POST создания автоматически не повторяется.
    """

    clean_name = client_name.strip()

    if len(clean_name) < 2:
        raise ValueError("Проверьте имя клиента.")

    logger.info("[DIKIDI_CLIENT] creating_new_client")

    try:
        client.clients.create(
            ClientCreate(
                name=clean_name,
                phone=client_phone,
            )
        )
    except DikidiAPIError as exc:
        # Сообщение DiKidi может содержать персональные данные.
        safe_message = str(exc)

        if clean_name:
            safe_message = re.sub(
                re.escape(clean_name),
                "[имя скрыто]",
                safe_message,
                flags=re.IGNORECASE,
            )

        phone_digits = re.sub(r"\D", "", client_phone or "")
        if phone_digits:
            safe_message = re.sub(
                re.escape(phone_digits),
                "[телефон скрыт]",
                safe_message,
            )

        safe_message = re.sub(
            r"(?<!\d)\+?\d[\d\s().-]{7,}\d(?!\d)",
            "[телефон скрыт]",
            safe_message,
        )
        safe_message = re.sub(
            r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}",
            "[email скрыт]",
            safe_message,
        )

        logger.warning(
            "[DIKIDI_CLIENT] creation_rejected reason=%s",
            safe_message[:300],
        )
        raise

    # После создания выполняются только безопасные запросы чтения.
    # Повторно отправлять запрос создания нельзя.
    for attempt in range(3):
        matched = _find_existing_client(
            client,
            client_phone,
        )

        if matched is not None:
            logger.info(
                "[DIKIDI_CLIENT] new_client_confirmed client_id=%s",
                str(matched.id),
            )
            return matched

        if attempt < 2:
            time.sleep(0.7)

    raise RuntimeError(
        "DiKidi принял запрос создания клиента, "
        "но карточка пока не подтверждена поиском. "
        "Запись не отправлена, повторное создание не выполнялось."
    )


def _verify_saved_record(
    client: DirectBookingClient,
    record_id: str,
    master_id: str,
    date: str,
    time_str: str,
    client_name: str,
    client_phone: str,
    client_id: str,
) -> bool:
    expected_date = _normalize_booking_date(date)
    expected_time = _normalize_booking_time(time_str) or time_str[:5]
    expected_phone = _normalize_booking_phone(client_phone)
    expected_name = client_name.strip().casefold()
    expected_client_id = str(client_id).strip()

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

            if _normalize_booking_time(record.time_start) != expected_time:
                continue

            actual_phone = _normalize_booking_phone(record.client_phone)
            actual_name = (record.client_name or "").strip().casefold()
            actual_client_id = str(getattr(record, "client_id", "") or "").strip()

            phone_matches = actual_phone == expected_phone
            name_matches = actual_name == expected_name
            client_id_matches = actual_client_id == expected_client_id

            logger.info(
                "[DIKIDI_VERIFY] record_found "
                "name_present=%s phone_present=%s client_id_present=%s "
                "name_matches=%s phone_matches=%s client_id_matches=%s",
                bool(actual_name),
                bool(actual_phone),
                bool(actual_client_id),
                name_matches,
                phone_matches,
                client_id_matches,
            )

            # Запись считается подтверждённой только при совпадении
            # имени, телефона и ID карточки клиента.
            if not phone_matches:
                continue

            if not name_matches:
                continue

            if not client_id_matches:
                continue

            return True

        if attempt < 2:
            time.sleep(1)

    return False


def _release_reservation(client: DirectBookingClient, record_id: str) -> None:
    """
    Снимает резервирование DiKidi, если запись ещё не сохранялась.

    Вызывать только до save_appointment: у сохранённой записи remove()
    удалит реальную бронь клиента.
    """
    remove = getattr(client.appointments, "remove", None)

    if not callable(remove):
        logger.warning("[DIKIDI_RELEASE] reservation_release_unsupported")
        return

    try:
        remove(record_id)
    except Exception as exc:
        logger.warning(
            "[DIKIDI_RELEASE] reservation_release_failed exception_type=%s",
            type(exc).__name__,
        )
        return

    logger.info("[DIKIDI_RELEASE] reservation_released")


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
    """Создаёт одну запись и проверяет её привязку к карточке клиента."""

    if not service_ids:
        raise ValueError("Не выбрана услуга.")

    if not master_id or not date or not time_value:
        raise ValueError("Не хватает данных для записи.")

    normalized_name = " ".join(client_name.split())
    if (
        not 2 <= len(normalized_name) <= 80
        or re.fullmatch(
            r"[^\W\d_]+(?:[ '-][^\W\d_]+)*",
            normalized_name,
            flags=re.UNICODE,
        )
        is None
    ):
        raise ValueError("Проверьте имя клиента.")
    client_name = normalized_name

    phone_digits = _normalize_booking_phone(client_phone)

    if len(phone_digits) != 11:
        raise ValueError("Проверьте номер телефона клиента.")

    try:
        date_obj = datetime.strptime(date, "%Y-%m-%d").date()
        time_obj = datetime.strptime(
            time_value[:5],
            "%H:%M",
        ).time()
    except ValueError:
        raise ValueError("Некорректная дата или время записи.") from None

    dikidi_time = f"{date_obj:%Y-%m-%d} {time_obj:%H:%M}:00"

    with client.lock:
        # Сначала выполняем только поиск. Если клиент уже есть,
        # его карточка будет использована без изменений.
        # Ошибка на этом участке означает, что в DiKidi ничего не создано,
        # поэтому блокировку слота можно снимать сразу.
        try:
            resolved_client = _find_existing_client(
                client,
                client_phone,
            )
        except Exception as exc:
            raise BookingRejectedError(str(exc)) from exc

        # Уникальный ключ создаётся один раз на попытку.
        unique_key = secrets.token_hex(16)

        try:
            sdk_service_ids: list[str | int] = [str(sid) for sid in service_ids]
            reservation = client.appointments.reserve_time(
                master_id=master_id,
                service_ids=sdk_service_ids,
                time_str=dikidi_time,
                unique_key=unique_key,
            )
        except Exception as exc:
            # Самый частый отказ: время уже заняли.
            raise BookingRejectedError("DiKidi не зарезервировал время.") from exc

        record_id = str(reservation.record_id)

        if not record_id or record_id.lower() == "none":
            raise BookingRejectedError("Не удалось получить ID резервирования.")

        # Новую карточку создаём только после успешного
        # резервирования времени, чтобы не оставлять лишних клиентов.
        # Любая ошибка на этом участке снимает резерв: записи в журнале
        # ещё нет, а слот иначе останется занятым навсегда.
        try:
            if resolved_client is None:
                # Другой экземпляр бота мог создать карточку,
                # пока этот запрос резервировал время.
                # Блокируем номер в базе и обязательно ищем повторно.
                with lock_client_phone(client_phone):
                    resolved_client = _find_existing_client(
                        client,
                        client_phone,
                    )

                    if resolved_client is None:
                        resolved_client = _create_and_confirm_client(
                            client,
                            client_name,
                            client_phone,
                        )

            resolved_client_id = str(getattr(resolved_client, "id", "") or "").strip()

            resolved_client_name = str(getattr(resolved_client, "name", "") or "").strip()

            resolved_client_phone = str(getattr(resolved_client, "phone", "") or "").strip()

            if (
                not resolved_client_id
                or resolved_client_id == "0"
                or not resolved_client_name
                or not resolved_client_phone
            ):
                raise RuntimeError("Не удалось получить полные данные карточки клиента DiKidi.")

        except Exception as exc:
            # save_appointment ещё не вызывался, поэтому удаление
            # затрагивает только резерв, а не запись клиента.
            _release_reservation(client, record_id)
            raise BookingRejectedError(str(exc)) from exc

        save_error = None

        try:
            save_response = client.appointments.save_appointment(
                record_id=record_id,
                unique_key=unique_key,
                client_name=resolved_client_name,
                client_phone=resolved_client_phone,
                client_id=resolved_client_id,
                comment=comment,
            )

            if isinstance(save_response, dict):
                logger.info(
                    "[DIKIDI_SAVE] response_keys=%s error_flag=%s "
                    "message_present=%s client_id_sent=true",
                    sorted(str(key) for key in save_response.keys()),
                    save_response.get("error"),
                    bool(save_response.get("message")),
                )
            else:
                logger.info(
                    "[DIKIDI_SAVE] unexpected_response_type=%s client_id_sent=true",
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
            resolved_client_name,
            resolved_client_phone,
            resolved_client_id,
        )

        if not verified:
            if save_error:
                raise RuntimeError(
                    "Результат сохранения неоднозначен. "
                    "Запись не подтверждена журналом. "
                    "Повторять бронирование автоматически нельзя."
                )

            raise RuntimeError(
                "DiKidi принял запрос, но запись с привязкой "
                "к карточке клиента не подтверждена журналом. "
                "Не повторяйте бронирование до ручной проверки."
            )

        return BookingResult(
            record_id=record_id,
            master_id=str(master_id),
            date=date,
            time=time_value[:5],
            verified=True,
            message=("Запись найдена в журнале DiKidi и привязка к карточке клиента проверена."),
        )
