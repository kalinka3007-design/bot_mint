import asyncio
import datetime
import logging
from types import SimpleNamespace

import pytest

import bot

run = asyncio.run
MSK = datetime.timezone(datetime.timedelta(hours=3))


def _update(update_id, *, text="/start", age_seconds=0.0, kind="message"):
    when = datetime.datetime.now(datetime.UTC) - datetime.timedelta(seconds=age_seconds)
    message = SimpleNamespace(text=text, date=when, edit_date=None)
    if kind == "callback":
        return SimpleNamespace(
            update_id=update_id,
            message=None,
            callback_query=SimpleNamespace(message=message, data="main:menu"),
        )
    return SimpleNamespace(update_id=update_id, message=message, callback_query=None)


class _FakeBot:
    def __init__(self, batches):
        self.batches = list(batches)
        self.calls = []

    async def get_updates(self, offset=None, limit=100, timeout=0):
        self.calls.append({"offset": offset, "limit": limit, "timeout": timeout})
        return self.batches.pop(0) if self.batches else []


class _FakeApplication:
    def __init__(self, bot, *, fail=False):
        self.bot = bot
        self.processed = []
        self.fail = fail

    async def process_update(self, update):
        if self.fail:
            raise RuntimeError("boom")
        self.processed.append(update.update_id)


def test_timed_process_update_logs_start_and_duration(caplog):
    async def process(update):
        await asyncio.sleep(0.01)

    update = _update(7, text="/start")

    with caplog.at_level(logging.INFO):
        run(bot._timed_process_update(process, update))

    assert "Обновление 7 (message): начало обработки" in caplog.text
    assert "Обновление 7 (message): обработано за" in caplog.text


def test_timed_process_update_logs_duration_on_error(caplog):
    async def process(update):
        raise RuntimeError("boom")

    update = _update(8, kind="callback")

    with caplog.at_level(logging.INFO), pytest.raises(RuntimeError):
        run(bot._timed_process_update(process, update))

    assert "Обновление 8 (callback_query): начало обработки" in caplog.text
    assert "Обновление 8 (callback_query): обработано за" in caplog.text


def test_timed_application_overrides_process_update():
    from telegram.ext import Application

    assert issubclass(bot.TimedApplication, Application)
    assert bot.TimedApplication.process_update is not Application.process_update


def test_update_kind_and_timestamp():
    assert bot._update_kind(_update(1)) == "message"
    assert bot._update_kind(_update(2, kind="callback")) == "callback_query"

    callback = _update(3, kind="callback", age_seconds=3600)
    callback.callback_query.message.edit_date = datetime.datetime.now(
        datetime.UTC
    ) - datetime.timedelta(seconds=5)
    when = bot._update_timestamp(callback)
    assert when is not None
    assert bot._is_stale_update(callback) is False


def test_is_stale_update_uses_message_date_and_edit_date(monkeypatch):
    monkeypatch.setattr(bot, "STALE_UPDATE_SECONDS", 120.0)

    assert bot._is_stale_update(_update(1, age_seconds=600)) is True
    assert bot._is_stale_update(_update(2, age_seconds=30)) is False
    assert bot._is_stale_update(_update(3, kind="callback", age_seconds=600)) is True
    assert bot._is_stale_update(_update(4, kind="callback", age_seconds=5)) is False
    assert bot._is_stale_update(SimpleNamespace(update_id=5)) is False


def test_drain_drops_stale_and_processes_fresh(caplog):
    old = _update(1, age_seconds=3600)
    fresh = _update(2, age_seconds=10)
    fake_bot = _FakeBot([[old, fresh]])
    app = _FakeApplication(fake_bot)

    with caplog.at_level(logging.INFO):
        run(bot._drain_stale_updates(app))

    assert app.processed == [2]
    assert fake_bot.calls == [
        {"offset": None, "limit": 100, "timeout": 0},
        {"offset": 3, "limit": 100, "timeout": 0},
    ]
    assert "пропущено устаревших обновлений 1, обработано свежих 1" in caplog.text


def test_drain_continues_after_fresh_update_error(caplog):
    fresh_one = _update(1, age_seconds=5)
    fresh_two = _update(2, age_seconds=5)
    fake_bot = _FakeBot([[fresh_one, fresh_two]])
    app = _FakeApplication(fake_bot, fail=True)

    with caplog.at_level(logging.INFO):
        run(bot._drain_stale_updates(app))

    assert "Ошибка обработки свежего обновления 1 на старте" in caplog.text
    assert fake_bot.calls[-1]["offset"] == 3


def test_drain_survives_get_updates_error(caplog):
    class BrokenBot:
        async def get_updates(self, **kwargs):
            raise RuntimeError("network down")

    app = _FakeApplication(BrokenBot())

    with caplog.at_level(logging.ERROR):
        run(bot._drain_stale_updates(app))

    assert "Не удалось разобрать накопленные обновления на старте" in caplog.text
