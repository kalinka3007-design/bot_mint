"""Экраны меню бота: тексты и клавиатуры без обращений к Telegram API.

Каждая функция возвращает готовый текст (уже с хлебными крошками) и список
строк клавиатуры, поэтому её можно проверить тестом без Update и Context.
"""

from __future__ import annotations

import re
from typing import TypedDict

from telegram import InlineKeyboardButton

from content import (
    ABONEMENT_SECTIONS,
    ADDRESS_TEXT,
    AFTER_TEXTS,
    BOOKING,
    FAQ_TEXTS,
    MASTERS,
    PHONE_DISPLAY,
    PHONE_TEL,
    PREP_SECTIONS,
    PREP_TEXTS,
    PRICE_TEXTS,
    PROMO_TEXTS,
    STUDIO_NAME,
    TELEGRAM_HIDDEN_SERVICE_IDS,
    URL_ASK,
    URL_ASK_FOLLOWUP,
    URL_BONUS_BALANCE,
    URL_CANCEL,
    URL_CERTIFICATE,
    URL_CLIENT_REVIEWS,
    URL_CONTACT,
    URL_ENTRANCE_PHOTO,
    URL_FRIEND,
    URL_INSTAGRAM,
    URL_LATE,
    URL_MAPS_GOOGLE,
    URL_MAPS_YANDEX,
    URL_MAX,
    URL_NEW_MASTER,
    URL_PAYMENT,
    URL_REVIEW,
    URL_REVIEW_2GIS,
    URL_REVIEW_GOOGLE,
    URL_REVIEW_STILISTIC,
    URL_REVIEW_YANDEX,
    URL_SAME_DAY,
    URL_SUBSCRIPTION,
    URL_TELEGRAM_CHANNEL,
    URL_TRANSFER,
    URL_VK,
    URL_WHATSAPP,
    URL_REVIEW_Zoon,
    chat_booking_manual,
    chat_subscription,
    chat_subscription_buy,
    section_label,
)
from dikidi_client import service_id_from_url
from utils import hp

MAX_CALLBACK_LEN = 60
MAIN_MENU_CALLBACK = "main:menu"

PREP_TITLES = {
    "epilation": "электроэпиляции",
    "laser": "лазерной эпиляции",
    "depilation": "депиляции",
}

Row = list[InlineKeyboardButton]


class PurchaseScreen(TypedDict):
    """Экран покупки абонемента: текст, клавиатура и данные для уведомления."""

    total: int
    extra: str
    text: str
    rows: list[Row]


# ==============================================
# ОБЩИЕ ЭЛЕМЕНТЫ
# ==============================================


def _btn(label: str, callback_data: str | None = None, url: str | None = None):
    return InlineKeyboardButton(label, callback_data=callback_data, url=url)


def main_menu_row() -> Row:
    return [_btn("🏠 Главное меню", MAIN_MENU_CALLBACK)]


def _fits_callback(callback_data: str) -> bool:
    return len(callback_data.encode("utf-8")) <= MAX_CALLBACK_LEN


def _telegram_service_visible(service) -> bool:
    service_id = service_id_from_url(service.get("url", ""))
    return service_id not in TELEGRAM_HIDDEN_SERVICE_IDS


def main_menu_rows(*, is_admin: bool) -> list[Row]:
    rows = [
        [_btn("📅 Записаться", "main:booking")],
        [_btn("📚 Подготовка к эпиляции", "main:prep")],
        [_btn("💆 Уход после эпиляции", "main:after")],
        [_btn("📋 Прайс-лист", "main:price")],
        [_btn("🎁 Бонусы и акции", "main:promo")],
        [_btn("ℹ️ О студии", "main:about")],
        [_btn("✍️ Задать вопрос", "main:ask")],
    ]
    if is_admin:
        rows.append([_btn("📊 Статистика", "main:stats")])
    return rows


def visible_services(cat: dict) -> list[tuple[int, dict]]:
    """Услуги категории, которые можно показать в Telegram, с их индексами."""
    return [
        (idx, service)
        for idx, service in enumerate(cat.get("services", []))
        if _telegram_service_visible(service)
    ]


# ==============================================
# ЦЕНЫ
# ==============================================


def parse_price(price_str: str) -> int:
    main_part = price_str.split("/")[0]
    compact = main_part.replace(" ", "")
    nums = re.findall(r"\d+", compact)
    return int(nums[0]) if nums else 0


def format_money(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def find_service(service_callback: str):
    """callback_data услуги → (услуга, код верхней категории, заголовок пути)."""
    parts = service_callback.split(":")
    try:
        if parts[0] == "srv" and len(parts) >= 3:
            cat = BOOKING[parts[1]]
            return cat["services"][int(parts[2])], parts[1], cat["title"]
        if parts[0] == "srv2" and len(parts) >= 4:
            parent = BOOKING[parts[1]]
            sub = next(s for s in parent["sub"] if s["code"] == parts[2])
            return (
                sub["services"][int(parts[3])],
                parts[1],
                f"{parent['title']} → {sub['title']}",
            )
        if parts[0] == "srv3" and len(parts) >= 5:
            parent = BOOKING[parts[1]]
            sub = next(s for s in parent["sub"] if s["code"] == parts[2])
            sub2 = next(s for s in sub["sub"] if s["code"] == parts[3])
            return (
                sub2["services"][int(parts[4])],
                parts[1],
                f"{parent['title']} → {sub2['title']}",
            )
    except (KeyError, IndexError, ValueError, StopIteration):
        return None, None, None
    return None, None, None


def get_parent_short_name(parent_code):
    return {
        "laser": "лазерную эпиляцию",
        "body": "коррекцию фигуры",
        "epilation": "электроэпиляцию",
        "depilation": "депиляцию",
        "cosmetology": "эстетику лица",
    }.get(parent_code, parent_code)


# ==============================================
# ЗАПИСЬ: ВЫБОР УСЛУГИ
# ==============================================


def booking_choice_screen() -> tuple[str, list[Row]]:
    rows = [
        [_btn("📋 Выбрать услугу", "book:start_services")],
        [_btn("👩 Выбрать мастера", "slot:start")],
        main_menu_row(),
    ]
    return hp("📅 Давайте подберём удобное время ✨", "С чего начнём?"), rows


def category_list_screen() -> tuple[str, list[Row]]:
    rows = [[_btn(cat["title"], f"book:{code}")] for code, cat in BOOKING.items()]
    rows.append([_btn("◀️ К записи", "main:booking")])
    rows.append(main_menu_row())
    return hp("📅 Запись", "📅 Выберите тип услуги:"), rows


def service_button(service: dict, callback_data: str) -> Row:
    """Кнопка услуги: 4 руки — отдельный визуальный стиль."""
    if service.get("virtual"):
        return [_btn(f"🤝 {service['name']}", callback_data)]
    return [_btn(f"{service['name']} — {service['price']}", callback_data)]


def category_screen(code: str, cat: dict) -> tuple[str, list[Row]]:
    rows: list[Row] = []
    for sub in cat.get("sub", []):
        rows.append([_btn(sub["title"], f"sub:{code}:{sub['code']}")])
    for idx, service in visible_services(cat):
        if service.get("virtual"):
            callback_data = f"slot:4h_start:{service['virtual']}"
            if not _fits_callback(callback_data):
                continue
            rows.append(service_button(service, callback_data))
        else:
            rows.append(service_button(service, f"srv:{code}:{idx}"))

    if code in PREP_SECTIONS:
        rows.append([_btn("📚 Как подготовиться", f"prep:{code}")])
    rows.append([_btn("◀️ К категориям", "book:start_services")])
    rows.append(main_menu_row())

    hint = "Выберите раздел:" if "sub" in cat else "Выберите услугу:"
    return hp(f"📅 Запись → {cat['title']}", f"{cat['title']}\n\n{hint}"), rows


def sub_screen(parent_code: str, parent: dict, sub: dict) -> tuple[str, list[Row]]:
    rows: list[Row] = []
    for sub2 in sub.get("sub", []):
        rows.append([_btn(sub2["title"], f"sub2:{parent_code}:{sub['code']}:{sub2['code']}")])
    for idx, service in visible_services(sub):
        rows.append(service_button(service, f"srv2:{parent_code}:{sub['code']}:{idx}"))

    if parent_code in PREP_SECTIONS:
        rows.append([_btn("📚 Как подготовиться", f"prep:{parent_code}")])
    rows.append([_btn(f"◀️ К {parent['title']}", f"book:{parent_code}")])
    rows.append(main_menu_row())

    body = f"{sub['title']}\n\n"
    if sub.get("description"):
        body += f"{sub['description']}\n\n"
    body += "Выберите:" if "sub" in sub else "Выберите услугу:"

    return hp(f"📅 Запись → {parent['title']} → {sub['title']}", body), rows


def sub2_screen(parent_code: str, parent: dict, sub: dict, sub2: dict) -> tuple[str, list[Row]]:
    rows: list[Row] = []
    for idx, service in visible_services(sub2):
        rows.append(
            service_button(service, f"srv3:{parent_code}:{sub['code']}:{sub2['code']}:{idx}")
        )

    if parent_code in PREP_SECTIONS:
        rows.append([_btn("📚 Как подготовиться", f"prep:{parent_code}")])
    rows.append([_btn(f"◀️ К {sub['title']}", f"sub:{parent_code}:{sub['code']}")])
    rows.append(main_menu_row())

    body = f"{sub2['title']}\n\n"
    if sub2.get("description"):
        body += f"{sub2['description']}\n\n"
    body += "Выберите:"

    return hp(f"📅 Запись → {parent['title']} → {sub2['title']}", body), rows


def service_card_screen(
    service: dict,
    service_callback: str,
    back_callback: str,
    back_title: str,
    parent_code: str,
    breadcrumb: str,
) -> tuple[str, list[Row]]:
    """Карточка услуги: онлайн-запись, если у услуги есть id DiKidi."""
    sid = service_id_from_url(service.get("url", ""))
    rows: list[Row] = []

    if sid:
        body = (
            f"✅ {service['name']} — {service['price']}\n\n"
            "Здесь можно посмотреть свободные окна у мастеров "
            "и сразу оформить запись онлайн."
        )
        msrv_cb = f"slot:msrv:{sid}:{service_callback}"
        if _fits_callback(msrv_cb):
            rows.append([_btn("👩 Выбрать мастера и время", msrv_cb)])
    else:
        body = (
            f"✅ {service['name']} — {service['price']}\n\n"
            f"Запись на эту услугу — только через администратора: {PHONE_DISPLAY}"
        )
        rows.append(
            [
                _btn(
                    "💬 Написать в чат",
                    url=chat_booking_manual(section_label(parent_code), service["name"]),
                )
            ]
        )

    # У бесплатной услуги (консультации) абонемента быть не может.
    if parent_code in ABONEMENT_SECTIONS and parse_price(service.get("price", "")) > 0:
        abon_cb = f"subs:calc:{service_callback}"
        if _fits_callback(abon_cb):
            rows.append([_btn("📦 Абонемент", abon_cb)])
    if parent_code in PREP_SECTIONS:
        prep_cb = f"prep_srv:{parent_code}:{service_callback}"
        if _fits_callback(prep_cb):
            rows.append([_btn("📚 Как подготовиться", prep_cb)])

    rows.append([_btn(f"◀️ К {back_title}", back_callback)])
    rows.append(main_menu_row())

    return hp(breadcrumb, body), rows


# ==============================================
# АБОНЕМЕНТ
# ==============================================


def subscription_quote(price: int) -> dict[str, int]:
    sum_5 = round(price * 5 * 0.95)
    sum_10 = round(price * 10 * 0.85)
    return {
        "sum_5": sum_5,
        "save_5": price * 5 - sum_5,
        "sum_10": sum_10,
        "save_10": price * 10 - sum_10,
    }


def subscription_screen(service: dict, service_callback: str) -> tuple[str, list[Row]] | None:
    price = parse_price(service["price"])
    if price == 0:
        return None

    quote = subscription_quote(price)

    body = (
        f"📦 Абонемент на «{service['name']}»\n\n"
        f"Цена одной процедуры — {service['price']}.\n\n"
        f"🎁 При покупке курса вы экономите:\n\n"
        f"▸ 5 процедур — скидка 5%\n"
        f"   Стоимость: от {format_money(quote['sum_5'])} ₽\n"
        f"   Экономия: от {format_money(quote['save_5'])} ₽\n\n"
        f"▸ 10 процедур — скидка 15%\n"
        f"   Стоимость: от {format_money(quote['sum_10'])} ₽\n"
        f"   Экономия: от {format_money(quote['save_10'])} ₽\n\n"
        f"📌 Точная стоимость — у администратора."
    )

    rows = [
        [_btn("💬 Хочу купить 5 процедур", f"subs:buy:5:{service_callback}")],
        [_btn("💬 Хочу купить 10 процедур", f"subs:buy:10:{service_callback}")],
        [_btn("◀️ К услуге", service_callback)],
        main_menu_row(),
    ]
    return hp("📅 Запись → Абонемент", body), rows


def subscription_price(price: int, count: int) -> int:
    coeff = 0.95 if count == 5 else 0.85
    return round(price * count * coeff)


def purchase_screen(
    service: dict,
    parent_code: str,
    breadcrumb: str,
    count: int,
    service_callback: str,
) -> PurchaseScreen:
    """Экран покупки абонемента и данные для уведомления администратору."""
    total = subscription_price(parse_price(service["price"]), count)
    parent_label = get_parent_short_name(parent_code)

    extra = (
        f"💬 Услуга: {service['name']}\n"
        f"📊 Категория: {breadcrumb}\n"
        f"🔢 Количество: {count} процедур\n"
        f"💰 Сумма: {format_money(total)} ₽"
    )

    buy_url = chat_subscription_buy(parent_label, service["name"], count)
    if len(buy_url) > 2000:
        buy_url = URL_SUBSCRIPTION

    body = (
        f"📦 Абонемент на «{service['name']}»\n\n"
        f"🔢 Количество: {count} процедур\n"
        f"💰 Стоимость: {format_money(total)} ₽\n\n"
        f"Нажмите кнопку ниже — откроется чат с администратором, "
        f"где уже будет подготовлено сообщение с деталями."
    )

    rows = [
        [_btn("💬 Отправить администратору", url=buy_url)],
        [_btn("◀️ К абонементу", f"subs:calc:{service_callback}")],
        main_menu_row(),
    ]
    return {
        "total": total,
        "extra": extra,
        "text": hp("📅 Запись → Абонемент → Покупка", body),
        "rows": rows,
    }


# ==============================================
# ПОДГОТОВКА / УХОД / ПРАЙС / АКЦИИ
# ==============================================


def prep_menu_screen(hint: str = "Выберите тип эпиляции:") -> tuple[str, list[Row]]:
    rows = [
        [_btn("⚡ Электроэпиляция", "prep:epilation")],
        [_btn("💡 Лазерная эпиляция", "prep:laser")],
        [_btn("🌿 Депиляция", "prep:depilation")],
        main_menu_row(),
    ]
    return hp("📚 Подготовка к эпиляции", f"📚 Подготовка к эпиляции\n\n{hint}"), rows


def after_menu_screen(hint: str = "Выберите тип эпиляции:") -> tuple[str, list[Row]]:
    rows = [
        [_btn("⚡ Электроэпиляция", "after:epilation")],
        [_btn("💡 Лазерная эпиляция", "after:laser")],
        [_btn("🌿 Депиляция", "after:depilation")],
        main_menu_row(),
    ]
    return hp("💆 Уход после эпиляции", f"💆 Уход после эпиляции\n\n{hint}"), rows


def prep_screen(code: str, back_to_service: str | None) -> tuple[str, list[Row]]:
    text = PREP_TEXTS.get(code, "Информация недоступна.")
    after_title = PREP_TITLES.get(code, "процедуры")

    rows: list[Row] = []
    if back_to_service:
        rows.append([_btn("↩️ Вернуться к записи", back_to_service)])
        after_cb = f"after_srv:{code}:{back_to_service}"
    else:
        after_cb = f"after:{code}"

    rows.append([_btn(f"💆 Уход после {after_title}", after_cb)])
    rows.append([_btn("◀️ К подготовке", "main:prep")])
    rows.append(main_menu_row())
    return hp(f"📚 Подготовка → {after_title}", text), rows


def after_screen(code: str, back_to_service: str | None) -> tuple[str, list[Row]]:
    text = AFTER_TEXTS.get(code, "Информация недоступна.")
    prep_title = PREP_TITLES.get(code, "процедуры")

    rows: list[Row] = []
    if back_to_service:
        rows.append([_btn("↩️ Вернуться к записи", back_to_service)])
        prep_cb = f"prep_srv:{code}:{back_to_service}"
    else:
        prep_cb = f"prep:{code}"

    rows.append([_btn(f"📚 Подготовка к {prep_title}", prep_cb)])
    rows.append([_btn("◀️ К уходу", "main:after")])
    rows.append(main_menu_row())
    return hp(f"💆 Уход → {prep_title}", text), rows


def price_menu_screen(
    hint: str = "Выберите раздел:",
    depilation_label: str = "🌿 Депиляция (воск)",
) -> tuple[str, list[Row]]:
    rows = [
        [_btn("⚡ Электроэпиляция", "price:epilation")],
        [_btn("💡 Лазерная эпиляция", "price:laser")],
        [_btn(depilation_label, "price:depilation")],
        [_btn("🔸 Коррекция фигуры", "price:body")],
        [_btn("🔹 Эстетика лица", "price:cosmetology")],
        main_menu_row(),
    ]
    return hp("📋 Прайс-лист", f"📋 Прайс-лист {STUDIO_NAME}\n\n{hint}"), rows


def price_screen(code: str) -> tuple[str, list[Row]]:
    text = PRICE_TEXTS.get(code, "Информация недоступна.")

    rows: list[Row] = [[_btn("📅 Записаться", "main:booking")]]
    if code in PREP_SECTIONS:
        rows.append([_btn("📚 Как подготовиться", f"prep:{code}")])
    if code in ABONEMENT_SECTIONS:
        abon_cb = f"promo:subscriptions:{code}"
        if _fits_callback(abon_cb):
            rows.append([_btn("📦 Абонемент", abon_cb)])
    rows.append([_btn("◀️ К прайс-листу", "main:price")])
    rows.append(main_menu_row())
    return hp(f"📋 Прайс-лист → {section_label(code)}", text), rows


def promo_menu_screen(hint: str | None = None) -> tuple[str, list[Row]]:
    rows = [
        [_btn("⭐ Бонусы за отзыв", "promo:review")],
        [_btn("✨ Знакомство с мастером", "promo:new")],
        [_btn("📦 Абонементы", "promo:subscriptions")],
        [_btn("💰 Проверить баланс бонусов", "promo:bonus")],
        [_btn("🎁 Подарочный сертификат", "promo:certificate")],
        [_btn("👯 Приведи подругу", "promo:friend")],
        main_menu_row(),
    ]
    if hint is None:
        hint = "💡 Не нашли нужное? Нажмите «✍️ Задать вопрос»."
    return hp("🎁 Акции и бонусы", f"🎁 Акции и бонусы\n\n{hint}"), rows


_PROMO_TITLES = {
    "review": "Бонусы за отзыв",
    "new": "Знакомство с мастером",
    "subscriptions": "Абонементы",
    "bonus": "Мои бонусы",
    "certificate": "Сертификат",
    "friend": "Приведи подругу",
}

_PROMO_LINKS = {
    "new": ("💬 Узнать подробнее", URL_NEW_MASTER),
    "bonus": ("💬 Узнать баланс бонусов", URL_BONUS_BALANCE),
    "certificate": ("💬 Купить сертификат", URL_CERTIFICATE),
    "friend": ("💬 Сообщить администратору", URL_FRIEND),
}


def promo_screen(code: str, section: str | None = None) -> tuple[str, list[Row]]:
    text = PROMO_TEXTS.get(code, "Информация недоступна.")

    if code == "review":
        rows = [
            [
                _btn("Яндекс Карты", url=URL_REVIEW_YANDEX),
                _btn("2ГИС", url=URL_REVIEW_2GIS),
            ],
            [
                _btn("Zoon", url=URL_REVIEW_Zoon),
                _btn("Google", url=URL_REVIEW_GOOGLE),
            ],
            [_btn("Stilistic", url=URL_REVIEW_STILISTIC)],
            [_btn("💬 Сообщить об отзыве", url=URL_REVIEW)],
        ]
    elif code == "subscriptions":
        url = chat_subscription(get_parent_short_name(section)) if section else URL_SUBSCRIPTION
        rows = [[_btn("💬 Узнать подробнее", url=url)]]
    elif code in _PROMO_LINKS:
        label, url = _PROMO_LINKS[code]
        rows = [[_btn(label, url=url)]]
    else:
        rows = []

    rows.append([_btn("◀️ К акциям", "main:promo")])
    rows.append(main_menu_row())
    return hp(f"🎁 Акции → {_PROMO_TITLES.get(code, code)}", text), rows


# ==============================================
# О СТУДИИ / FAQ
# ==============================================


def about_menu_screen() -> tuple[str, list[Row]]:
    rows = [
        [_btn("👩‍🎨 Наши мастера", "about:masters")],
        [_btn("📍 Как добраться", "about:route")],
        [_btn("📢 Мы в соцсетях", "about:social")],
        [_btn("❓ Ответы про запись и оплату", "about:faq")],
        [_btn("📖 Отзывы клиентов", "about:client_reviews")],
        main_menu_row(),
    ]
    return hp("ℹ️ О студии", "ℹ️ О студии\n\nВыберите раздел:"), rows


def about_masters_screen() -> tuple[str, list[Row]]:
    rows = [[_btn(master["title"], f"master:{code}")] for code, master in MASTERS.items()]
    rows.append([_btn("◀️ К разделу «О студии»", "main:about")])
    rows.append(main_menu_row())
    return (
        hp("ℹ️ О студии → Наши мастера", "👩‍🎨 Наши мастера\n\nВыберите мастера:"),
        rows,
    )


def about_route_screen() -> tuple[str, list[Row]]:
    rows = [
        [_btn("📸 Фото входа", url=URL_ENTRANCE_PHOTO)],
        [_btn("🗺 Яндекс.Карты", url=URL_MAPS_YANDEX)],
        [_btn("🗺 Google Maps", url=URL_MAPS_GOOGLE)],
        [_btn("◀️ К разделу «О студии»", "main:about")],
        main_menu_row(),
    ]
    return hp("ℹ️ О студии → Как добраться", ADDRESS_TEXT), rows


def about_social_screen() -> tuple[str, list[Row]]:
    body = (
        "📢 Мы в соцсетях\n\n"
        "• Telegram-канал — акции и горящие места\n"
        "• Instagram — фото, отзывы, истории\n"
        "• VK — новости студии"
    )
    rows = [
        [_btn("✈️ Telegram-канал", url=URL_TELEGRAM_CHANNEL)],
        [_btn("📸 Instagram", url=URL_INSTAGRAM)],
        [_btn("🅥 VK", url=URL_VK)],
        [_btn("◀️ К разделу «О студии»", "main:about")],
        main_menu_row(),
    ]
    return hp("ℹ️ О студии → Соцсети", body), rows


def about_faq_screen() -> tuple[str, list[Row]]:
    rows = [
        [_btn("Как можно оплатить?", "faq:pay")],
        [_btn("Как отменить или перенести запись?", "faq:cancel")],
        [_btn("Что делать, если опаздываю?", "faq:late")],
        [_btn("Можно ли записаться день в день?", "faq:same_day")],
        [_btn("Как связаться с администратором?", "faq:contact")],
        [_btn("◀️ К разделу «О студии»", "main:about")],
        main_menu_row(),
    ]
    return (
        hp(
            "ℹ️ О студии → Ответы про запись и оплату",
            "❓ Ответы про запись и оплату\n\nВыберите вопрос:",
        ),
        rows,
    )


def about_reviews_screen() -> tuple[str, list[Row]]:
    body = (
        "📖 Отзывы клиентов\n\n" f"Читайте реальные отзывы о студии {STUDIO_NAME} на Яндекс.Картах."
    )
    rows = [
        [_btn("📖 Читать отзывы", url=URL_CLIENT_REVIEWS)],
        [_btn("◀️ К разделу «О студии»", "main:about")],
        main_menu_row(),
    ]
    return hp("ℹ️ О студии → Отзывы клиентов", body), rows


def master_card_screen(code: str, master: dict) -> tuple[str, list[Row]]:
    rows = [
        [_btn("📅 Записаться", f"mb:{code}")],
        [_btn("◀️ К мастерам", "about:masters")],
        main_menu_row(),
    ]
    return hp(f"ℹ️ О студии → Мастера → {master['title']}", master["card"]), rows


_FAQ_LINKS = {
    "pay": ("💬 Написать администратору", URL_PAYMENT),
    "late": ("💬 Написать администратору", URL_LATE),
    "same_day": ("💬 Написать администратору", URL_SAME_DAY),
}


def faq_screen(code: str) -> tuple[str, list[Row]]:
    if code == "contact":
        body = f"📞 {PHONE_DISPLAY}\n(нажмите, чтобы позвонить)"
        rows = [
            [_btn("📞 Позвонить", url=PHONE_TEL)],
            [_btn("✈️ Telegram", url=URL_CONTACT)],
            [_btn("💬 WhatsApp", url=URL_WHATSAPP)],
            [_btn("📱 МАХ", url=URL_MAX)],
            [_btn("◀️ К вопросам", "about:faq")],
            main_menu_row(),
        ]
        return hp("ℹ️ О студии → FAQ → Связь", body), rows

    text = FAQ_TEXTS.get(code, "Информация недоступна.")

    if code == "cancel":
        rows = [
            [_btn("🔄 Перенести запись", url=URL_TRANSFER)],
            [_btn("❌ Отменить запись", url=URL_CANCEL)],
        ]
    elif code in _FAQ_LINKS:
        label, url = _FAQ_LINKS[code]
        rows = [[_btn(label, url=url)]]
    else:
        rows = []

    rows.append([_btn("◀️ К вопросам", "about:faq")])
    rows.append(main_menu_row())
    return hp("ℹ️ О студии → FAQ", text), rows


def outdated_button_screen() -> tuple[str, list[Row]]:
    """Ответ на кнопку из старого сообщения: меню обновилось, показываем новое."""
    body = (
        "🔄 Кнопка устарела — меню обновилось.\n\n" "Выберите раздел заново, ниже всё актуальное."
    )
    return hp("Главное меню", body), [main_menu_row()]


def ask_screen() -> tuple[str, list[Row]]:
    body = (
        "✍️ Задать вопрос администратору\n\n"
        "Перейдите в чат со студией — администратор ответит в ближайшее время."
    )
    rows = [
        [_btn("💬 Написать в чат", url=URL_ASK)],
        main_menu_row(),
    ]
    return hp("✍️ Задать вопрос", body), rows


def ask_followup_screen(sent: bool) -> tuple[str, list[Row]]:
    """Ответ на свободный текст, переданный администратору."""
    if sent:
        body = (
            "✍️ Я передал ваш вопрос администратору. "
            "Он ответит в ближайшее время.\n\n"
            "Если срочно — напишите напрямую:"
        )
    else:
        body = "✍️ Ваш вопрос будет передан администратору.\n\nЕсли срочно — напишите напрямую:"
    rows = [
        [_btn("💬 Написать в чат", url=URL_ASK_FOLLOWUP)],
        main_menu_row(),
    ]
    return hp("✍️ Задать вопрос", body), rows


# ==============================================
# СВОБОДНЫЙ ТЕКСТ
# ==============================================

_TEXT_INTENTS = (
    ("booking", ("записаться", "запись", "запишите")),
    ("prep", ("подготовка", "подготовиться")),
    ("after", ("уход", "после процедуры")),
    ("promo", ("акции", "скидки", "бонусы")),
    ("price", ("цена", "прайс", "стоимость")),
)


def text_intent(text: str) -> str | None:
    """Какое меню показать в ответ на свободный текст."""
    lowered = (text or "").lower()
    for intent, keywords in _TEXT_INTENTS:
        if any(keyword in lowered for keyword in keywords):
            return intent
    return None


def text_intent_screen(intent: str) -> tuple[str, list[Row]] | None:
    if intent == "booking":
        return booking_choice_screen()
    if intent == "prep":
        return prep_menu_screen("Выберите тип:")
    if intent == "after":
        return after_menu_screen("Выберите тип:")
    if intent == "promo":
        return promo_menu_screen("Выберите раздел:")
    if intent == "price":
        return price_menu_screen("Выберите раздел:", depilation_label="🌿 Депиляция")
    return None
