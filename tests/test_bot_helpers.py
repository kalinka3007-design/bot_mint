import asyncio
import os

import pytest

os.environ.setdefault("TELEGRAM_TOKEN", "000000000:test-token")

import bot


class FakeMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, reply_markup=None, **kwargs):
        self.replies.append({"text": text, "markup": reply_markup})


class FakeUser:
    def __init__(self, user_id=1, username="user", first_name="Имя"):
        self.id = user_id
        self.username = username
        self.first_name = first_name


class FakeUpdate:
    def __init__(self, user_id=1):
        self.message = FakeMessage()
        self.effective_user = FakeUser(user_id)
        self.callback_query = None


class FakeContext:
    def __init__(self, args=None):
        self.args = args or []
        self.user_data = {}
        self.bot = None


def run(coro):
    return asyncio.run(coro)


def test_parse_price_takes_integer_part():
    assert bot.parse_price("1 500 / 2 000") == 1500
    assert bot.parse_price("2 500 ₽") == 2500
    assert bot.parse_price("без цены") == 0


def test_format_money_uses_spaces():
    assert bot.format_money(1500) == "1 500"
    assert bot.format_money(1234567) == "1 234 567"


def test_get_parent_short_name_known_and_fallback():
    assert bot.get_parent_short_name("laser") == "лазерную эпиляцию"
    assert bot.get_parent_short_name("custom") == "custom"


def test_telegram_service_visible_hides_configured_ids():
    assert bot._telegram_service_visible({"url": "https://dkd.su/1330084/s/20814603"}) is False
    assert bot._telegram_service_visible({"url": "https://dkd.su/1330084/s/21047026"}) is True


def test_find_service_by_callback():
    code, category = next(
        (code, category) for code, category in bot.BOOKING.items() if category.get("services")
    )

    service, parent_code, title = bot.find_service(f"srv:{code}:0")

    assert service == category["services"][0]
    assert parent_code == code
    assert title == category["title"]


def test_find_service_returns_empty_for_unknown_callback():
    assert bot.find_service("unknown:1") == (None, None, None)


def test_main_menu_keyboard_has_admin_stats_row(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)

    regular = bot.main_menu_keyboard(7)
    admin = bot.main_menu_keyboard(42)

    assert len(regular.inline_keyboard) == 7
    assert len(admin.inline_keyboard) == 8
    assert admin.inline_keyboard[-1][0].callback_data == "main:stats"


def test_build_report_contains_counters(monkeypatch):
    monkeypatch.setitem(bot.stats, "starts", 5)
    monkeypatch.setitem(bot.stats, "clicks", 7)
    monkeypatch.setitem(bot.stats, "categories", {"laser": 3})

    report = bot.build_report()

    assert "Открытий бота (/start): 5" in report
    assert "Нажатий кнопок: 7" in report
    assert "Лазерная эпиляция — 3" in report


def test_fmt_top_categories_without_data(monkeypatch):
    monkeypatch.setitem(bot.stats, "categories", {})

    assert bot.fmt_top_categories() == "— нет данных —"


@pytest.mark.parametrize(
    ("message", "expected_name", "expected_phone"),
    [
        ("Иван 89991234567", "Иван", "+79991234567"),
        ("Анна-Мария +7 999 123-45-67", "Анна Мария", "+79991234567"),
        ("+7 (999) 123-45-67", None, "+79991234567"),
        ("без контактов", "без контактов", None),
    ],
)
def test_parse_booking_contact_message(message, expected_name, expected_phone):
    name, phone = bot._parse_booking_contact_message(message)

    assert name == expected_name
    assert phone == expected_phone


def test_start_command_sends_main_menu(monkeypatch):
    monkeypatch.setattr(bot.stats_store, "save", lambda: None)
    update = FakeUpdate()
    context = FakeContext()

    run(bot.start_command(update, context))

    assert update.message.replies[-1]["text"] == bot.MAIN_TEXT
    assert len(update.message.replies[-1]["markup"].inline_keyboard) == 7


def test_cancel_command_clears_pending_state(monkeypatch):
    update = FakeUpdate()
    context = FakeContext()
    context.user_data["slot_master_id"] = "1"
    context.user_data["4h_selected"] = {"time": "10:00"}

    run(bot.cancel_command(update, context))

    assert context.user_data == {}
    assert update.message.replies[-1]["text"] == "Оформление записи отменено."


def test_stats_command_denies_non_admin(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    update = FakeUpdate(user_id=7)

    run(bot.stats_command(update, FakeContext()))

    assert update.message.replies[-1]["text"] == "У вас нет прав."


def test_stats_command_allows_admin(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)
    update = FakeUpdate(user_id=42)

    run(bot.stats_command(update, FakeContext()))

    assert "Отчёт по боту MintGlow" in update.message.replies[-1]["text"]
