"""Единый путь уведомлений администратору.

Раньше уведомления уходили из пяти мест двумя разными способами
(python-telegram-bot в боте и голый httpx на сайте), без повторов, без кнопок
и без возможности ответить клиенту иначе как командой /reply.

Теперь всё идёт через send_admin()/send_admin_sync(): один формат, кнопки,
повторы при сбое Telegram и запись связи «сообщение админу → клиент», чтобы
админ мог ответить обычным свайпом на уведомление.
"""

from __future__ import annotations

import asyncio
import datetime
import logging
import os
import threading
import time

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import RetryAfter

import db

log = logging.getLogger(__name__)

KIND_BOOKING = "booking"  # запись из бота, в том числе «в 4 руки»
KIND_SITE = "site"  # заявка с сайта
KIND_SUBSCRIPTION = "subscription"  # абонемент
KIND_QUESTION = "question"  # свободный вопрос клиента
KIND_SYSTEM = "system"  # healthcheck, сверка блокировок, отчёт, ошибки

CALLBACK_REPLY = "admin:reply"
CALLBACK_DONE = "admin:done"

# Паузы перед 2-й и 3-й попыткой. Telegram отвечает за десятки миллисекунд,
# поэтому даже 0.5 с заметно, а 3 попытки закрывают «моргнувшую» сеть.
RETRY_PAUSES = (0.5, 1.5)
MAX_ATTEMPTS = len(RETRY_PAUSES) + 1
TIMEOUT_SECONDS = 8.0

# Сколько дней храним связь «сообщение → клиент». Отвечают обычно в тот же день.
LINK_TTL_DAYS = 30

DIKIDI_URL = (os.getenv("DIKIDI_URL") or "").strip() or "https://dikidi.ru/1330084?p=2.pi-po-sm&o=1"

_REPLY_HINT = "↩️ Ответьте на это сообщение — текст уйдёт клиенту. Или /reply {user_id} <текст>."


class SendResult:
    """Результат отправки: ok и через сколько попыток получилось."""

    __slots__ = ("ok", "message_id", "attempts")

    def __init__(self, ok: bool, message_id: int | None = None, attempts: int = 1):
        self.ok = ok
        self.message_id = message_id
        self.attempts = attempts

    def __repr__(self) -> str:
        return f"SendResult(ok={self.ok}, message_id={self.message_id}, attempts={self.attempts})"

    def __bool__(self) -> bool:
        return self.ok


def admin_chat_id() -> int | None:
    raw = (os.getenv("ADMIN_CHAT_ID") or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        log.error("ADMIN_CHAT_ID не число: уведомления отключены")
        return None


def build_buttons(*, kind: str, client_id: int | None) -> InlineKeyboardMarkup | None:
    """Кнопки под уведомлением. Для клиента из Telegram — «Ответить»."""
    rows: list[list[InlineKeyboardButton]] = []

    if client_id is not None:
        rows.append(
            [
                InlineKeyboardButton(
                    "💬 Ответить клиенту",
                    callback_data=f"{CALLBACK_REPLY}:{client_id}",
                )
            ]
        )

    if kind in (KIND_BOOKING, KIND_SITE):
        rows.append([InlineKeyboardButton("🌐 Открыть DiKidi", url=DIKIDI_URL)])

    rows.append([InlineKeyboardButton("✅ Обработано", callback_data=CALLBACK_DONE)])

    return InlineKeyboardMarkup(rows) if rows else None


# --------------------------------------------------------------------------
# Связь «сообщение админу → клиент»
# --------------------------------------------------------------------------

_LINKS: dict[int, int] = {}
_LINKS_LOCK = threading.Lock()
_schema_ready = False

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS admin_notification_links (
    message_id BIGINT PRIMARY KEY,
    client_id BIGINT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

# SQLite: те же поля, время — текст в общем формате, сравниваем параметром.
_SCHEMA_SQL_SQLITE = """
CREATE TABLE IF NOT EXISTS admin_notification_links (
    message_id INTEGER PRIMARY KEY,
    client_id INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
"""


_PRUNE_SQL = "DELETE FROM admin_notification_links WHERE created_at < %s"


def _ensure_schema() -> bool:
    """Создаёт таблицу один раз. False — базы нет, работаем на памяти."""
    global _schema_ready

    if _schema_ready:
        return True

    try:
        with db.connection() as conn:
            conn.execute(_SCHEMA_SQL_SQLITE if db.is_sqlite() else _SCHEMA_SQL)
            conn.execute(
                _PRUNE_SQL,
                (db.now() - datetime.timedelta(days=LINK_TTL_DAYS),),
            )
    except Exception as exc:
        log.warning("Связи уведомлений не сохраняются в базу (%s)", type(exc).__name__)
        return False

    _schema_ready = True
    return True


def remember_link(message_id: int | None, client_id: int | None) -> None:
    """Запоминает, какому клиенту принадлежит уведомление с этим message_id."""
    if not message_id or client_id is None:
        return

    with _LINKS_LOCK:
        _LINKS[message_id] = client_id

    if not _ensure_schema():
        return

    try:
        with db.connection() as conn:
            conn.execute(
                """
                INSERT INTO admin_notification_links (message_id, client_id, created_at)
                VALUES (%s, %s, %s)
                ON CONFLICT (message_id) DO UPDATE SET client_id = EXCLUDED.client_id
                """,
                (message_id, client_id, db.now()),
            )
    except Exception as exc:
        # Связь осталась в памяти процесса: ответить можно до перезапуска.
        log.warning("Не удалось сохранить связь уведомления (%s)", type(exc).__name__)


def client_for_message(message_id: int | None) -> int | None:
    """По сообщению админа находит клиента. None — отвечать некому."""
    if not message_id:
        return None

    with _LINKS_LOCK:
        cached = _LINKS.get(message_id)
    if cached is not None:
        return cached

    if not _ensure_schema():
        return None

    try:
        with db.connection() as conn:
            row = conn.execute(
                "SELECT client_id FROM admin_notification_links WHERE message_id = %s",
                (message_id,),
            ).fetchone()
    except Exception as exc:
        log.warning("Не удалось прочитать связь уведомления (%s)", type(exc).__name__)
        return None

    if not row:
        return None

    client_id = int(row[0])
    with _LINKS_LOCK:
        _LINKS[message_id] = client_id
    return client_id


def forget_links() -> None:
    """Сбрасывает кэш связей (тесты и ручная отладка)."""
    with _LINKS_LOCK:
        _LINKS.clear()


# --------------------------------------------------------------------------
# Отправка
# --------------------------------------------------------------------------


async def send_admin(
    bot,
    text: str,
    *,
    chat_id: int | None = None,
    client_id: int | None = None,
    kind: str = KIND_SYSTEM,
    buttons: bool = True,
) -> SendResult:
    """Отправка уведомления из бота (async), с повторами."""
    chat = chat_id if chat_id is not None else admin_chat_id()

    if chat is None or bot is None:
        log.warning("Уведомление админу не отправлено: ADMIN_CHAT_ID не задан")
        return SendResult(ok=False, attempts=0)

    markup = build_buttons(kind=kind, client_id=client_id) if buttons else None

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            message = await bot.send_message(chat_id=chat, text=text, reply_markup=markup)
        except RetryAfter as exc:
            # Telegram прямо говорит, сколько ждать; больше 5 секунд не спим,
            # чтобы не подвесить обработку обновления.
            pause = min(float(exc.retry_after or 1), 5.0)
            log.warning("Telegram просит подождать %.1f с перед повтором", pause)
            await asyncio.sleep(pause)
            continue
        except Exception as exc:
            if attempt == MAX_ATTEMPTS:
                log.error(
                    "Уведомление админу не доставлено после %d попыток (%s)",
                    attempt,
                    type(exc).__name__,
                )
                return SendResult(ok=False, attempts=attempt)
            log.warning(
                "Повтор уведомления админу, попытка %d (%s)",
                attempt,
                type(exc).__name__,
            )
            await asyncio.sleep(RETRY_PAUSES[attempt - 1])
            continue

        message_id = getattr(message, "message_id", None)
        remember_link(message_id, client_id)
        return SendResult(ok=True, message_id=message_id, attempts=attempt)

    return SendResult(ok=False, attempts=MAX_ATTEMPTS)


def send_admin_sync(
    text: str,
    *,
    chat_id: int | None = None,
    client_id: int | None = None,
    kind: str = KIND_SYSTEM,
    buttons: bool = True,
) -> SendResult:
    """Отправка уведомления из веб-процесса (sync), с теми же повторами."""
    token = (os.getenv("TELEGRAM_TOKEN") or "").strip()
    chat = chat_id if chat_id is not None else admin_chat_id()

    if not token or chat is None:
        log.error("Уведомление не отправлено: нет TELEGRAM_TOKEN или ADMIN_CHAT_ID")
        return SendResult(ok=False, attempts=0)

    payload: dict = {"chat_id": chat, "text": text}

    if buttons:
        markup = build_buttons(kind=kind, client_id=client_id)
        if markup is not None:
            payload["reply_markup"] = markup.to_dict()

    url = f"https://api.telegram.org/bot{token}/sendMessage"

    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            response = httpx.post(url, json=payload, timeout=TIMEOUT_SECONDS)
            response.raise_for_status()
            data = response.json()

            if not data.get("ok"):
                raise RuntimeError("Telegram API не подтвердил отправку")

        except Exception as exc:
            # Текст httpx-ошибки содержит URL с токеном бота: только тип.
            if attempt == MAX_ATTEMPTS:
                log.error(
                    "Уведомление не доставлено после %d попыток (%s)",
                    attempt,
                    type(exc).__name__,
                )
                return SendResult(ok=False, attempts=attempt)
            log.warning("Повтор уведомления, попытка %d (%s)", attempt, type(exc).__name__)
            time.sleep(RETRY_PAUSES[attempt - 1])
            continue

        result = data.get("result") or {}
        message_id = result.get("message_id")
        remember_link(message_id, client_id)
        return SendResult(ok=True, message_id=message_id, attempts=attempt)

    return SendResult(ok=False, attempts=MAX_ATTEMPTS)


def reply_hint(user_id) -> str:
    """Подсказка, как ответить клиенту, для текста уведомления."""
    return _REPLY_HINT.format(user_id=user_id)
