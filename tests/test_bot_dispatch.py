"""Диспетчер callback-ов, уведомления админу и служебные задачи bot.py."""

import asyncio
import logging
import os

import pytest

os.environ.setdefault("TELEGRAM_TOKEN", "000000000:test-token")

import bot


class FakeUser:
    def __init__(self, user_id=1, username="user", first_name="Имя"):
        self.id = user_id
        self.username = username
        self.first_name = first_name


class FakeMessage:
    def __init__(self, text=""):
        self.text = text
        self.replies = []
        self.chat_id = 555

    async def reply_text(self, text, reply_markup=None, **kwargs):
        self.replies.append({"text": text, "markup": reply_markup})


class FakeQuery:
    def __init__(self, data, user_id=1, edit_error=None):
        self.data = data
        self.from_user = FakeUser(user_id)
        self.edits = []
        self.message = FakeMessage()
        self.edit_error = edit_error

    async def answer(self, *args, **kwargs):
        return None

    async def edit_message_text(self, text, reply_markup=None, **kwargs):
        if self.edit_error:
            raise self.edit_error
        self.edits.append({"text": text, "markup": reply_markup})


class FakeBot:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    async def send_message(self, chat_id=None, text=None, **kwargs):
        if self.fail:
            raise RuntimeError("telegram недоступен")
        self.sent.append({"chat_id": chat_id, "text": text})


class FakeUpdate:
    def __init__(self, data=None, user_id=1, text="", edit_error=None):
        self.callback_query = FakeQuery(data, user_id, edit_error) if data is not None else None
        self.message = FakeMessage(text)
        self.effective_message = self.message
        self.effective_user = FakeUser(user_id)


class FakeContext:
    def __init__(self, args=None, user_data=None, fail_bot=False):
        self.args = args or []
        self.user_data = dict(user_data or {})
        self.bot = FakeBot(fail=fail_bot)


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _no_db(monkeypatch):
    monkeypatch.setattr(bot.stats_store, "save", lambda: None)


# ---------------------------------------------------------------- диспетчер


def test_main_menu_callback_clears_pending_state():
    update = FakeUpdate("main:menu")
    context = FakeContext(user_data={"slot_day": "2026-12-15", "client_name": "Анна"})

    run(bot.universal_callback(update, context))

    assert context.user_data == {}
    assert update.callback_query.edits[-1]["text"] == bot.MAIN_TEXT


def test_booking_cancel_callback_clears_pending_state():
    update = FakeUpdate("booking:cancel")
    context = FakeContext(user_data={"pending_bookings": [1]})

    run(bot.universal_callback(update, context))

    assert context.user_data == {}


def test_stats_callback_ignores_strangers(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    update = FakeUpdate("main:stats", user_id=7)

    run(bot.universal_callback(update, FakeContext()))

    assert update.callback_query.edits == []


def test_stats_callback_shows_report_to_admin(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    update = FakeUpdate("main:stats", user_id=42)

    run(bot.universal_callback(update, FakeContext()))

    assert "Отчёт по боту MintGlow" in update.callback_query.edits[-1]["text"]


def test_notify_buttons_reach_admin(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    monkeypatch.setitem(bot.stats, "admin_requests_other", 0)
    update = FakeUpdate("notify:payment")
    context = FakeContext()

    run(bot.universal_callback(update, context))

    assert context.bot.sent[-1]["chat_id"] == 42
    assert "💳 ОПЛАТА" in context.bot.sent[-1]["text"]
    assert "Ответить: /reply 1" in context.bot.sent[-1]["text"]
    assert bot.stats["admin_requests_other"] == 1


def test_unknown_callback_is_logged_and_not_crashing(caplog):
    update = FakeUpdate("nonsense:1")

    with caplog.at_level(logging.WARNING):
        run(bot.universal_callback(update, FakeContext()))

    assert "Неизвестный callback" in caplog.text
    assert update.callback_query.edits == []


def test_callback_error_is_reported_to_admin(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)

    async def broken(update, context):
        raise RuntimeError("экран сломался")

    monkeypatch.setattr(bot, "show_prep_menu", broken)
    context = FakeContext()

    run(bot.universal_callback(FakeUpdate("main:prep"), context))

    assert "экран сломался" in context.bot.sent[-1]["text"]


def test_message_is_not_modified_is_swallowed(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)

    async def broken(update, context):
        raise RuntimeError("Message is not modified: same text")

    monkeypatch.setattr(bot, "show_prep_menu", broken)
    context = FakeContext()

    run(bot.universal_callback(FakeUpdate("main:prep"), context))

    assert context.bot.sent == []


# ---------------------------------------------------------------- запись


def test_booking_start_shows_categories():
    update = FakeUpdate("book:start_services")

    run(bot.booking_callback(update, FakeContext()))

    assert update.callback_query.edits


def test_booking_category_counts_funnel(monkeypatch):
    monkeypatch.setitem(bot.stats["funnel"], "category", 0)
    update = FakeUpdate("book:laser")

    run(bot.booking_callback(update, FakeContext()))

    assert bot.stats["funnel"]["category"] == 1


def test_booking_unknown_category(monkeypatch):
    update = FakeUpdate("book:nope")

    run(bot.booking_callback(update, FakeContext()))

    assert "Раздел не найден" in update.callback_query.edits[-1]["text"]


def test_booking_unknown_subcategory():
    update = FakeUpdate("sub:laser:nope")

    run(bot.booking_callback(update, FakeContext()))

    assert "Подкатегория не найдена" in update.callback_query.edits[-1]["text"]


def test_booking_subcategory_screen():
    update = FakeUpdate("sub:laser:laser_face")

    run(bot.booking_callback(update, FakeContext()))

    assert update.callback_query.edits


def test_booking_sub2_screen():
    update = FakeUpdate("sub2:cosmetology:cos_care:care_line")

    run(bot.booking_callback(update, FakeContext()))

    assert update.callback_query.edits


@pytest.mark.parametrize("data", ["sub2:cosmetology", "srv2:laser", "srv3:cosmetology:cos_care"])
def test_truncated_callbacks_are_rejected(data):
    update = FakeUpdate(data)

    run(bot.booking_callback(update, FakeContext()))

    assert "Некорректный callback" in update.callback_query.edits[-1]["text"]


def test_service_card_for_regular_service(monkeypatch):
    monkeypatch.setitem(bot.stats["funnel"], "service", 0)
    update = FakeUpdate("srv:depilation:0")

    run(bot.booking_callback(update, FakeContext()))

    assert bot.stats["funnel"]["service"] == 1
    assert update.callback_query.edits


def test_virtual_service_is_handed_to_slot_finder(monkeypatch):
    calls = []

    async def fake_slot_callback(update, context):
        calls.append(update.callback_query.data)

    monkeypatch.setattr(bot, "slot_callback", fake_slot_callback)
    update = FakeUpdate("srv:epilation:5")

    run(bot.booking_callback(update, FakeContext()))

    assert calls == ["srv:epilation:5"]


# ---------------------------------------------------------------- абонемент


def test_subscription_calc_unknown_service():
    update = FakeUpdate("sub_calc:unknown:1")

    run(bot.show_subscription_calc(update, FakeContext()))

    assert "Услуга не найдена" in update.callback_query.edits[-1]["text"]


def test_subscription_calc_shows_screen(monkeypatch):
    monkeypatch.setitem(bot.stats, "subscriptions", 0)
    update = FakeUpdate("sub_calc:srv:laser:0:0")  # заведомо нерабочий путь услуги

    service_callback = "srv:depilation:0"
    update = FakeUpdate(f"sub_calc:{service_callback}")

    run(bot.universal_callback(update, FakeContext()))

    assert bot.stats["subscriptions"] == 1
    assert update.callback_query.edits


def test_buy_subscription_notifies_admin(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    update = FakeUpdate("buy:5:srv:depilation:0")
    context = FakeContext()

    run(bot.process_buy_subscription(update, context))

    assert context.bot.sent[-1]["chat_id"] == 42
    assert "АБОНЕМЕНТ" in context.bot.sent[-1]["text"]
    assert update.callback_query.edits


# ---------------------------------------------------------------- прочие экраны


def test_about_review_redirects_to_promo():
    update = FakeUpdate("about:review")

    run(bot.about_callback(update, FakeContext()))

    assert update.callback_query.edits


def test_about_unknown_section_is_logged(caplog):
    update = FakeUpdate("about:nope")

    with caplog.at_level(logging.WARNING):
        run(bot.about_callback(update, FakeContext()))

    assert "Неизвестный раздел" in caplog.text
    assert update.callback_query.edits == []


def test_master_card_and_unknown_master():
    known = FakeUpdate("master:alla")
    run(bot.master_callback(known, FakeContext()))
    assert known.callback_query.edits

    unknown = FakeUpdate("master:nobody")
    run(bot.master_callback(unknown, FakeContext()))
    assert "Мастер не найден" in unknown.callback_query.edits[-1]["text"]


def test_faq_screen():
    update = FakeUpdate("faq:pay")

    run(bot.faq_callback(update, FakeContext()))

    assert update.callback_query.edits


@pytest.mark.parametrize(
    "handler,data",
    [
        ("show_prep_menu", "main:prep"),
        ("show_after_menu", "main:after"),
        ("show_price_menu", "main:price"),
        ("show_promo_menu", "main:promo"),
        ("show_about_menu", "main:about"),
        ("show_ask", "main:ask"),
        ("show_booking", "main:booking"),
    ],
)
def test_simple_screens_are_rendered(handler, data):
    update = FakeUpdate(data)

    run(bot.universal_callback(update, FakeContext()))

    assert update.callback_query.edits


# ---------------------------------------------------------------- админ


def test_notify_admin_without_admin_id(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", None)

    assert run(bot.notify_admin(FakeUpdate(), FakeContext())) is False


def test_notify_admin_counts_and_reports(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    monkeypatch.setitem(bot.stats, "admin_requests_other", 0)
    update = FakeUpdate()
    context = FakeContext()

    assert run(bot.notify_admin(update, context, tag="ВОПРОС", extra="💬 Текст")) is True
    assert context.bot.sent[-1]["chat_id"] == 42
    assert bot.stats["admin_requests_other"] == 1


def test_notify_admin_survives_telegram_failure(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)

    assert run(bot.notify_admin(FakeUpdate(), FakeContext(fail_bot=True))) is False


def test_notify_admin_button_counts_booking(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    monkeypatch.setitem(bot.stats, "admin_requests_booking", 0)
    context = FakeContext()

    run(bot.notify_admin_button(FakeUpdate("any"), context, "📦 АБОНЕМЕНТ", kind="booking"))

    assert bot.stats["admin_requests_booking"] == 1


def test_reply_to_user_checks_rights(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", None)
    update = FakeUpdate(user_id=7)
    run(bot.reply_to_user(update, FakeContext(args=["7", "текст"])))
    assert update.message.replies[-1]["text"] == "Администратор не настроен."

    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    run(bot.reply_to_user(update, FakeContext(args=["7", "текст"])))
    assert update.message.replies[-1]["text"] == "У вас нет прав."


def test_reply_to_user_requires_two_arguments(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    update = FakeUpdate(user_id=42)

    run(bot.reply_to_user(update, FakeContext(args=["7"])))

    assert "Использование: /reply" in update.message.replies[-1]["text"]


def test_reply_to_user_sends_text(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    update = FakeUpdate(user_id=42)
    context = FakeContext(args=["7", "здравствуйте", "Анна"])

    run(bot.reply_to_user(update, context))

    assert context.bot.sent[-1] == {"chat_id": 7, "text": "Администратор: здравствуйте Анна"}
    assert "Отправлено пользователю 7" in update.message.replies[-1]["text"]


def test_reply_to_user_reports_failure(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    update = FakeUpdate(user_id=42)

    run(bot.reply_to_user(update, FakeContext(args=["7", "текст"], fail_bot=True)))

    assert update.message.replies[-1]["text"].startswith("❌ Ошибка")


# ---------------------------------------------------------------- отчёт и задачи


def test_daily_report_requires_admin(monkeypatch, caplog):
    monkeypatch.setattr(bot, "ADMIN_ID", None)

    with caplog.at_level(logging.WARNING):
        run(bot.send_daily_report(FakeContext()))

    assert "ADMIN_CHAT_ID не задан" in caplog.text


def test_daily_report_skips_empty_stats(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    monkeypatch.setitem(bot.stats, "starts", 0)
    monkeypatch.setitem(bot.stats, "clicks", 0)
    resets = []
    monkeypatch.setattr(bot.stats_store, "reset", lambda: resets.append(True))
    context = FakeContext()

    run(bot.send_daily_report(context))

    assert resets == [True]
    assert context.bot.sent == []


def test_daily_report_sends_and_resets(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    monkeypatch.setitem(bot.stats, "starts", 3)
    monkeypatch.setitem(bot.stats, "clicks", 0)
    resets = []
    monkeypatch.setattr(bot.stats_store, "reset", lambda: resets.append(True))
    context = FakeContext()

    run(bot.send_daily_report(context))

    assert "Отчёт по боту MintGlow" in context.bot.sent[-1]["text"]
    assert resets == [True]


def test_daily_report_survives_telegram_failure(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    monkeypatch.setitem(bot.stats, "starts", 1)
    resets = []
    monkeypatch.setattr(bot.stats_store, "reset", lambda: resets.append(True))

    run(bot.send_daily_report(FakeContext(fail_bot=True)))

    # Статистика не сбрасывается: отчёт не ушёл, данные не теряем.
    assert resets == []


def test_healthcheck_warns_once(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    monkeypatch.setattr(bot, "_last_healthcheck_ok", True)
    answers = [False, False, True]
    monkeypatch.setattr(bot.dikidi, "healthcheck", lambda: _async(answers.pop(0)))
    context = FakeContext()

    run(bot._healthcheck_job(context))
    run(bot._healthcheck_job(context))
    run(bot._healthcheck_job(context))

    texts = [item["text"] for item in context.bot.sent]
    assert texts == ["⚠️ DiKidi API не отвечает", "✅ DiKidi API снова доступен"]


async def _async(value):
    return value


def test_reconcile_job_notifies_about_released_locks(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    monkeypatch.setattr(bot, "reconcile_deleted_bookings", lambda: {"released": 2, "errors": 0})
    monkeypatch.setattr(bot, "reconcile_uncertain_locks", lambda: {"confirmed": 1, "released": 0})
    monkeypatch.setattr(bot, "release_stale_booking_locks", lambda: {"released": 1})
    context = FakeContext()

    run(bot._reconcile_deleted_bookings_job(context))

    assert "Снято зависших блокировок времени: 1" in context.bot.sent[-1]["text"]


def test_reconcile_job_swallows_errors(monkeypatch, caplog):
    def broken():
        raise RuntimeError("neon недоступен")

    monkeypatch.setattr(bot, "reconcile_deleted_bookings", broken)
    monkeypatch.setattr(bot, "reconcile_uncertain_locks", broken)
    monkeypatch.setattr(bot, "release_stale_booking_locks", broken)

    with caplog.at_level(logging.ERROR):
        run(bot._reconcile_deleted_bookings_job(FakeContext()))

    assert "Ошибка фоновой проверки удалённых записей (RuntimeError)" in caplog.text
    assert "Ошибка снятия зависших блокировок (RuntimeError)" in caplog.text


def test_shutdown_closes_clients(monkeypatch):
    closed = []
    monkeypatch.setattr(bot.dikidi, "close", lambda: _async(closed.append("catalog")))
    monkeypatch.setattr(bot, "close_booking_client", lambda: closed.append("booking"))

    run(bot._on_shutdown(None))

    assert closed == ["catalog", "booking"]


def test_shutdown_survives_close_errors(monkeypatch):
    async def broken():
        raise RuntimeError("уже закрыт")

    monkeypatch.setattr(bot.dikidi, "close", broken)
    monkeypatch.setattr(bot, "close_booking_client", lambda: 1 / 0)

    run(bot._on_shutdown(None))


# ---------------------------------------------------------------- запуск


class FakeJobQueue:
    def __init__(self):
        self.daily = []
        self.repeating = []
        self.fail_daily = False

    def run_daily(self, callback, time):
        if self.fail_daily:
            raise RuntimeError("планировщик недоступен")
        self.daily.append((callback, time))

    def run_repeating(self, callback, interval, first):
        self.repeating.append((callback, interval, first))


class FakeApplication:
    job_queue = None
    last_instance = None

    def __init__(self):
        self.handlers = []
        self.error_handlers = []
        self.polling = None
        FakeApplication.last_instance = self

    @classmethod
    def builder(cls):
        return FakeBuilder()

    def add_handler(self, handler):
        self.handlers.append(handler)

    def add_error_handler(self, handler):
        self.error_handlers.append(handler)

    def run_polling(self, **kwargs):
        self.polling = kwargs


class FakeBuilder:
    def token(self, value):
        self._token = value
        return self

    def post_stop(self, callback):
        self._post_stop = callback
        return self

    def build(self):
        instance = FakeApplication()
        instance.job_queue = FakeApplication.job_queue
        return instance


def test_run_bot_registers_jobs_and_handlers(monkeypatch):
    queue = FakeJobQueue()
    monkeypatch.setattr(FakeApplication, "job_queue", queue)
    monkeypatch.setattr(bot, "Application", FakeApplication)

    bot.run_bot()

    instance = FakeApplication.last_instance
    assert [item[0].__name__ for item in queue.daily] == ["send_daily_report"]
    assert [item[0].__name__ for item in queue.repeating] == [
        "_healthcheck_job",
        "_reconcile_deleted_bookings_job",
    ]
    assert len(instance.handlers) == 7
    assert len(instance.error_handlers) == 1
    # Сообщения, пришедшие в окно деплоя, не выбрасываются.
    assert instance.polling["drop_pending_updates"] is False


def test_run_bot_without_job_queue(monkeypatch, caplog):
    monkeypatch.setattr(FakeApplication, "job_queue", None)
    monkeypatch.setattr(bot, "Application", FakeApplication)

    with caplog.at_level(logging.WARNING):
        bot.run_bot()

    assert "job_queue недоступен" in caplog.text
    assert FakeApplication.last_instance.polling is not None


def test_run_bot_survives_scheduler_failure(monkeypatch, caplog):
    queue = FakeJobQueue()
    queue.fail_daily = True
    monkeypatch.setattr(FakeApplication, "job_queue", queue)
    monkeypatch.setattr(bot, "Application", FakeApplication)

    with caplog.at_level(logging.ERROR):
        bot.run_bot()

    assert "Не удалось запустить планировщик отчёта" in caplog.text
    assert len(queue.repeating) == 2


def test_error_handler_logs(monkeypatch, caplog):
    queue = FakeJobQueue()
    monkeypatch.setattr(FakeApplication, "job_queue", queue)
    monkeypatch.setattr(bot, "Application", FakeApplication)

    bot.run_bot()
    handler = FakeApplication.last_instance.error_handlers[0]
    context = FakeContext()
    context.error = RuntimeError("boom")

    with caplog.at_level(logging.ERROR):
        run(handler(None, context))

    assert "Необработанная ошибка при обработке обновления" in caplog.text
