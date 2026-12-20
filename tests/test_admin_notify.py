"""Единый слой уведомлений администратору: кнопки, повторы, связь с клиентом."""

import asyncio
from contextlib import contextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from telegram.error import RetryAfter

import admin_notify


class FakeMessage:
    def __init__(self, message_id=100):
        self.message_id = message_id


class FakeBot:
    def __init__(self, message_id=100, fail_times=0, error=None):
        self.sent = []
        self.fail_times = fail_times
        self.error = error or RuntimeError("telegram недоступен")
        self.message_id = message_id

    async def send_message(self, chat_id=None, text=None, reply_markup=None, **kwargs):
        if self.fail_times > 0:
            self.fail_times -= 1
            raise self.error

        self.sent.append({"chat_id": chat_id, "text": text, "markup": reply_markup})
        return FakeMessage(self.message_id)


def run(coro):
    return asyncio.run(coro)


@contextmanager
def _raising_connection():
    raise RuntimeError("нет DATABASE_URL")
    yield  # pragma: no cover


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    """Без базы и без реальных пауз: связи живут в памяти."""
    admin_notify.forget_links()
    monkeypatch.setattr(admin_notify, "_schema_ready", False)
    monkeypatch.setattr(admin_notify, "RETRY_PAUSES", (0.0, 0.0))
    monkeypatch.setattr(
        admin_notify,
        "db",
        SimpleNamespace(
            connection=_raising_connection,
            is_sqlite=lambda: True,
            now=lambda: datetime.now(UTC),
        ),
    )


# ------------------------------------------------------------------ кнопки


def test_buttons_for_telegram_client():
    markup = admin_notify.build_buttons(kind=admin_notify.KIND_QUESTION, client_id=777)
    callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]

    assert callbacks[0] == f"{admin_notify.CALLBACK_REPLY}:777"
    assert admin_notify.CALLBACK_DONE in callbacks


def test_buttons_for_site_booking_have_no_reply():
    markup = admin_notify.build_buttons(kind=admin_notify.KIND_SITE, client_id=None)
    buttons = [button for row in markup.inline_keyboard for button in row]

    assert all(button.callback_data != admin_notify.CALLBACK_REPLY for button in buttons)
    assert any(button.url for button in buttons)  # «Открыть DiKidi»
    assert any(button.callback_data == admin_notify.CALLBACK_DONE for button in buttons)


def test_buttons_for_system_message_only_ack():
    markup = admin_notify.build_buttons(kind=admin_notify.KIND_SYSTEM, client_id=None)
    callbacks = [button.callback_data for row in markup.inline_keyboard for button in row]

    assert callbacks == [admin_notify.CALLBACK_DONE]


# ------------------------------------------------------------------ отправка


def test_send_without_admin_chat_is_skipped(monkeypatch):
    monkeypatch.delenv("ADMIN_CHAT_ID", raising=False)
    bot = FakeBot()

    result = run(admin_notify.send_admin(bot, "текст"))

    assert result.ok is False
    assert result.attempts == 0
    assert bot.sent == []


def test_send_links_message_to_client(monkeypatch):
    bot = FakeBot(message_id=321)

    result = run(admin_notify.send_admin(bot, "текст", chat_id=42, client_id=777))

    assert result.ok is True
    assert result.message_id == 321
    assert admin_notify.client_for_message(321) == 777


def test_send_retries_and_succeeds(monkeypatch):
    bot = FakeBot(fail_times=2)

    result = run(admin_notify.send_admin(bot, "текст", chat_id=42))

    assert result.ok is True
    assert result.attempts == 3
    assert len(bot.sent) == 1


def test_send_gives_up_after_three_attempts(monkeypatch):
    bot = FakeBot(fail_times=5)

    result = run(admin_notify.send_admin(bot, "текст", chat_id=42))

    assert result.ok is False
    assert result.attempts == admin_notify.MAX_ATTEMPTS


def test_send_waits_when_telegram_asks(monkeypatch):
    bot = FakeBot(fail_times=1, error=RetryAfter(0))

    result = run(admin_notify.send_admin(bot, "текст", chat_id=42))

    assert result.ok is True
    assert result.attempts == 2


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError("HTTP 500")

    def json(self):
        return self.payload


def test_sync_send_requires_token(monkeypatch):
    monkeypatch.delenv("TELEGRAM_TOKEN", raising=False)
    monkeypatch.setenv("ADMIN_CHAT_ID", "42")

    result = admin_notify.send_admin_sync("текст")

    assert result.ok is False
    assert result.attempts == 0


def test_sync_send_links_and_returns_message_id(monkeypatch):
    calls = []

    def fake_post(url, json=None, timeout=None):
        calls.append(json)
        return FakeResponse({"ok": True, "result": {"message_id": 900}})

    monkeypatch.setenv("TELEGRAM_TOKEN", "token")
    monkeypatch.setenv("ADMIN_CHAT_ID", "42")
    monkeypatch.setattr(admin_notify, "httpx", SimpleNamespace(post=fake_post))

    result = admin_notify.send_admin_sync("текст", kind=admin_notify.KIND_SITE)

    assert result.ok is True
    assert result.message_id == 900
    assert calls[0]["chat_id"] == 42
    assert "reply_markup" in calls[0]
    assert admin_notify.client_for_message(900) is None  # у клиента сайта нет ID


def test_sync_send_retries_http_error(monkeypatch):
    attempts = {"n": 0}

    def fake_post(url, json=None, timeout=None):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("сеть моргнула")
        return FakeResponse({"ok": True, "result": {"message_id": 901}})

    monkeypatch.setenv("TELEGRAM_TOKEN", "token")
    monkeypatch.setenv("ADMIN_CHAT_ID", "42")
    monkeypatch.setattr(admin_notify, "httpx", SimpleNamespace(post=fake_post))

    result = admin_notify.send_admin_sync("текст")

    assert result.ok is True
    assert result.attempts == 2


def test_sync_send_reports_telegram_refusal(monkeypatch):
    monkeypatch.setenv("TELEGRAM_TOKEN", "token")
    monkeypatch.setenv("ADMIN_CHAT_ID", "42")
    monkeypatch.setattr(
        admin_notify,
        "httpx",
        SimpleNamespace(post=lambda *args, **kwargs: FakeResponse({"ok": False})),
    )

    result = admin_notify.send_admin_sync("текст")

    assert result.ok is False
    assert result.attempts == admin_notify.MAX_ATTEMPTS


# ------------------------------------------------------------------ связи


class FakeConn:
    def __init__(self, rows=None):
        self.rows = list(rows or [])
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((sql, params))
        rows, self.rows = self.rows, []
        return SimpleNamespace(fetchone=lambda: rows[0] if rows else None)


@contextmanager
def _connection(conn):
    yield conn


def test_link_survives_restart_through_database(monkeypatch):
    conn = FakeConn(rows=[(555,)])
    monkeypatch.setattr(admin_notify, "_schema_ready", True)
    monkeypatch.setattr(admin_notify, "db", SimpleNamespace(connection=lambda: _connection(conn)))

    # Кэш памяти пуст, как после рестарта процесса.
    assert admin_notify.client_for_message(555) == 555

    select_sql, params = conn.executed[-1]
    assert "admin_notification_links" in select_sql
    assert params == (555,)


def test_link_is_written_to_database(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr(
        admin_notify,
        "db",
        SimpleNamespace(
            connection=lambda: _connection(conn),
            is_sqlite=lambda: True,
            now=lambda: datetime.now(UTC),
        ),
    )

    admin_notify.remember_link(777, 42)

    sql, params = conn.executed[-1]
    assert "INSERT INTO admin_notification_links" in sql
    assert params[:2] == (777, 42)
    assert isinstance(params[2], datetime)


def test_link_stays_in_memory_when_database_fails(monkeypatch):
    def broken():
        raise RuntimeError("no db")

    monkeypatch.setattr(admin_notify, "db", SimpleNamespace(connection=broken))

    admin_notify.remember_link(1, 2)

    assert admin_notify.client_for_message(1) == 2


def test_unknown_message_has_no_client(monkeypatch):
    assert admin_notify.client_for_message(999) is None
    assert admin_notify.client_for_message(None) is None


def test_prune_deletes_old_links(monkeypatch):
    conn = FakeConn()
    monkeypatch.setattr(
        admin_notify,
        "db",
        SimpleNamespace(
            connection=lambda: _connection(conn),
            is_sqlite=lambda: True,
            now=lambda: datetime.now(UTC),
        ),
    )

    admin_notify.remember_link(5, 6)

    statements = [(sql, params) for sql, params in conn.executed]
    assert any(
        "CREATE TABLE IF NOT EXISTS admin_notification_links" in sql for sql, _ in statements
    )

    prune = next(
        (params for sql, params in statements if "DELETE FROM admin_notification_links" in sql),
        None,
    )
    assert prune is not None
    age_days = (datetime.now(UTC) - prune[0].replace(tzinfo=UTC)).total_seconds() / 86400
    assert age_days == pytest.approx(admin_notify.LINK_TTL_DAYS, abs=1)
