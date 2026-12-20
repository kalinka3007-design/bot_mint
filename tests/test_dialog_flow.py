"""Обработчики диалога записи: сбор контактов, экраны дат/времени, создание записи."""

import asyncio
import os
from datetime import date, datetime, time

import pytest

os.environ.setdefault("TELEGRAM_TOKEN", "000000000:test-token")

import bot
import slot_finder
import stats_store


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
    def __init__(self, data):
        self.data = data
        self.from_user = FakeUser()
        self.edits = []
        self.message = FakeMessage()

    async def answer(self, *args, **kwargs):
        return None

    async def edit_message_text(self, text, reply_markup=None, **kwargs):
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
    def __init__(self, data=None, user_id=1, text=""):
        self.callback_query = FakeQuery(data) if data is not None else None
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


def last_text(update):
    return update.message.replies[-1]["text"]


def edited_text(update):
    return update.callback_query.edits[-1]["text"]


@pytest.fixture(autouse=True)
def no_stats_io(monkeypatch):
    monkeypatch.setattr(stats_store, "save", lambda: None)


BOOKING = {
    "master_id": "1",
    "master_name": "Алла",
    "service_ids": ["21047026"],
    "service_name": "Лазерная эпиляция",
    "date": "2026-12-20",
    "time": "10:00",
    "duration_minutes": 30,
}


def pending_state(**overrides):
    state = {
        "pending_bookings": [BOOKING],
        "client_name": "Анна",
        "client_phone": "+79991234567",
        "pending_booking_kind": "regular",
        "pending_booking_attempt_id": "attempt-1",
        "awaiting": None,
    }
    state.update(overrides)
    return state


class Registration:
    def __init__(self, registered=True, conflict=False, duplicate=False, error_type=None):
        self.registered = registered
        self.conflict = conflict
        self.duplicate = duplicate
        self.error_type = error_type


class Result:
    def __init__(self, record_id="777"):
        self.record_id = record_id


class Item:
    def __init__(self, booking, success, result=None):
        self.booking = booking
        self.success = success
        self.result = result if result is not None else Result()


class Operation:
    def __init__(self, items, journal_saved=True):
        self.items = items
        self.success_count = sum(1 for item in items if item.success)
        self.total = len(items)
        self.journal_saved = journal_saved


# ==============================================
# СБОР КОНТАКТОВ
# ==============================================


def test_handle_message_collects_name_then_phone(monkeypatch):
    calls = []

    async def fake_process(update, context, admin_id=None):
        calls.append(admin_id)

    monkeypatch.setattr(slot_finder, "_process_pending_bookings", fake_process)

    update = FakeUpdate(text="Анна +7 999 123-45-67")
    context = FakeContext(user_data={"awaiting": "client_name"})

    run(bot.handle_message(update, context))

    assert context.user_data["client_name"] == "Анна"
    assert context.user_data["client_phone"] == "+79991234567"
    assert context.user_data["awaiting"] is None
    assert calls == [bot.ADMIN_ID]


def test_handle_message_asks_for_phone_after_name(monkeypatch):
    update = FakeUpdate(text="Анна")
    context = FakeContext(user_data={"awaiting": "client_name"})

    run(bot.handle_message(update, context))

    assert context.user_data["awaiting"] == "client_phone"
    assert "Укажите номер телефона" in last_text(update)


def test_handle_message_keeps_known_phone_and_asks_for_name():
    update = FakeUpdate(text="+7 999 123-45-67")
    context = FakeContext(user_data={"awaiting": "client_name"})

    run(bot.handle_message(update, context))

    assert context.user_data["client_phone"] == "+79991234567"
    assert "укажите ваше имя" in last_text(update)


def test_handle_message_reports_unrecognised_contacts():
    update = FakeUpdate(text="???")
    context = FakeContext(user_data={"awaiting": "client_name"})

    run(bot.handle_message(update, context))

    assert "Не удалось распознать данные" in last_text(update)
    assert context.user_data["awaiting"] == "client_name"


def test_handle_message_accepts_phone_only_step(monkeypatch):
    calls = []

    async def fake_process(update, context, admin_id=None):
        calls.append(admin_id)

    monkeypatch.setattr(slot_finder, "_process_pending_bookings", fake_process)

    update = FakeUpdate(text="+7 999 123-45-67")
    context = FakeContext(user_data={"awaiting": "client_phone", "client_name": "Анна"})

    run(bot.handle_message(update, context))

    assert context.user_data["client_phone"] == "+79991234567"
    assert context.user_data["awaiting"] is None
    assert calls == [bot.ADMIN_ID]


def test_handle_message_rejects_bad_phone():
    update = FakeUpdate(text="не номер")
    context = FakeContext(user_data={"awaiting": "client_phone"})

    run(bot.handle_message(update, context))

    assert "Не удалось распознать номер" in last_text(update)
    assert context.user_data["awaiting"] == "client_phone"


# ==============================================
# МАРШРУТИЗАЦИЯ ТЕКСТА
# ==============================================


def test_handle_message_routes_booking_request_and_counts_funnel(monkeypatch):
    bumps = []
    monkeypatch.setattr(stats_store, "bump", lambda key: bumps.append(key))

    update = FakeUpdate(text="хочу записаться")
    run(bot.handle_message(update, FakeContext()))

    assert "С чего начнём?" in last_text(update)
    assert bumps == ["funnel.booking_choice"]


def test_handle_message_routes_price_request_without_funnel_counter(monkeypatch):
    bumps = []
    monkeypatch.setattr(stats_store, "bump", lambda key: bumps.append(key))

    update = FakeUpdate(text="прайс")
    run(bot.handle_message(update, FakeContext()))

    assert "Прайс-лист" in last_text(update)
    assert bumps == []


def test_handle_message_ignores_blank_text():
    update = FakeUpdate(text="   ")
    run(bot.handle_message(update, FakeContext()))

    assert update.message.replies == []


@pytest.mark.parametrize(
    ("sent", "expected"), [(True, "передал ваш вопрос"), (False, "будет передан")]
)
def test_handle_message_falls_back_to_admin(monkeypatch, sent, expected):
    async def fake_notify(update, context, tag="", extra=""):
        return sent

    monkeypatch.setattr(bot, "notify_admin", fake_notify)

    update = FakeUpdate(text="привет")
    run(bot.handle_message(update, FakeContext()))

    assert expected in last_text(update)


# ==============================================
# СОЗДАНИЕ ЗАПИСИ
# ==============================================


def patch_registration(monkeypatch, registration=None, operation=None):
    monkeypatch.setattr(
        slot_finder, "register_booking", lambda **kwargs: registration or Registration()
    )
    monkeypatch.setattr(
        slot_finder,
        "execute_registered_booking",
        lambda **kwargs: operation or Operation([Item(BOOKING, True)]),
    )


def test_pending_bookings_success_clears_dialog_state(monkeypatch):
    patch_registration(monkeypatch)

    update = FakeUpdate(text="ok")
    context = FakeContext(user_data=pending_state())

    run(slot_finder._process_pending_bookings(update, context, admin_id=42))

    assert "Создаю и проверяю запись" in update.message.replies[0]["text"]
    assert "Запись подтверждена" in last_text(update)
    assert "pending_bookings" not in context.user_data
    assert context.user_data["booking_in_progress"] is False
    assert context.bot.sent[0]["chat_id"] == 42


def test_pending_bookings_counts_four_hands_completion(monkeypatch):
    bumps = []
    monkeypatch.setattr(stats_store, "bump", lambda key: bumps.append(key))
    second = {**BOOKING, "master_id": "2", "master_name": "Мария"}
    patch_registration(monkeypatch, operation=Operation([Item(BOOKING, True), Item(second, True)]))

    update = FakeUpdate(text="ok")
    context = FakeContext(user_data=pending_state(pending_booking_kind="4hands"))

    run(slot_finder._process_pending_bookings(update, context))

    assert bumps == ["funnel.4hands_completed"]


@pytest.mark.parametrize(
    ("operation", "kind"),
    [
        (Operation([Item(BOOKING, True), Item({**BOOKING, "master_id": "2"}, False)]), "4hands"),
        (Operation([Item(BOOKING, False), Item(BOOKING, False)]), "4hands"),
        (Operation([Item(BOOKING, True), Item(BOOKING, True)], journal_saved=False), "4hands"),
        (Operation([Item(BOOKING, True)]), "regular"),
    ],
)
def test_pending_bookings_does_not_count_incomplete_four_hands(monkeypatch, operation, kind):
    bumps = []
    monkeypatch.setattr(stats_store, "bump", lambda key: bumps.append(key))
    monkeypatch.setattr(slot_finder, "register_booking", lambda **kwargs: Registration())
    monkeypatch.setattr(slot_finder, "execute_registered_booking", lambda **kwargs: operation)

    update = FakeUpdate(text="ok")
    context = FakeContext(user_data=pending_state(pending_booking_kind=kind))

    run(slot_finder._process_pending_bookings(update, context))

    assert "funnel.4hands_completed" not in bumps


@pytest.mark.parametrize(
    ("registration", "expected"),
    [
        (Registration(registered=False, conflict=True), "время уже занято"),
        (Registration(registered=False, duplicate=True), "уже была отправлена"),
        (Registration(registered=False, error_type="OperationalError"), "Не удалось безопасно"),
    ],
)
def test_pending_bookings_report_registration_failure(monkeypatch, registration, expected):
    monkeypatch.setattr(slot_finder, "register_booking", lambda **kwargs: registration)
    monkeypatch.setattr(
        slot_finder,
        "execute_registered_booking",
        lambda **kwargs: pytest.fail("DiKidi не должен вызываться"),
    )

    update = FakeUpdate(text="ok")
    context = FakeContext(user_data=pending_state())

    run(slot_finder._process_pending_bookings(update, context, admin_id=42))

    assert expected in last_text(update)
    assert context.bot.sent == []
    assert context.user_data["booking_in_progress"] is False


def test_pending_bookings_requires_contacts(monkeypatch):
    monkeypatch.setattr(
        slot_finder, "register_booking", lambda **kwargs: pytest.fail("база не должна вызываться")
    )

    update = FakeUpdate(text="ok")
    context = FakeContext(user_data={"pending_bookings": [BOOKING]})

    run(slot_finder._process_pending_bookings(update, context))

    assert "Не хватает данных для записи" in last_text(update)


def test_pending_bookings_ignores_second_attempt(monkeypatch):
    monkeypatch.setattr(slot_finder, "register_booking", lambda **kwargs: pytest.fail("дубль"))

    update = FakeUpdate(text="ok")
    context = FakeContext(user_data=pending_state(booking_in_progress=True))

    run(slot_finder._process_pending_bookings(update, context))

    assert "Запись уже обрабатывается" in last_text(update)


def test_pending_bookings_survives_admin_notification_failure(monkeypatch):
    patch_registration(monkeypatch)

    update = FakeUpdate(text="ok")
    context = FakeContext(user_data=pending_state(), fail_bot=True)

    run(slot_finder._process_pending_bookings(update, context, admin_id=42))

    assert "Запись подтверждена" in last_text(update)


# ==============================================
# ЭКРАН ВРЕМЕНИ
# ==============================================


def test_show_times_sets_day_and_lists_slots(monkeypatch):
    bumps = []
    monkeypatch.setattr(stats_store, "bump", lambda key: bumps.append(key))

    async def fake_slots(sid, mid, day):
        return [time(10, 0), time(10, 30)]

    monkeypatch.setattr(slot_finder.dikidi, "available_slots", fake_slots)

    update = FakeUpdate("slot:date:2026-12-20")
    context = FakeContext(
        user_data={
            "slot_service_id": "21047026",
            "slot_master_id": "1",
            "slot_master_name": "Алла",
            "slot_service_name": "Лазерная эпиляция",
        }
    )

    run(slot_finder.slot_show_times(update, context))

    assert "Выберите удобное время:" in edited_text(update)
    assert bumps == ["funnel.times_shown"]


def test_show_times_reports_dikidi_error(monkeypatch):
    async def fake_slots(sid, mid, day):
        raise slot_finder.DikidiError("boom")

    monkeypatch.setattr(slot_finder.dikidi, "available_slots", fake_slots)

    update = FakeUpdate("slot:date:2026-12-20")
    context = FakeContext(user_data={"slot_service_id": "1", "slot_master_id": "2"})

    run(slot_finder.slot_show_times(update, context))

    assert "Попробуйте проверить ещё раз" in edited_text(update)


def test_show_times_reports_empty_day(monkeypatch):
    async def fake_slots(sid, mid, day):
        return []

    monkeypatch.setattr(slot_finder.dikidi, "available_slots", fake_slots)

    update = FakeUpdate("slot:date:2026-12-20")
    context = FakeContext(user_data={"slot_service_id": "1", "slot_master_id": "2"})

    run(slot_finder.slot_show_times(update, context))

    assert "свободных окон не осталось" in edited_text(update)


def test_show_times_requires_session():
    update = FakeUpdate("slot:date:2026-12-20")

    run(slot_finder.slot_show_times(update, FakeContext()))

    assert "Сессия устарела" in edited_text(update)


def test_show_times_with_broken_date_returns_to_masters(monkeypatch):
    async def fake_masters():
        return {"1": "Алла"}

    monkeypatch.setattr(slot_finder.dikidi, "get_masters", fake_masters)

    update = FakeUpdate("slot:date:not-a-date")
    run(slot_finder.slot_show_times(update, FakeContext()))

    assert "Выбери специалиста:" in edited_text(update)


# ==============================================
# ЭКРАН ДАТ
# ==============================================


def render_dates(days, had_error=False, back_cb="slot:back:masters"):
    query = FakeQuery("slot:back:dates")
    context = FakeContext()
    run(
        slot_finder._render_dates(
            query,
            context,
            days,
            {"name": "Лазерная эпиляция", "price": "3 000 ₽"},
            "Алла",
            back_cb,
            had_error=had_error,
        )
    )
    return context, query.edits[-1]["text"]


def test_render_dates_lists_days(monkeypatch):
    bumps = []
    monkeypatch.setattr(stats_store, "bump", lambda key: bumps.append(key))

    _context, text = render_dates([(date(2026, 12, 20), [time(10, 0)])])

    assert "Выберите дату:" in text
    assert bumps == ["funnel.dates_shown"]


def test_render_dates_counts_empty_month(monkeypatch):
    bumps = []
    monkeypatch.setattr(stats_store, "bump", lambda key: bumps.append(key))

    _context, text = render_dates([])

    assert "свободных окон нет" in text
    assert bumps == ["funnel.dates_shown", "funnel.no_slots_30days"]


def test_render_dates_does_not_count_empty_month_on_error(monkeypatch):
    bumps = []
    monkeypatch.setattr(stats_store, "bump", lambda key: bumps.append(key))

    _context, text = render_dates([], had_error=True)

    assert "Не удалось получить расписание" in text
    assert bumps == ["funnel.dates_shown"]


# ==============================================
# ВЫБОР ВРЕМЕНИ
# ==============================================


def choose_time(monkeypatch, duration=30, user_data=None, available=("10:00", "11:00")):
    asked = []

    async def fake_duration(master_id, service_id):
        if isinstance(duration, Exception):
            raise duration
        return duration

    async def fake_ask(update, context, bookings, booking_kind="regular"):
        asked.append((bookings, booking_kind))

    async def fake_available(service_ids, master_id, target_date, *, use_cache=True):
        if isinstance(available, Exception):
            raise available
        return [datetime(2026, 12, 20, int(t[:2]), int(t[3:])) for t in available]

    monkeypatch.setattr(slot_finder, "_get_service_duration_minutes", fake_duration)
    monkeypatch.setattr(slot_finder, "_ask_client_and_book", fake_ask)
    monkeypatch.setattr(slot_finder.dikidi, "available_slots", fake_available)

    update = FakeUpdate("slot:time:2026-12-20:10:00")
    context = FakeContext(
        user_data=user_data
        if user_data is not None
        else {
            "slot_service_id": "21047026",
            "slot_master_id": "1",
            "slot_master_name": "Алла",
            "slot_service_name": "Лазерная эпиляция",
        }
    )

    run(slot_finder.slot_choose_time(update, context))
    return update, context, asked


def test_choose_time_builds_booking_with_duration(monkeypatch):
    update, context, asked = choose_time(monkeypatch, duration=45)

    assert len(asked) == 1
    bookings, kind = asked[0]
    assert kind == "regular"
    assert bookings[0]["duration_minutes"] == 45
    assert bookings[0]["date"] == "2026-12-20"
    assert bookings[0]["service_ids"] == ["21047026"]


def test_choose_time_reports_duration_failure(monkeypatch):
    update, _context, asked = choose_time(monkeypatch, duration=slot_finder.DikidiError("boom"))

    assert "Не удалось проверить длительность" in edited_text(update)
    assert asked == []


def test_choose_time_rechecks_and_stops_when_taken(monkeypatch):
    """Время заняли между показом экрана и нажатием: контакты не спрашиваем."""
    update, _context, asked = choose_time(monkeypatch, available=("11:00", "12:00"))

    assert "только что заняли" in edited_text(update)

    buttons = update.callback_query.edits[-1]["markup"].inline_keyboard
    offered = [button.callback_data for row in buttons for button in row]
    assert "slot:time:2026-12-20:11:00" in offered
    assert "slot:time:2026-12-20:12:00" in offered
    assert asked == []


def test_choose_time_tells_when_day_has_no_slots_left(monkeypatch):
    update, _context, asked = choose_time(monkeypatch, available=())

    assert "свободных окон больше не осталось" in edited_text(update)
    assert asked == []


def test_choose_time_books_when_recheck_fails(monkeypatch):
    """Проверить не удалось — не мешаем записи, конфликт поймает защита."""
    _update, _context, asked = choose_time(
        monkeypatch, available=slot_finder.DikidiError("network")
    )

    assert len(asked) == 1


def test_choose_time_requires_full_session(monkeypatch):
    update, _context, asked = choose_time(monkeypatch, user_data={"slot_service_id": "1"})

    assert "Сессия устарела" in edited_text(update)
    assert asked == []


def test_choose_time_rejects_broken_callback(monkeypatch):
    update = FakeUpdate("slot:time:2026-12-20")
    run(slot_finder.slot_choose_time(update, FakeContext()))

    assert "Некорректный выбор" in edited_text(update)


# ==============================================
# ДРУГОЙ МАСТЕР И КАРТОЧКА МАСТЕРА
# ==============================================

SID = "21047026"


def _booking_user_data(**extra):
    data = {
        "slot_service_id": SID,
        "slot_master_id": "1",
        "slot_master_name": "Алла",
        "slot_service_name": "Лазерная эпиляция",
    }
    data.update(extra)
    return data


def test_other_masters_lists_only_others(monkeypatch):
    async def fake_masters(sid, *, raise_on_error=False, group_code=None):
        return {"1": "Алла", "2": "Мария"}

    monkeypatch.setattr(slot_finder, "_masters_for_service", fake_masters)

    update = FakeUpdate("slot:om")
    context = FakeContext(user_data=_booking_user_data())

    run(slot_finder.slot_other_masters(update, context))

    offered = [
        button.callback_data
        for row in update.callback_query.edits[-1]["markup"].inline_keyboard
        for button in row
    ]
    assert "slot:om:2" in offered
    assert "slot:om:1" not in offered


def test_other_masters_reports_when_nobody_else(monkeypatch):
    async def fake_masters(sid, *, raise_on_error=False, group_code=None):
        return {"1": "Алла"}

    monkeypatch.setattr(slot_finder, "_masters_for_service", fake_masters)

    update = FakeUpdate("slot:om")
    run(slot_finder.slot_other_masters(update, FakeContext(user_data=_booking_user_data())))

    assert "Других мастеров" in edited_text(update)


def test_pick_other_master_keeps_service_and_changes_master(monkeypatch):
    async def fake_cats(mid):
        return {"cat": {"name": "Лазер", "services": {SID: {"id": SID, "name": "Лазерная"}}}}

    rendered = []

    async def fake_dates(q, context):
        rendered.append(context.user_data["slot_master_name"])

    monkeypatch.setattr(slot_finder.dikidi, "get_service_categories", fake_cats)
    monkeypatch.setattr(slot_finder, "_render_dates_from_state", fake_dates)

    context = FakeContext(user_data=_booking_user_data(slot_om_masters={"2": "Мария"}))
    update = FakeUpdate("slot:om:2")

    run(slot_finder.slot_pick_other_master(update, context))

    assert rendered == ["Мария"]
    assert context.user_data["slot_master_id"] == "2"
    assert context.user_data["slot_service_id"] == SID
    assert "slot_om_masters" not in context.user_data


def test_open_master_booking_finds_master_by_name(monkeypatch):
    async def fake_get_masters():
        return {"4157128": "Третяк Алена", "2893618": "Кузнецова Алла"}

    opened = []

    async def fake_tree(update, context, mid, name):
        opened.append((mid, name))

    monkeypatch.setattr(slot_finder.dikidi, "get_masters", fake_get_masters)
    monkeypatch.setattr(slot_finder, "_open_master_tree", fake_tree)

    update = FakeUpdate("mb:alena")
    run(slot_finder.open_master_booking(update, FakeContext(), "алена"))

    assert opened == [("4157128", "Третяк Алена")]


def test_open_master_booking_falls_back_to_all_masters(monkeypatch):
    async def fake_get_masters():
        return {"4157128": "Третяк Алена"}

    listed = []

    async def fake_show(update, context):
        listed.append(True)

    monkeypatch.setattr(slot_finder.dikidi, "get_masters", fake_get_masters)
    monkeypatch.setattr(slot_finder, "slot_show_masters", fake_show)

    run(slot_finder.open_master_booking(FakeUpdate("mb:nobody"), FakeContext(), "никого"))

    assert listed == [True]


# ==============================================
# ЗАПИСЬ В 4 РУКИ
# ==============================================


OPTION = {
    "mid_a": "1",
    "name_a": "Алла",
    "mid_b": "2",
    "name_b": "Мария",
    "date": "2026-12-20",
    "time": "10:00",
}


def book_four_hands(monkeypatch, durations=(120, 120)):
    asked = []

    async def fake_duration(master_id, service_id):
        return durations[0] if master_id == "1" else durations[1]

    async def fake_ask(update, context, bookings, booking_kind="regular"):
        asked.append((bookings, booking_kind))

    monkeypatch.setattr(slot_finder, "_get_service_duration_minutes", fake_duration)
    monkeypatch.setattr(slot_finder, "_ask_client_and_book", fake_ask)

    update = FakeUpdate("slot:4h_book")
    context = FakeContext(
        user_data={
            "4h_selected": OPTION,
            "4h_service_name": "Электроэпиляция в 4 руки",
            "4h_virtual": "4hands_2h",
        }
    )

    run(slot_finder.slot_4h_book(update, context))
    return update, asked


def test_four_hands_booking_creates_two_records(monkeypatch):
    _update, asked = book_four_hands(monkeypatch)

    assert len(asked) == 1
    bookings, kind = asked[0]
    assert kind == "4hands"
    assert [b["master_id"] for b in bookings] == ["1", "2"]
    assert all(b["duration_minutes"] == 120 for b in bookings)


def test_four_hands_booking_rejects_different_durations(monkeypatch):
    update, asked = book_four_hands(monkeypatch, durations=(120, 90))

    assert asked == []
    assert "четыре руки не выполнена" in edited_text(update)


def test_four_hands_booking_requires_selection():
    update = FakeUpdate("slot:4h_book")
    run(slot_finder.slot_4h_book(update, FakeContext()))

    assert "Сессия устарела" in edited_text(update)
