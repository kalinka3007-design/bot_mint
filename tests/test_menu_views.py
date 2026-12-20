"""Экраны меню: тексты и кнопки без Telegram-обновлений."""

import os

import pytest

os.environ.setdefault("TELEGRAM_TOKEN", "000000000:test-token")

import menu_views
from content import (
    BOOKING,
    MASTERS,
    PHONE_DISPLAY,
    URL_ASK,
    chat_booking_manual,
    section_label,
)


def callbacks(rows):
    """callback_data кнопок без ссылок — так проверки не зависят от url-кнопок."""
    return [
        button.callback_data for row in rows for button in row if button.callback_data is not None
    ]


def labels(rows):
    return [button.text for row in rows for button in row]


def urls(rows):
    return [button.url for row in rows for button in row if button.url]


# ==============================================
# ГЛАВНОЕ МЕНЮ
# ==============================================


def test_main_menu_rows_with_and_without_admin():
    regular = menu_views.main_menu_rows(is_admin=False)
    admin = menu_views.main_menu_rows(is_admin=True)

    assert len(regular) == 7
    assert len(admin) == 8
    assert admin[-1][0].callback_data == "main:stats"


def test_main_menu_rows_keep_section_order():
    rows = menu_views.main_menu_rows(is_admin=False)

    assert [row[0].callback_data for row in rows] == [
        "main:booking",
        "main:prep",
        "main:after",
        "main:price",
        "main:promo",
        "main:about",
        "main:ask",
    ]


# ==============================================
# ВЫБОР УСЛУГИ
# ==============================================


def test_booking_choice_screen_offers_both_branches():
    text, rows = menu_views.booking_choice_screen()

    assert "С чего начнём?" in text
    assert callbacks(rows) == ["book:start_services", "slot:start", "main:menu"]


def test_category_list_screen_lists_every_category():
    text, rows = menu_views.category_list_screen()

    assert "Выберите тип услуги:" in text
    assert callbacks(rows)[: len(BOOKING)] == [f"book:{code}" for code in BOOKING]
    assert callbacks(rows)[-2:] == ["main:booking", "main:menu"]


def test_category_screen_for_services_has_hint_and_booking_links():
    code = "epilation"
    text, rows = menu_views.category_screen(code, BOOKING[code])

    assert "Выберите услугу:" in text
    assert f"srv:{code}:0" in callbacks(rows)
    assert [row[0].text for row in rows if row[0].callback_data.startswith("slot:4h_start")][
        :1
    ] == ["🤝 Электроэпиляция в 4 руки — 2 часа"]
    assert "prep:epilation" in callbacks(rows)
    assert callbacks(rows)[-2:] == ["book:start_services", "main:menu"]


def test_category_screen_for_sections_has_section_hint():
    code = next(code for code, cat in BOOKING.items() if cat.get("sub"))
    text, rows = menu_views.category_screen(code, BOOKING[code])

    assert "Выберите раздел:" in text
    assert any(cb and cb.startswith(f"sub:{code}:") for cb in callbacks(rows))


def test_category_screen_skips_hidden_services(monkeypatch):
    hidden_url = "https://dkd.su/1330084/s/20814603"
    cat = {"title": "Тест", "services": [{"name": "Скрытая", "price": "1 ₽", "url": hidden_url}]}
    monkeypatch.setattr(menu_views, "TELEGRAM_HIDDEN_SERVICE_IDS", frozenset({"20814603"}))

    _text, rows = menu_views.category_screen("laser", cat)

    assert "srv:laser:0" not in callbacks(rows)


def test_sub_screen_lists_services_and_back_to_category():
    parent_code = "laser"
    parent = BOOKING[parent_code]
    sub = next(s for s in parent["sub"] if s.get("services"))

    text, rows = menu_views.sub_screen(parent_code, parent, sub)

    assert sub["title"] in text
    assert f"srv2:{parent_code}:{sub['code']}:0" in callbacks(rows)
    assert f"book:{parent_code}" in callbacks(rows)
    assert "prep:laser" in callbacks(rows)


def test_sub_screen_with_nested_sections_asks_for_section():
    parent = {
        "title": "Лазер",
        "sub": [
            {
                "code": "legs",
                "title": "Ноги",
                "description": "Описание",
                "sub": [{"code": "small", "title": "Малые зоны", "services": []}],
            }
        ],
    }
    sub = parent["sub"][0]

    text, rows = menu_views.sub_screen("laser", parent, sub)

    assert "Выберите:" in text
    assert "Описание" in text
    assert "sub2:laser:legs:small" in callbacks(rows)


def test_sub2_screen_lists_services_with_back_to_sub():
    parent_code = "laser"
    parent = {"title": "Лазер", "sub": [{"code": "legs", "title": "Ноги", "sub": []}]}
    sub = {"code": "legs", "title": "Ноги", "services": []}
    sub2 = {
        "code": "small",
        "title": "Малые зоны",
        "services": [{"name": "Спина", "price": "1 000 ₽"}],
    }

    text, rows = menu_views.sub2_screen(parent_code, parent, sub, sub2)

    assert "Лазер → Малые зоны" in text
    assert "srv3:laser:legs:small:0" in callbacks(rows)
    assert "sub:laser:legs" in callbacks(rows)


# ==============================================
# КАРТОЧКА УСЛУГИ
# ==============================================


def test_service_card_with_dikidi_id_offers_online_booking():
    service = {
        "name": "Лазерная эпиляция",
        "price": "3 000 ₽",
        "url": "https://dkd.su/1330084/s/21047026",
    }

    text, rows = menu_views.service_card_screen(
        service,
        service_callback="srv:laser:0",
        back_callback="book:laser",
        back_title="категориям",
        parent_code="laser",
        breadcrumb="📅 Запись → Лазер",
    )

    assert "оформить запись онлайн" in text
    assert callbacks(rows)[0] == "slot:msrv:21047026:srv:laser:0"
    assert callbacks(rows)[-1] == "main:menu"


def test_service_card_without_dikidi_id_points_to_admin():
    service = {"name": "Услуга", "price": "1 000 ₽", "url": ""}

    text, rows = menu_views.service_card_screen(
        service,
        service_callback="srv:laser:0",
        back_callback="book:laser",
        back_title="категориям",
        parent_code="laser",
        breadcrumb="📅 Запись → Лазер",
    )

    assert PHONE_DISPLAY in text
    assert urls(rows) == [chat_booking_manual(section_label("laser"), "Услуга")]


def test_service_card_drops_buttons_that_do_not_fit_callback_limit():
    service = {"name": "Услуга", "price": "1 000 ₽", "url": "https://dkd.su/1330084/s/21047026"}
    long_callback = "srv:" + "x" * 60

    _text, rows = menu_views.service_card_screen(
        service,
        service_callback=long_callback,
        back_callback="book:laser",
        back_title="категориям",
        parent_code="laser",
        breadcrumb="📅 Запись → Лазер",
    )

    assert not any(cb and cb.startswith("slot:msrv:") for cb in callbacks(rows))


def test_service_card_shows_abonement_and_prep_for_their_sections():
    service = {"name": "Услуга", "price": "1 000 ₽", "url": ""}

    _text, rows = menu_views.service_card_screen(
        service,
        service_callback="srv:laser:0",
        back_callback="book:laser",
        back_title="категориям",
        parent_code="laser",
        breadcrumb="📅 Запись → Лазер",
    )

    assert "subs:calc:srv:laser:0" in callbacks(rows)
    assert "prep_srv:laser:srv:laser:0" in callbacks(rows)


def test_service_card_hides_abonement_for_free_service():
    service = {
        "name": "Консультация (20 мин)",
        "price": "бесплатно",
        "url": "https://dkd.su/1330084/s/23031703",
    }

    _text, rows = menu_views.service_card_screen(
        service,
        service_callback="srv:laser:0",
        back_callback="book:laser",
        back_title="категориям",
        parent_code="laser",
        breadcrumb="📅 Запись → Лазер",
    )

    assert not any(cb and cb.startswith("subs:calc:") for cb in callbacks(rows))


@pytest.mark.parametrize("code", list(BOOKING))
def test_each_group_offers_consultation(code):
    services = BOOKING[code].get("services", [])

    assert any(service.get("shared") for service in services)


# ==============================================
# АБОНЕМЕНТ
# ==============================================


def test_subscription_quote_calculates_discounts():
    quote = menu_views.subscription_quote(1500)

    assert quote == {"sum_5": 7125, "save_5": 375, "sum_10": 12750, "save_10": 2250}


@pytest.mark.parametrize("price", ["без цены", "0 ₽", "—"])
def test_subscription_screen_returns_none_without_price(price):
    assert menu_views.subscription_screen({"name": "Услуга", "price": price}, "srv:laser:0") is None


def test_subscription_screen_offers_both_packages():
    service = {"name": "Лазерная эпиляция (ноги)", "price": "3 000 ₽"}

    text, rows = menu_views.subscription_screen(service, "srv:laser:0")

    assert "Стоимость: от 14 250 ₽" in text
    assert "Экономия: от 750 ₽" in text
    assert callbacks(rows) == [
        "subs:buy:5:srv:laser:0",
        "subs:buy:10:srv:laser:0",
        "srv:laser:0",
        "main:menu",
    ]
    assert labels(rows)[2] == "◀️ К услуге"


@pytest.mark.parametrize(("count", "expected"), [(5, 7125), (10, 12750)])
def test_subscription_price_applies_package_coefficient(count, expected):
    assert menu_views.subscription_price(1500, count) == expected


def test_purchase_screen_contains_total_and_admin_chat():
    service = {"name": "Лазерная эпиляция", "price": "3 000 ₽"}

    screen = menu_views.purchase_screen(
        service,
        parent_code="laser",
        breadcrumb="Лазер",
        count=10,
        service_callback="srv:laser:0",
    )

    assert screen["total"] == 25500
    assert "Стоимость: 25 500 ₽" in screen["text"]
    assert "10 процедур" in screen["extra"]
    assert "Категория: Лазер" in screen["extra"]
    assert callbacks(screen["rows"]) == ["subs:calc:srv:laser:0", "main:menu"]
    assert urls(screen["rows"])


# ==============================================
# ПОДГОТОВКА / УХОД / ПРАЙС / АКЦИИ
# ==============================================


def test_prep_and_after_menus_list_three_types():
    _text, prep_rows = menu_views.prep_menu_screen()
    _text, after_rows = menu_views.after_menu_screen()

    assert callbacks(prep_rows) == [
        "prep:epilation",
        "prep:laser",
        "prep:depilation",
        "main:menu",
    ]
    assert callbacks(after_rows) == [
        "after:epilation",
        "after:laser",
        "after:depilation",
        "main:menu",
    ]


def test_prep_menu_hint_is_configurable():
    text, _rows = menu_views.prep_menu_screen("Выберите тип:")

    assert text.endswith("Выберите тип:")


def test_prep_screen_links_back_to_service_and_aftercare():
    text, rows = menu_views.prep_screen("laser", "srv:laser:0")

    assert "Уход после лазерной эпиляции" in labels(rows)[1]
    assert callbacks(rows) == [
        "srv:laser:0",
        "after_srv:laser:srv:laser:0",
        "main:prep",
        "main:menu",
    ]
    assert "лазерной эпиляции" in text


def test_after_screen_links_back_to_service_and_prep():
    _text, rows = menu_views.after_screen("depilation", "srv:depilation:0")

    assert callbacks(rows) == [
        "srv:depilation:0",
        "prep_srv:depilation:srv:depilation:0",
        "main:after",
        "main:menu",
    ]


def test_prep_screen_falls_back_for_unknown_code():
    text, _rows = menu_views.prep_screen("unknown", None)

    assert text.endswith("Информация недоступна.")
    assert "процедуры" in text


def test_price_screen_adds_prep_and_package_buttons():
    _text, rows = menu_views.price_screen("laser")

    assert "prep:laser" in callbacks(rows)
    assert "promo:subscriptions:laser" in callbacks(rows)
    assert callbacks(rows)[-2:] == ["main:price", "main:menu"]


def test_promo_screen_for_review_lists_all_platforms():
    _text, rows = menu_views.promo_screen("review")

    assert len(urls(rows)) == 6
    assert callbacks(rows)[-2:] == ["main:promo", "main:menu"]


@pytest.mark.parametrize("code", ["new", "subscriptions", "bonus", "certificate", "friend"])
def test_promo_screen_links_to_admin_for_other_offers(code):
    text, rows = menu_views.promo_screen(code)

    assert urls(rows)
    assert text
    assert callbacks(rows) == ["main:promo", "main:menu"]


def test_promo_screen_unknown_code_keeps_only_navigation():
    text, rows = menu_views.promo_screen("nosuch")

    assert text.endswith("Информация недоступна.")
    assert callbacks(rows) == ["main:promo", "main:menu"]


# ==============================================
# О СТУДИИ / FAQ
# ==============================================


def test_about_masters_screen_lists_every_master():
    _text, rows = menu_views.about_masters_screen()

    assert len(rows) == len(MASTERS) + 2
    assert callbacks(rows)[0] == f"master:{next(iter(MASTERS))}"


def test_about_screens_render_their_links():
    _text, route_rows = menu_views.about_route_screen()
    _text, social_rows = menu_views.about_social_screen()
    _text, faq_rows = menu_views.about_faq_screen()
    _text, reviews_rows = menu_views.about_reviews_screen()

    assert len(urls(route_rows)) == 3
    assert len(urls(social_rows)) == 3
    assert [cb for cb in callbacks(faq_rows) if cb and cb.startswith("faq:")] == [
        "faq:pay",
        "faq:cancel",
        "faq:late",
        "faq:same_day",
        "faq:contact",
    ]
    assert urls(reviews_rows)


def test_master_card_screen_uses_master_data():
    code, master = next(iter(MASTERS.items()))

    text, rows = menu_views.master_card_screen(code, master)

    assert master["card"] in text
    # «Записаться» ведёт внутрь бота к услугам этого мастера, а не на DiKidi.
    assert callbacks(rows) == [f"mb:{code}", "about:masters", "main:menu"]
    assert "Записаться" in labels(rows)[0]
    assert urls(rows) == []


def test_faq_contact_screen_lists_all_contact_channels():
    text, rows = menu_views.faq_screen("contact")

    assert PHONE_DISPLAY in text
    assert len(urls(rows)) == 4


def test_faq_cancel_screen_offers_transfer_and_cancel():
    _text, rows = menu_views.faq_screen("cancel")

    assert labels(rows)[:2] == ["🔄 Перенести запись", "❌ Отменить запись"]


def test_faq_unknown_code_keeps_navigation():
    text, rows = menu_views.faq_screen("nosuch")

    assert text.endswith("Информация недоступна.")
    assert callbacks(rows) == ["about:faq", "main:menu"]


def test_ask_screen_points_to_admin_chat():
    _text, rows = menu_views.ask_screen()

    assert urls(rows) == [URL_ASK]
    assert callbacks(rows) == ["main:menu"]


@pytest.mark.parametrize("sent", [True, False])
def test_ask_followup_depends_on_delivery(sent):
    text, rows = menu_views.ask_followup_screen(sent)

    assert ("передал ваш вопрос" in text) is sent
    assert callbacks(rows) == ["main:menu"]


# ==============================================
# СВОБОДНЫЙ ТЕКСТ
# ==============================================


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("запишите меня", "booking"),
        ("хочу запись", "booking"),
        ("подготовка", "prep"),
        ("как подготовиться", "prep"),
        ("уход после", "after"),
        ("акции и скидки", "promo"),
        ("стоимость", "price"),
        ("прайс", "price"),
        ("сколько стоит", None),
        ("привет", None),
        ("", None),
    ],
)
def test_text_intent_recognises_keywords(message, expected):
    assert menu_views.text_intent(message) == expected


def test_text_intent_prefers_booking_over_other_keywords():
    assert menu_views.text_intent("записаться после ухода") == "booking"


def test_text_intent_price_keeps_original_button_labels():
    _text, intent_rows = menu_views.text_intent_screen("price")
    _text, menu_rows = menu_views.price_menu_screen()

    assert "🌿 Депиляция" in labels(intent_rows)
    assert "🌿 Депиляция (воск)" in labels(menu_rows)


def test_text_intent_screen_returns_menu_per_intent():
    texts = {
        intent: menu_views.text_intent_screen(intent)[0]
        for intent in ("booking", "prep", "after", "promo", "price")
    }

    assert "С чего начнём?" in texts["booking"]
    assert texts["prep"].endswith("Выберите тип:")
    assert texts["after"].endswith("Выберите тип:")
    assert texts["promo"].endswith("Выберите раздел:")
    assert texts["price"].endswith("Выберите раздел:")
    assert menu_views.text_intent_screen("nosuch") is None


# ==============================================
# ЦЕНЫ И ПОИСК УСЛУГИ
# ==============================================


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1 500 / 2 000", 1500),
        ("2 500 ₽", 2500),
        ("от 3 000 ₽", 3000),
        ("без цены", 0),
        ("", 0),
    ],
)
def test_parse_price(raw, expected):
    assert menu_views.parse_price(raw) == expected


@pytest.mark.parametrize(("value", "expected"), [(1500, "1 500"), (1234567, "1 234 567")])
def test_format_money(value, expected):
    assert menu_views.format_money(value) == expected


@pytest.mark.parametrize(
    "parent_code",
    ["laser", "body", "epilation", "depilation", "cosmetology"],
)
def test_get_parent_short_name_known_codes(parent_code):
    assert menu_views.get_parent_short_name(parent_code) != parent_code


def test_get_parent_short_name_falls_back_to_code():
    assert menu_views.get_parent_short_name("custom") == "custom"


def test_find_service_resolves_top_level_category():
    code = next(code for code, cat in BOOKING.items() if cat.get("services"))

    service, parent_code, title = menu_views.find_service(f"srv:{code}:0")

    assert service == BOOKING[code]["services"][0]
    assert parent_code == code
    assert title == BOOKING[code]["title"]


def test_find_service_resolves_nested_service():
    code, cat, sub, idx = next(
        (code, cat, sub, idx)
        for code, cat in BOOKING.items()
        for sub in cat.get("sub", [])
        for idx, _service in enumerate(sub.get("services", []))
    )

    service, parent_code, title = menu_views.find_service(f"srv2:{code}:{sub['code']}:{idx}")

    assert service == sub["services"][idx]
    assert parent_code == code
    assert sub["title"] in title


@pytest.mark.parametrize(
    "callback",
    ["unknown:1", "srv:laser:999", "srv:nosuch:0", "srv2:laser:nosuch:0", "srv3:laser"],
)
def test_find_service_returns_empty_for_broken_callbacks(callback):
    assert menu_views.find_service(callback) == (None, None, None)


@pytest.mark.parametrize(
    ("url", "visible"),
    [
        # Бот и сайт показывают одинаковый ассортимент: скрытых услуг нет.
        ("https://dkd.su/1330084/s/20814603", True),
        ("https://dkd.su/1330084/s/21047026", True),
        ("", True),
    ],
)
def test_telegram_service_visible_without_hidden_list(url, visible):
    assert menu_views._telegram_service_visible({"url": url}) is visible


def test_telegram_service_visible_respects_hidden_list(monkeypatch):
    monkeypatch.setattr(menu_views, "TELEGRAM_HIDDEN_SERVICE_IDS", frozenset({"20814603"}))

    hidden = menu_views._telegram_service_visible({"url": "https://dkd.su/1330084/s/20814603"})

    assert hidden is False
