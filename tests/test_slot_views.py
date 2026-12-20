"""Экраны записи по слотам: тексты и кнопки без DiKidi и Telegram-обновлений."""

import os
from datetime import date, time

import pytest

os.environ.setdefault("TELEGRAM_TOKEN", "000000000:test-token")

import slot_views
from slot_logic import SERVICE_PATH, VIRTUAL_SERVICES


def callbacks(rows):
    return [
        button.callback_data for row in rows for button in row if button.callback_data is not None
    ]


def labels(rows):
    return [button.text for row in rows for button in row]


def urls(rows):
    return [button.url for row in rows for button in row if button.url]


def option(index=0, mid_a="1", name_a="Алла", mid_b="2", name_b="Мария"):
    return {
        "mid_a": mid_a,
        "name_a": name_a,
        "mid_b": mid_b,
        "name_b": name_b,
        "date": f"2026-12-{20 + index:02d}",
        "time": f"{10 + index:02d}:00",
    }


OPTIONS = [
    option(0),
    option(1, mid_a="1", name_a="Алла", mid_b="3", name_b="Алёна"),
    option(2, mid_a="2", name_a="Мария", mid_b="3", name_b="Алёна"),
]

SERVICE_NAME = "Электроэпиляция в 4 руки (2 часа)"


def four_hands_screen(**overrides):
    params = {
        "options": OPTIONS,
        "all_options": OPTIONS,
        "service_name": SERVICE_NAME,
        "filter_mid": None,
        "filter_reason": None,
        "context_name": "",
        "searched_days": 30,
        "has_tree": False,
    }
    params.update(overrides)
    return slot_views.four_hands_list_screen(**params)


# ==============================================
# ФИЛЬТР ПАР
# ==============================================


def test_filterable_masters_collects_both_sides():
    masters = slot_views.filterable_masters(OPTIONS)

    assert masters == {"1": "Алла", "2": "Мария", "3": "Алёна"}


def test_filtered_options_without_filter_returns_everything():
    assert slot_views.filtered_options(OPTIONS, None) == OPTIONS


def test_filtered_options_keeps_pairs_with_master():
    filtered = slot_views.filtered_options(OPTIONS, "3")

    assert len(filtered) == 2
    assert all("3" in (o["mid_a"], o["mid_b"]) for o in filtered)


# ==============================================
# СПИСОК ПАР
# ==============================================


def test_four_hands_list_shows_every_pair_with_date():
    text, rows = four_hands_screen()

    assert "Найдено вариантов: 3 (на 3 датах)" in text
    assert "1. Алла + Мария — вс 20.12 в 10:00" in text
    assert callbacks(rows)[:3] == ["slot:4h_pick:0", "slot:4h_pick:1", "slot:4h_pick:2"]
    assert callbacks(rows)[-2:] == ["book:start_services", "main:menu"]


def test_four_hands_list_mentions_extended_search():
    text, _rows = four_hands_screen(searched_days=37, all_options=OPTIONS[:1])

    assert "Поиск расширен на 37 дней." in text


def test_four_hands_list_omits_extension_notice_when_full():
    text, _rows = four_hands_screen(all_options=OPTIONS + [option(i) for i in range(3, 12)])

    assert "Поиск расширен" not in text


def test_four_hands_list_with_context_filter_explains_pairs():
    text, rows = four_hands_screen(
        options=slot_views.filtered_options(OPTIONS, "1"),
        filter_mid="1",
        filter_reason="context",
        context_name="Алла",
    )

    assert "👩 Мастер: Алла" in text
    assert "Нажмите «🔍 Показать все пары», если хотите увидеть других." in text
    assert "slot:4h_filter:all" in callbacks(rows)
    assert not any(cb.startswith("slot:4h_filter:1") for cb in callbacks(rows))


def test_four_hands_list_with_manual_filter_names_master():
    text, rows = four_hands_screen(
        options=slot_views.filtered_options(OPTIONS, "3"),
        filter_mid="3",
        filter_reason=None,
    )

    assert "👩 Фильтр: только с Алёна" in text
    assert "Нажмите «🔍 Показать все пары», чтобы увидеть всех." in text
    assert callbacks(rows)[-3] == "slot:4h_filter:all"


def test_four_hands_list_offers_master_filter_buttons():
    _text, rows = four_hands_screen()

    assert "slot:4h_filter:1" in callbacks(rows)
    assert "slot:4h_filter:3" in callbacks(rows)
    assert len([cb for cb in callbacks(rows) if cb.startswith("slot:4h_filter:")]) == 3


def test_four_hands_list_back_depends_on_master_tree():
    _text, without_tree = four_hands_screen()
    _text, with_tree = four_hands_screen(has_tree=True)

    assert "book:start_services" in callbacks(without_tree)
    assert "slot:back:cats" in callbacks(with_tree)


def test_four_hands_pick_buttons_are_grouped_in_threes():
    options = [option(i) for i in range(7)]

    _text, rows = four_hands_screen(options=options, all_options=options)
    pick_rows = [cb for cb in callbacks(rows) if cb.startswith("slot:4h_pick:")]

    assert pick_rows == [f"slot:4h_pick:{i}" for i in range(7)]
    assert len(rows[0]) == 3
    assert len(rows[2]) == 1


# ==============================================
# ПОДТВЕРЖДЕНИЕ ПАРЫ
# ==============================================


def test_four_hands_confirm_screen_shows_both_masters_and_time():
    text, rows = slot_views.four_hands_confirm_screen(OPTIONS[0], SERVICE_NAME)

    assert "Мастера: Алла и Мария" in text
    assert "20.12.2026" in text
    assert "Время: 10:00" in text
    assert callbacks(rows) == ["slot:4h_book", "slot:4h_back:list", "main:menu"]
    assert SERVICE_NAME in text


# ==============================================
# НЕТ ВАРИАНТОВ
# ==============================================


def test_four_hands_no_options_for_missing_masters():
    text, rows = slot_views.four_hands_no_options_screen(
        "4hands_2h", "not_enough_masters", has_tree=False
    )

    assert "недостаточно мастеров" in text
    assert urls(rows)
    assert callbacks(rows) == ["book:start_services", "main:menu"]


def test_four_hands_no_options_for_dikidi_error_offers_retry():
    text, rows = slot_views.four_hands_no_options_screen("4hands_2h", "dikidi_error", has_tree=True)

    assert "не удалось получить расписание DiKidi" in text
    assert callbacks(rows)[0] == "slot:4h_start:4hands_2h"
    assert callbacks(rows)[-2] == "slot:back:cats"


def test_four_hands_no_options_three_hours_suggests_two_hours():
    text, rows = slot_views.four_hands_no_options_screen("4hands_3h", "no_slots", has_tree=False)

    assert "На 3 часа не нашлось времени" in text
    assert "slot:4h_start:4hands_2h" in callbacks(rows)


def test_four_hands_no_options_two_hours_does_not_suggest_itself():
    text, rows = slot_views.four_hands_no_options_screen("4hands_2h", "no_slots", has_tree=False)

    assert "На ближайшие 37 дней нет подходящих вариантов." in text
    assert "slot:4h_start:4hands_2h" not in callbacks(rows)


def test_four_hands_no_options_unknown_code_uses_default_name():
    text, _rows = slot_views.four_hands_no_options_screen("nosuch", "no_slots", has_tree=False)

    assert "Электроэпиляция в 4 руки" in text


# ==============================================
# ВЕТКА «СНАЧАЛА МАСТЕР»
# ==============================================


def test_masters_screen_lists_every_master():
    text, rows = slot_views.masters_screen({"1": "Алла", "2": "Мария"})

    assert "Выбери специалиста:" in text
    assert callbacks(rows) == ["slot:master:1", "slot:master:2", "main:booking", "main:menu"]


def test_masters_error_screen_offers_retry():
    text, rows = slot_views.masters_error_screen()

    assert "Не удалось загрузить мастеров" in text
    assert callbacks(rows) == ["slot:start", "main:booking", "main:menu"]


def test_categories_screen_lists_sections():
    text, rows = slot_views.categories_screen({"laser": {"title": "Лазер"}}, "Алла")

    assert "Алла" in text
    assert callbacks(rows) == ["slot:cat:laser", "slot:back:masters", "main:menu"]


def test_category_screen_lists_sections_services_and_virtual_pairs():
    cat = {
        "title": "Электро",
        "services": [{"name": "30 минут", "price": "1 950 ₽"}],
        "sub": [{"code": "legs", "title": "Ноги"}],
    }

    text, rows = slot_views.category_screen("epilation", cat, "Алла")

    assert "Выберите раздел:" in text
    assert "slot:sub:epilation:legs" in callbacks(rows)
    assert "slot:srv:epilation:0" in callbacks(rows)
    assert any(cb.startswith("slot:4h_start:") for cb in callbacks(rows))


def test_category_screen_hint_for_services_only():
    cat = {"title": "Лазер", "services": [{"name": "Ноги", "price": "3 000 ₽"}]}

    text, _rows = slot_views.category_screen("laser", cat, "Алла")

    assert "Выберите услугу:" in text


def test_sub_with_subs_screen_lists_nested_sections():
    parent = {"title": "Лазер"}
    sub = {"code": "legs", "title": "Ноги", "sub": [{"code": "small", "title": "Малые зоны"}]}

    text, rows = slot_views.sub_with_subs_screen("laser", parent, sub, "Алла")

    assert "Выберите раздел:" in text
    assert callbacks(rows) == ["slot:sub2:laser:legs:small", "slot:cat:laser", "main:menu"]


# ==============================================
# УСЛУГИ МАСТЕРА
# ==============================================


def test_service_label_includes_price_and_duration():
    assert slot_views.service_label({"name": "Ноги", "price": "3 000 ₽"}) == "Ноги — 3 000 ₽"
    assert (
        slot_views.service_label({"name": "Ноги", "price": "3 000 ₽", "duration": 60})
        == "Ноги — 3 000 ₽ · 1 ч"
    )


@pytest.mark.parametrize(
    ("sub_code", "sub2_code", "expected_callback", "expected_back"),
    [
        (None, None, "slot:srv:laser:0", "slot:back:cats"),
        ("legs", None, "slot:srv2:laser:legs:0", "slot:cat:laser"),
        ("legs", "small", "slot:srv3:laser:legs:small:0", "slot:sub:laser:legs"),
    ],
)
def test_services_screen_builds_callbacks_by_depth(
    sub_code, sub2_code, expected_callback, expected_back
):
    services = [{"name": "Ноги", "price": "3 000 ₽"}]

    _text, rows = slot_views.services_screen(
        services,
        master_name="Алла",
        parent_code="laser",
        breadcrumb="Ноги",
        sub_code=sub_code,
        sub2_code=sub2_code,
    )

    assert callbacks(rows) == [expected_callback, expected_back, "main:menu"]


def test_services_screen_includes_description():
    text, _rows = slot_views.services_screen(
        [{"name": "Ноги", "price": "3 000 ₽"}],
        master_name="Алла",
        parent_code="laser",
        breadcrumb="Ноги",
        description="Описание раздела",
    )

    assert "Описание раздела" in text
    assert text.rstrip().endswith("Выберите услугу:")


def test_services_screen_adds_four_hands_for_epilation():
    _text, rows = slot_views.services_screen(
        [{"name": "30 минут", "price": "1 950 ₽"}],
        master_name="Алла",
        parent_code="epilation",
        breadcrumb="Электро",
    )

    assert any(cb.startswith("slot:4h_start:") for cb in callbacks(rows))


def test_services_screen_skips_four_hands_callback_that_is_too_long(monkeypatch):
    monkeypatch.setitem(
        slot_views.BOOKING["epilation"],
        "services",
        [{"name": "Очень длинное название", "price": "1 ₽", "virtual": "x" * 60}],
    )

    _text, rows = slot_views.services_screen(
        [{"name": "30 минут", "price": "1 950 ₽"}],
        master_name="Алла",
        parent_code="epilation",
        breadcrumb="Электро",
    )

    assert not any(cb and cb.startswith("slot:4h_start:") for cb in callbacks(rows))


# ==============================================
# ВЕТКА «УСЛУГА → МАСТЕРА»
# ==============================================


def test_masters_for_service_screen_lists_masters():
    service = {"name": "Лазерная", "price": "3 000 ₽"}

    text, rows = slot_views.masters_for_service_screen(
        service, {"1": "Алла"}, back_cb="srv:laser:0"
    )

    assert "Лазерная — 3 000 ₽" in text
    assert callbacks(rows) == ["slot:msrv_go:1", "srv:laser:0", "main:menu"]


def test_service_and_master_error_screens():
    service = {"name": "Лазерная", "price": "3 000 ₽"}

    assert "Услуга не найдена" in slot_views.service_not_found_screen("book:laser")[0]
    assert (
        "ни один мастер сейчас не выполняет услугу «Лазерная»"
        in slot_views.no_master_for_service_screen(service, "book:laser")[0]
    )
    assert "пока нет доступных услуг" in slot_views.no_service_for_master_screen("Алла")[0]
    assert "Не удалось загрузить услуги мастера" in slot_views.categories_error_screen("1")[0]


def test_stale_session_screens():
    text, rows = slot_views.stale_session_screen()

    assert "Сессия устарела" in text
    assert callbacks(rows) == ["slot:start", "main:menu"]
    assert callbacks(slot_views.main_menu_only_stale_screen()[1]) == ["main:menu"]


# ==============================================
# ДАТЫ
# ==============================================


SERVICE = {
    "name": "Лазерная эпиляция",
    "price": "3 000 ₽",
    "url": "https://dkd.su/1330084/s/21047026",
}


def dates_screen(**overrides):
    params = {
        "days": [(date(2026, 12, 20), [time(10, 0)])],
        "service": SERVICE,
        "master_name": "Алла",
        "back_cb": "slot:back:masters",
        "service_id": "",
        "had_error": False,
    }
    params.update(overrides)
    return slot_views.dates_screen(**params)


def test_dates_screen_lists_days():
    state, text, rows = dates_screen()

    assert state == "list"
    assert "Выберите дату:" in text
    assert "вс 20.12" in labels(rows)


def test_dates_screen_warns_when_no_more_dates():
    _state, text, _rows = dates_screen()

    assert "На ближайшие 30 дней больше окон нет." in text


def test_dates_screen_does_not_warn_when_dates_are_full():
    days = [(date(2026, 12, 20 + i), [time(10, 0)]) for i in range(slot_views.MAX_DATES)]

    _state, text, _rows = dates_screen(days=days)

    assert "больше окон нет" not in text


def test_dates_screen_reports_failed_schedule():
    state, text, rows = dates_screen(days=[], had_error=True)

    assert state == "error"
    assert "Не удалось получить расписание." in text
    assert callbacks(rows)[0] == "slot:back:dates"


def test_dates_screen_reports_missing_slots():
    state, text, rows = dates_screen(days=[])

    assert state == "empty"
    assert "На ближайшие 30 дней свободных окон нет." in text
    assert callbacks(rows)[0] == "slot:om"


def test_dates_screen_uses_msrv_navigation_for_service_branch():
    _state, _text, rows = dates_screen(back_cb="slot:msrv_back")

    assert "◀️ К мастерам" in labels(rows)
    assert "◀️ Вернуться к услугам" not in labels(rows)
    assert "slot:msrv_back" in callbacks(rows)


def test_dates_screen_adds_prep_and_package_buttons_for_known_service():
    sid = next(sid for sid, (_cb, parent) in SERVICE_PATH.items() if parent == "epilation")

    _state, _text, rows = dates_screen(service_id=sid)

    assert any(cb.startswith("prep_srv:epilation:") for cb in callbacks(rows))


def test_dates_screen_without_service_id_has_no_extra_buttons():
    _state, _text, rows = dates_screen(service_id="")

    assert not any(cb.startswith("prep_srv:") for cb in callbacks(rows))


def test_prep_and_abonement_rows_empty_for_unknown_service():
    assert slot_views.prep_and_abonement_rows("nosuch") == []


# ==============================================
# ВРЕМЯ
# ==============================================


def test_times_screen_groups_slots_in_threes():
    slots = [time(10, 0), time(10, 30), time(11, 0), time(11, 30)]

    text, rows = slot_views.times_screen(
        slots=slots,
        day=date(2026, 12, 20),
        date_str="2026-12-20",
        master_name="Алла",
        service_name="Лазерная эпиляция",
        service_id="",
    )

    assert "20.12.2026" in text
    assert len(rows[0]) == 3
    assert len(rows[1]) == 1
    assert callbacks(rows)[0] == "slot:time:2026-12-20:10:00"
    assert callbacks(rows)[-2:] == ["slot:back:dates", "main:menu"]


def test_times_screen_reuses_callback_date_string():
    _text, rows = slot_views.times_screen(
        slots=[time(10, 0)],
        day=date(2026, 12, 20),
        date_str="20261220",
        master_name="Алла",
        service_name="Лазерная эпиляция",
        service_id="",
    )

    assert callbacks(rows)[0] == "slot:time:20261220:10:00"


def test_times_unavailable_and_empty_screens_offer_retry():
    text, rows = slot_views.times_unavailable_screen("2026-12-20")
    empty_text, empty_rows = slot_views.times_empty_screen(date(2026, 12, 20), "2026-12-20")

    assert "Не удалось получить расписание" in text
    assert callbacks(rows)[:2] == ["slot:date:2026-12-20", "slot:back:dates"]
    assert "свободных окон не осталось" in empty_text
    assert callbacks(empty_rows)[:2] == ["slot:date:2026-12-20", "slot:back:dates"]


# ==============================================
# СБОР КОНТАКТОВ И ОШИБКИ
# ==============================================


def test_contacts_request_screen_lists_bookings():
    bookings = [
        {
            "service_name": "Лазерная эпиляция",
            "master_name": "Алла",
            "date": "2026-12-20",
            "time": "10:00",
        },
        {
            "service_name": "Лазерная эпиляция",
            "master_name": "Мария",
            "date": "2026-12-20",
            "time": "10:00",
        },
    ]

    text, rows = slot_views.contacts_request_screen(bookings)

    assert "1. Лазерная эпиляция — Алла, 20.12.2026 в 10:00" in text
    assert "2. Лазерная эпиляция — Мария, 20.12.2026 в 10:00" in text
    assert "Как вас зовут?" in text
    assert callbacks(rows) == ["slot:back:dates", "booking:cancel"]


def test_duration_error_screens_suggest_restart():
    for screen in (
        slot_views.duration_check_failed_screen(),
        slot_views.four_hands_duration_failed_screen(),
    ):
        text, rows = screen
        assert "длительность" in text
        assert "не выполнена" in text or "не выполнено" in text
        assert callbacks(rows) == ["slot:start", "main:menu"]


def test_four_hands_no_options_uses_virtual_service_names():
    service_name = next(iter(VIRTUAL_SERVICES.values()))["name"]

    text, _rows = slot_views.four_hands_no_options_screen("4hands_2h", "no_slots", has_tree=False)

    assert service_name in text


# ==============================================
# DEEP-LINK ВАРИАНТЫ ЭКРАНОВ
# ==============================================


def test_masters_for_service_screen_hides_back_row_when_disabled():
    service = {"name": "Лазерная", "price": "3 000 ₽"}

    _text, rows = slot_views.masters_for_service_screen(
        service,
        {"1": "Алла"},
        "srv:laser:0",
        show_back=False,
    )

    assert callbacks(rows) == ["slot:msrv_go:1", "main:menu"]


def test_four_hands_list_screen_deeplink_variant_drops_back_row_and_spacer():
    full_text, _ = four_hands_screen()
    text, rows = four_hands_screen(show_back=False, head_spacer=False)

    assert "◀️ К выбору длительности" not in labels(rows)
    assert callbacks(rows)[-1] == "main:menu"
    assert text.count("\n\nНайдено вариантов") == 1
    assert full_text.count("\n\n\nНайдено вариантов") == 1


def test_four_hands_no_options_deeplink_variant():
    text, rows = slot_views.four_hands_no_options_screen(
        "4hands_2h",
        "no_slots",
        has_tree=False,
        admin_label="💬 Написать администратору",
        show_back=False,
    )

    assert "На ближайшие 37 дней" in text
    assert "💬 Написать администратору" in labels(rows)
    assert "slot:back" not in " ".join(callbacks(rows))


# ==============================================
# ВРЕМЯ ЗАНЯЛИ, ДРУГОЙ МАСТЕР, ДАТА В КРОШКЕ
# ==============================================


def times_screen_params(**overrides):
    params = {
        "slots": [time(10, 0), time(11, 30)],
        "day": date(2026, 12, 20),
        "date_str": "2026-12-20",
        "master_name": "Алла",
        "service_name": "Лазерная эпиляция",
        "service_id": "21047026",
    }
    params.update(overrides)
    return params


def test_times_screen_shows_day_in_breadcrumb():
    text, _rows = slot_views.times_screen(**times_screen_params())

    assert "📅 Запись → Алла → Лазерная эпиляция → 20.12" in text


def test_time_taken_screen_offers_remaining_times():
    text, rows = slot_views.time_taken_screen(
        day=date(2026, 12, 20),
        date_str="2026-12-20",
        time_text="10:00",
        times=["11:30", "12:00"],
        master_name="Алла",
        service_name="Лазерная эпиляция",
    )

    assert "Время 10:00 только что заняли" in text
    assert "20.12" in text
    assert callbacks(rows)[:2] == [
        "slot:time:2026-12-20:11:30",
        "slot:time:2026-12-20:12:00",
    ]
    assert "slot:back:dates" in callbacks(rows)


def test_time_taken_screen_without_alternatives_offers_other_day():
    text, rows = slot_views.time_taken_screen(
        day=date(2026, 12, 20),
        date_str="2026-12-20",
        time_text="10:00",
        times=[],
        master_name="Алла",
        service_name="Лазерная эпиляция",
    )

    assert "свободных окон больше не осталось" in text
    assert "slot:time:" not in " ".join(callbacks(rows))
    assert "slot:back:dates" in callbacks(rows)


def test_other_masters_screen_hides_current_master():
    service = {"name": "Лазерная эпиляция", "price": "2 000 ₽"}
    text, rows = slot_views.other_masters_screen(
        service,
        {"1": "Алла", "2": "Мария"},
        current_master_id="1",
    )

    assert "Другой мастер" in text
    assert callbacks(rows) == ["slot:om:2", "slot:back:dates", "main:menu"]
