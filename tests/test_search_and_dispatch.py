"""Поиск слотов и диспетчеризация callback-ов."""

import asyncio
import os
from datetime import date, timedelta

import pytest

os.environ.setdefault("TELEGRAM_TOKEN", "000000000:test-token")

import bot
import slot_finder
import stats_store
from slot_logic import SERVICE_BY_ID, _moscow_today


class FakeUser:
    def __init__(self, user_id=1, username="user", first_name="Имя"):
        self.id = user_id
        self.username = username
        self.first_name = first_name
        self.full_name = first_name


class FakeMessage:
    def __init__(self, text=""):
        self.text = text
        self.replies = []
        self.chat_id = 555

    async def reply_text(self, text, reply_markup=None, **kwargs):
        self.replies.append({"text": text, "markup": reply_markup})


class FakeQuery:
    def __init__(self, data, user_id=1):
        self.data = data
        self.from_user = FakeUser(user_id)
        self.answers = []
        self.edits = []
        self.message = FakeMessage()

    async def answer(self, text=None, *args, **kwargs):
        self.answers.append(text)

    async def edit_message_text(self, text, reply_markup=None, **kwargs):
        self.edits.append({"text": text, "markup": reply_markup})


class FakeBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id=None, text=None, **kwargs):
        self.sent.append({"chat_id": chat_id, "text": text})


class FakeUpdate:
    def __init__(self, data=None, user_id=1, text=""):
        self.callback_query = FakeQuery(data, user_id) if data is not None else None
        self.message = FakeMessage(text)
        self.effective_message = self.message
        self.effective_user = FakeUser(user_id)


class FakeContext:
    def __init__(self, args=None, user_data=None):
        self.args = args or []
        self.user_data = dict(user_data or {})
        self.bot = FakeBot()


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def no_stats_io(monkeypatch):
    monkeypatch.setattr(stats_store, "save", lambda: None)


# ==============================================
# ПОИСК ДНЕЙ
# ==============================================


def test_check_days_sorts_and_limits_days(monkeypatch):
    today = _moscow_today()

    async def fake_slots(service_ids, master_id, day):
        if day == today + timedelta(days=2):
            return ["10:00"]
        if day == today:
            return ["11:00"]
        return []

    monkeypatch.setattr(slot_finder.dikidi, "available_slots", fake_slots)

    days, had_error = run(slot_finder._check_days("21047026", "1"))

    assert had_error is False
    assert [d for d, _ in days] == [today, today + timedelta(days=2)]


def test_check_days_reports_dikidi_error(monkeypatch):
    async def fake_slots(service_ids, master_id, day):
        raise slot_finder.DikidiError("boom")

    monkeypatch.setattr(slot_finder.dikidi, "available_slots", fake_slots)

    days, had_error = run(slot_finder._check_days("21047026", "1", days_ahead=3))

    assert days == []
    assert had_error is True


# ==============================================
# МАСТЕРА ДЛЯ УСЛУГИ
# ==============================================


def test_masters_for_service_keeps_masters_with_service(monkeypatch):
    async def fake_masters():
        return {"1": "Алла", "2": "Мария"}

    async def fake_categories(mid):
        if mid == "1":
            return {"c1": {"services": {"21047026": "Лазер"}}}
        return {"c2": {"services": {"999": "Другое"}}}

    monkeypatch.setattr(slot_finder.dikidi, "get_masters", fake_masters)
    monkeypatch.setattr(slot_finder.dikidi, "get_service_categories", fake_categories)

    assert run(slot_finder._masters_for_service("21047026")) == {"1": "Алла"}


def test_masters_for_service_returns_empty_on_catalog_error(monkeypatch):
    async def fake_masters():
        raise slot_finder.DikidiError("boom")

    monkeypatch.setattr(slot_finder.dikidi, "get_masters", fake_masters)

    assert run(slot_finder._masters_for_service("21047026")) == {}


def test_masters_for_service_raises_when_asked(monkeypatch):
    async def fake_masters():
        raise slot_finder.DikidiError("boom")

    monkeypatch.setattr(slot_finder.dikidi, "get_masters", fake_masters)

    with pytest.raises(slot_finder.DikidiError):
        run(slot_finder._masters_for_service("21047026", raise_on_error=True))


def test_masters_for_service_skips_master_with_broken_catalog(monkeypatch):
    async def fake_masters():
        return {"1": "Алла", "2": "Мария"}

    async def fake_categories(mid):
        if mid == "1":
            raise slot_finder.DikidiError("boom")
        return {"c2": {"services": {"21047026": "Лазер"}}}

    monkeypatch.setattr(slot_finder.dikidi, "get_masters", fake_masters)
    monkeypatch.setattr(slot_finder.dikidi, "get_service_categories", fake_categories)

    assert run(slot_finder._masters_for_service("21047026")) == {"2": "Мария"}


def test_masters_for_service_filters_consultation_by_group(monkeypatch):
    async def fake_masters():
        return {"1": "Алла", "2": "Римма"}

    async def fake_categories(mid):
        if mid == "1":
            return {"c1": {"services": {"20897105": "Лазер", "23031703": "Консультация"}}}
        return {"c2": {"services": {"21047026": "Электро", "23031703": "Консультация"}}}

    monkeypatch.setattr(slot_finder.dikidi, "get_masters", fake_masters)
    monkeypatch.setattr(slot_finder.dikidi, "get_service_categories", fake_categories)

    # Из группы «Лазерная эпиляция» консультацию видит только тот, кто делает лазер.
    assert run(slot_finder._masters_for_service("23031703", group_code="laser")) == {"1": "Алла"}
    # Без группы — все, у кого услуга есть.
    assert run(slot_finder._masters_for_service("23031703")) == {"1": "Алла", "2": "Римма"}


@pytest.mark.parametrize(
    ("callback", "expected"),
    [
        ("srv:laser:0", "laser"),
        ("srv2:cosmetology:cos_care:1", "cosmetology"),
        ("srv3:cosmetology:cos_care:care_line:0", "cosmetology"),
        ("main:booking", None),
        ("slot:msrv_back", None),
        ("", None),
    ],
)
def test_group_code_from_callback(callback, expected):
    assert slot_finder._group_code_from_callback(callback) == expected


# ==============================================
# ПОИСК ПАР В 4 РУКИ
# ==============================================


MASTERS = {"1": "Алла", "2": "Мария"}


def test_search_range_returns_common_times(monkeypatch):
    today = _moscow_today()
    common_day = (today + timedelta(days=1)).isoformat()

    async def fake_dates(service_id, mid, d_start, d_end):
        return [common_day]

    async def fake_slots(service_id, mid, day):
        if mid == "1":
            return [date_time(10, 0), date_time(11, 0)]
        return [date_time(11, 0)]

    monkeypatch.setattr(slot_finder.dikidi, "get_dates", fake_dates)
    monkeypatch.setattr(slot_finder.dikidi, "available_slots", fake_slots)

    options, had_error = run(slot_finder._4h_search_range("21047026", MASTERS))

    assert had_error is False
    assert len(options) == 1
    assert options[0]["time"] == "11:00"
    assert options[0]["mid_a"] == "1"
    assert options[0]["mid_b"] == "2"


def test_search_range_reports_errors_and_no_common_dates(monkeypatch):
    async def fake_dates(service_id, mid, d_start, d_end):
        raise RuntimeError("boom")

    monkeypatch.setattr(slot_finder.dikidi, "get_dates", fake_dates)

    options, had_error = run(slot_finder._4h_search_range("21047026", MASTERS))

    assert options == []
    assert had_error is True


def date_time(hour, minute):
    from datetime import time

    return time(hour, minute)


def test_four_hands_search_requires_two_masters(monkeypatch):
    async def fake_masters(sid, **kwargs):
        return {"1": "Алла"}

    monkeypatch.setattr(slot_finder, "_masters_for_service", fake_masters)

    assert run(slot_finder._4h_search("1")) == ([], "not_enough_masters", 0)


def test_four_hands_search_reports_catalog_error(monkeypatch):
    async def fake_masters(sid, **kwargs):
        raise slot_finder.DikidiError("boom")

    monkeypatch.setattr(slot_finder, "_masters_for_service", fake_masters)

    assert run(slot_finder._4h_search("1")) == ([], "dikidi_error", 0)


def test_four_hands_search_extends_range_and_deduplicates(monkeypatch):
    today = _moscow_today().isoformat()
    later = (date.fromisoformat(today) + timedelta(days=31)).isoformat()

    def option(day):
        return {
            "mid_a": "1",
            "name_a": "Алла",
            "mid_b": "2",
            "name_b": "Мария",
            "date": day,
            "time": "10:00",
        }

    calls = []

    async def fake_range(base_sid, masters, days_from=0, days_to=None):
        calls.append((days_from, days_to))
        if days_from == 0:
            return [option(today)], False
        return [option(today), option(later)], False

    async def fake_masters(sid, **kwargs):
        return dict(MASTERS)

    monkeypatch.setattr(slot_finder, "_masters_for_service", fake_masters)
    monkeypatch.setattr(slot_finder, "_4h_search_range", fake_range)

    options, error, days = run(slot_finder._4h_search("1"))

    assert error is None
    assert days == slot_finder.DAYS_4H_EXTENDED
    assert [o["date"] for o in options] == [today, later]
    assert calls == [
        (0, slot_finder.DAYS_4H_INITIAL),
        (slot_finder.DAYS_4H_INITIAL, slot_finder.DAYS_4H_EXTENDED),
    ]


def test_four_hands_search_reports_error_when_nothing_found(monkeypatch):
    async def fake_masters(sid, **kwargs):
        return dict(MASTERS)

    async def fake_range(base_sid, masters, days_from=0, days_to=None):
        return [], True

    monkeypatch.setattr(slot_finder, "_masters_for_service", fake_masters)
    monkeypatch.setattr(slot_finder, "_4h_search_range", fake_range)

    assert run(slot_finder._4h_search("1")) == (
        [],
        "dikidi_error",
        slot_finder.DAYS_4H_EXTENDED,
    )


# ==============================================
# ДИСПЕТЧЕР УНИВЕРСАЛЬНЫХ CALLBACK-ОВ
# ==============================================


@pytest.mark.parametrize(
    ("data", "expected_fragment"),
    [
        ("main:prep", "Подготовка к эпиляции"),
        ("main:after", "Уход после эпиляции"),
        ("main:price", "Прайс-лист"),
        ("main:promo", "Акции и бонусы"),
        ("main:about", "О студии"),
        ("main:ask", "Задать вопрос"),
        ("main:booking", "С чего начнём?"),
    ],
)
def test_universal_callback_opens_menu_screens(data, expected_fragment):
    update = FakeUpdate(data)
    run(bot.universal_callback(update, FakeContext()))

    assert expected_fragment in update.callback_query.edits[-1]["text"]


def test_universal_callback_counts_clicks(monkeypatch):
    bumps = []
    monkeypatch.setattr(stats_store, "bump", lambda key: bumps.append(key))

    update = FakeUpdate("main:price")
    run(bot.universal_callback(update, FakeContext()))

    assert "clicks" in bumps


def test_universal_callback_denies_stats_for_regular_user(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)

    update = FakeUpdate("main:stats", user_id=7)
    run(bot.universal_callback(update, FakeContext()))

    assert update.callback_query.edits == []


def test_universal_callback_shows_stats_for_admin(monkeypatch):
    monkeypatch.setattr(bot, "ADMIN_ID", 42)

    update = FakeUpdate("main:stats", user_id=42)
    run(bot.universal_callback(update, FakeContext()))

    assert "Отчёт по боту MintGlow" in update.callback_query.edits[-1]["text"]


def test_universal_callback_routes_notify_triggers(monkeypatch):
    calls = []

    async def fake_notify(update, context, tag, extra="", kind="other"):
        calls.append((tag, kind))

    monkeypatch.setattr(bot, "notify_admin_button", fake_notify)

    update = FakeUpdate("notify:payment")
    run(bot.universal_callback(update, FakeContext()))

    assert calls == [("💳 ОПЛАТА", "other")]


def test_universal_callback_ignores_unknown_callback():
    update = FakeUpdate("nosuch:callback")
    run(bot.universal_callback(update, FakeContext()))

    assert update.callback_query.edits == []


def test_universal_callback_answers_query():
    update = FakeUpdate("main:menu")
    run(bot.universal_callback(update, FakeContext()))

    assert update.callback_query.answers == [None]


# ==============================================
# ДИСПЕТЧЕР SLOT CALLBACK-ОВ
# ==============================================


def test_slot_callback_answers_long_operations(monkeypatch):
    async def fake_masters():
        return {"1": "Алла"}

    monkeypatch.setattr(slot_finder.dikidi, "get_masters", fake_masters)

    update = FakeUpdate("slot:start")
    run(slot_finder.slot_callback(update, FakeContext()))

    assert update.callback_query.answers == ["⏳ Ищу свободные окна…"]


def test_slot_callback_answers_short_operations_silently():
    update = FakeUpdate("slot:noop")
    run(slot_finder.slot_callback(update, FakeContext()))

    assert update.callback_query.answers == [None]
    assert update.callback_query.edits == []


def test_slot_callback_unknown_action_is_ignored():
    update = FakeUpdate("slot:unknown")
    run(slot_finder.slot_callback(update, FakeContext()))

    assert update.callback_query.edits == []


def test_slot_callback_swallows_handler_errors(monkeypatch):
    async def broken(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(slot_finder, "slot_show_masters", broken)

    update = FakeUpdate("slot:back:masters")
    run(slot_finder.slot_callback(update, FakeContext()))

    assert update.callback_query.edits == []


# ==============================================
# DEEP-LINK
# ==============================================


def test_deeplink_slots_reports_unknown_service():
    update = FakeUpdate(text="")
    run(bot._deeplink_slots(update, FakeContext(), "000"))

    assert "Услуга не найдена" in update.message.replies[-1]["text"]


def test_deeplink_slots_lists_masters(monkeypatch):
    sid = next(iter(SERVICE_BY_ID))

    async def fake_masters(sid, **kwargs):
        return {"1": "Алла"}

    monkeypatch.setattr(bot, "_masters_for_service", fake_masters)

    update = FakeUpdate(text="")
    context = FakeContext()
    run(bot._deeplink_slots(update, context, sid))

    assert "Выберите мастера:" in update.message.replies[-1]["text"]
    assert context.user_data["slot_msrv_sid"] == sid


def test_deeplink_slots_reports_missing_masters(monkeypatch):
    sid = next(iter(SERVICE_BY_ID))

    async def fake_masters(sid, **kwargs):
        return {}

    monkeypatch.setattr(bot, "_masters_for_service", fake_masters)

    update = FakeUpdate(text="")
    run(bot._deeplink_slots(update, FakeContext(), sid))

    assert "ни один мастер" in update.message.replies[-1]["text"]


def test_deeplink_four_hands_reports_unknown_service():
    update = FakeUpdate(text="")
    run(bot._deeplink_4hands(update, FakeContext(), "4hands_nosuch"))

    assert "Услуга не найдена" in update.message.replies[-1]["text"]


def test_deeplink_four_hands_without_options_points_to_admin(monkeypatch):
    async def fake_search(base_sid):
        return [], "no_slots", 37

    monkeypatch.setattr(bot, "_4h_search", fake_search)

    update = FakeUpdate(text="")
    run(bot._deeplink_4hands(update, FakeContext(), "4hands_2h"))

    reply = update.message.replies[-1]
    assert "нет подходящих вариантов" in reply["text"]
    assert reply["markup"] is not None


def test_deeplink_four_hands_lists_pairs(monkeypatch):
    options = [
        {
            "mid_a": "1",
            "name_a": "Алла",
            "mid_b": "2",
            "name_b": "Мария",
            "date": "2026-12-20",
            "time": "10:00",
        }
    ]

    async def fake_search(base_sid):
        return options, None, 30

    monkeypatch.setattr(bot, "_4h_search", fake_search)

    update = FakeUpdate(text="")
    context = FakeContext()
    run(bot._deeplink_4hands(update, context, "4hands_2h"))

    assert "Найдено вариантов: 1" in update.message.replies[-1]["text"]
    assert context.user_data["4h_all_options"] == options


def test_start_command_with_slots_deeplink(monkeypatch):
    sid = next(iter(SERVICE_BY_ID))

    async def fake_masters(sid, **kwargs):
        return {"1": "Алла"}

    monkeypatch.setattr(bot, "_masters_for_service", fake_masters)

    update = FakeUpdate(text="")
    context = FakeContext(args=[f"slots_{sid}"])
    run(bot.start_command(update, context))

    assert update.message.replies[-1]["text"] != bot.MAIN_TEXT


def test_start_command_with_four_hands_deeplink(monkeypatch):
    async def fake_search(base_sid):
        return [], "not_enough_masters", 0

    monkeypatch.setattr(bot, "_4h_search", fake_search)

    update = FakeUpdate(text="")
    context = FakeContext(args=["4hands_2h"])
    run(bot.start_command(update, context))

    assert "недостаточно мастеров" in update.message.replies[-1]["text"]
