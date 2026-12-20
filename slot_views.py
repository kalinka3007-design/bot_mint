"""Экраны записи по слотам: тексты и клавиатуры без DiKidi и Telegram API.

Функции принимают уже полученные данные (варианты, дни, мастера) и возвращают
готовый текст и строки клавиатуры — их можно проверить тестом.
"""

from __future__ import annotations

from datetime import date

from telegram import InlineKeyboardButton

from content import (
    ABONEMENT_SECTIONS,
    BOOKING,
    PREP_SECTIONS,
    URL_CANCEL,
    URL_MAPS_YANDEX,
    chat_four_hands,
)
from slot_logic import (
    SERVICE_PATH,
    VIRTUAL_SERVICES,
    _format_duration,
    _format_ru_date,
)
from utils import hp

MAX_4H_OPTIONS = 12
MAX_DATES = 10
MAX_CALLBACK_LEN = 60

Row = list[InlineKeyboardButton]


def _btn(label: str, callback_data: str | None = None, url: str | None = None):
    return InlineKeyboardButton(label, callback_data=callback_data, url=url)


def _main_menu_row() -> Row:
    return [_btn("🏠 Главное меню", "main:menu")]


def _back_to_durations_row(has_tree: bool) -> Row:
    back_cb = "slot:back:cats" if has_tree else "book:start_services"
    return [_btn("◀️ К категориям", back_cb)]


def _fits_callback(callback_data: str) -> bool:
    return len(callback_data.encode("utf-8")) <= MAX_CALLBACK_LEN


# ==============================================
# ФИЛЬТР ПАР
# ==============================================


def filterable_masters(options: list[dict]) -> dict[str, str]:
    seen: dict[str, str] = {}
    for option in options:
        seen[option["mid_a"]] = option["name_a"]
        seen[option["mid_b"]] = option["name_b"]
    return seen


def filtered_options(options: list[dict], master_id: str | None) -> list[dict]:
    if master_id:
        return [o for o in options if master_id in (o["mid_a"], o["mid_b"])]
    return options


def _pair_master_name(options: list[dict], master_id: str) -> str:
    return next(
        (
            o["name_a"] if o["mid_a"] == master_id else o["name_b"]
            for o in options
            if master_id in (o["mid_a"], o["mid_b"])
        ),
        "",
    )


# ==============================================
# 4 РУКИ
# ==============================================


def four_hands_list_screen(
    *,
    options: list[dict],
    all_options: list[dict],
    service_name: str,
    filter_mid: str | None,
    filter_reason: str | None,
    context_name: str,
    searched_days: int,
    has_tree: bool,
    show_filters: bool = True,
    show_back: bool = True,
    head_spacer: bool = True,
) -> tuple[str, list[Row]]:
    lines = [f"🤝 {service_name}", ""]
    if filter_mid and filter_reason == "context":
        lines.append(f"👩 Мастер: {context_name}")
    elif filter_mid:
        lines.append(f"👩 Фильтр: только с {_pair_master_name(all_options, filter_mid)}")

    if filter_mid or head_spacer:
        lines.append("")

    n_dates = len({o["date"] for o in options})
    lines.append(f"Найдено вариантов: {len(options)} (на {n_dates} датах)")
    if len(all_options) < MAX_4H_OPTIONS:
        lines.append(f"Поиск расширен на {searched_days} дней.")
    if filter_mid:
        lines.append("")
        if filter_reason == "context":
            lines.append(
                "Показываем пары, где участвует этот мастер. "
                "Нажмите «🔍 Показать все пары», если хотите увидеть других."
            )
        else:
            lines.append(
                "Показываем пары с этим мастером. "
                "Нажмите «🔍 Показать все пары», чтобы увидеть всех."
            )
    lines.append("")

    for i, option in enumerate(options, 1):
        lines.append(
            f"{i}. {option['name_a']} + {option['name_b']} — "
            f"{_format_ru_date(option['date'])} в {option['time']}"
        )

    rows: list[Row] = []
    for i in range(0, len(options), 3):
        rows.append(
            [_btn(str(j + 1), f"slot:4h_pick:{j}") for j in range(i, min(i + 3, len(options)))]
        )

    if show_filters:
        if filter_reason == "context":
            rows.append([_btn("🔍 Показать все пары", "slot:4h_filter:all")])
        else:
            names = list(filterable_masters(all_options).items())
            if len(names) >= 2:
                for i in range(0, len(names), 2):
                    rows.append(
                        [
                            _btn(f"👩 {name}", f"slot:4h_filter:{mid}")
                            for mid, name in names[i : i + 2]
                        ]
                    )
                if filter_mid:
                    rows.append([_btn("🔍 Показать все пары", "slot:4h_filter:all")])

    if show_back:
        rows.append(_back_to_durations_row(has_tree))
    rows.append(_main_menu_row())

    return hp(f"🤝 {service_name}", "\n".join(lines)), rows


def four_hands_confirm_screen(option: dict, service_name: str) -> tuple[str, list[Row]]:
    day = date.fromisoformat(option["date"]).strftime("%d.%m.%Y")

    body = (
        "✅ Вы выбрали:\n\n"
        f"🤝 Услуга: {service_name}\n"
        f"👩 Мастера: {option['name_a']} и {option['name_b']}\n"
        f"📅 Дата: {day}\n"
        f"⏰ Время: {option['time']}\n\n"
        "Будут созданы 2 записи — по одной на каждого мастера, "
        "на одно и то же время.\n\n"
        "Нажмите «Подтвердить», укажите имя и телефон — "
        "и мы запишем вас сразу к обоим мастерам."
    )

    rows = [
        [_btn("✅ Подтвердить запись", "slot:4h_book")],
        [_btn("◀️ К вариантам", "slot:4h_back:list")],
        _main_menu_row(),
    ]
    header = f"🤝 {service_name} → {option['name_a']} + {option['name_b']}"
    return hp(header, body), rows


def four_hands_no_options_screen(
    virtual_code: str,
    reason: str,
    has_tree: bool,
    *,
    admin_label: str = "💬 Написать в чат",
    show_back: bool = True,
) -> tuple[str, list[Row]]:
    service = VIRTUAL_SERVICES.get(virtual_code, {})
    service_name = service.get("name", "Электроэпиляция в 4 руки")

    hours = "3 часа" if virtual_code == "4hands_3h" else "2 часа"
    admin_url = chat_four_hands(hours)

    if reason == "not_enough_masters":
        body = (
            "⚠️ Сейчас недостаточно мастеров, которые выполняют эту услугу.\n\n"
            "Напишите администратору — он подскажет, как организовать процедуру."
        )
    elif reason == "dikidi_error":
        body = (
            "⚠️ Сейчас не удалось получить расписание DiKidi.\n\n"
            "Это не означает, что свободных окон нет. Попробуйте повторить поиск чуть позже."
        )
    elif virtual_code == "4hands_3h":
        body = (
            "⚠️ На 3 часа не нашлось времени, когда два мастера свободны одновременно.\n\n"
            "3 часа — длинный сеанс, два мастера редко свободны одновременно. "
            "На 2 часа найти легче — их проще совместить."
        )
    else:
        body = (
            "⚠️ На ближайшие 37 дней нет подходящих вариантов.\n\n"
            "Напишите администратору — он подскажет, как организовать процедуру."
        )

    rows: list[Row] = []
    if reason == "dikidi_error":
        rows.append([_btn("🔄 Обновить", f"slot:4h_start:{virtual_code}")])
    if virtual_code == "4hands_3h" and reason == "no_slots":
        rows.append([_btn("🤝 Показать варианты на 2 часа", "slot:4h_start:4hands_2h")])
    rows.append([_btn(admin_label, url=admin_url)])
    if show_back:
        rows.append(_back_to_durations_row(has_tree))
    rows.append(_main_menu_row())

    return hp(f"🤝 {service_name}", body), rows


# ==============================================
# ВЕТКА «СНАЧАЛА МАСТЕР»
# ==============================================


def masters_error_screen() -> tuple[str, list[Row]]:
    rows = [
        [_btn("🔄 Обновить", "slot:start")],
        [_btn("◀️ К записи", "main:booking")],
        _main_menu_row(),
    ]
    return "⚠️ Не удалось загрузить мастеров из DiKidi.", rows


def masters_screen(masters: dict[str, str]) -> tuple[str, list[Row]]:
    rows = [[_btn(name, f"slot:master:{mid}")] for mid, name in masters.items()]
    rows.append([_btn("◀️ К записи", "main:booking")])
    rows.append(_main_menu_row())
    return hp("📅 Запись → Мастера", "👩 Выбери специалиста:"), rows


def categories_error_screen(master_id: str) -> tuple[str, list[Row]]:
    rows = [
        [_btn("🔄 Обновить", f"slot:master:{master_id}")],
        [_btn("◀️ К мастерам", "slot:back:masters")],
        _main_menu_row(),
    ]
    return "⚠️ Не удалось загрузить услуги мастера.", rows


def no_service_for_master_screen(master_name: str) -> tuple[str, list[Row]]:
    rows = [
        [_btn("◀️ К мастерам", "slot:back:masters")],
        _main_menu_row(),
    ]
    return f"⚠️ У мастера {master_name} пока нет доступных услуг.", rows


def categories_screen(tree: dict, master_name: str) -> tuple[str, list[Row]]:
    rows = [[_btn(cat["title"], f"slot:cat:{code}")] for code, cat in tree.items()]
    rows.append([_btn("◀️ К мастерам", "slot:back:masters")])
    rows.append(_main_menu_row())
    return (
        hp(f"📅 Запись → {master_name}", f"👩 {master_name}\n\nВыберите тип услуги:"),
        rows,
    )


def category_screen(code: str, cat: dict, master_name: str) -> tuple[str, list[Row]]:
    rows: list[Row] = []
    for sub in cat.get("sub", []):
        rows.append([_btn(sub["title"], f"slot:sub:{code}:{sub['code']}")])
    for idx, service in enumerate(cat.get("services", [])):
        rows.append([_btn(f"{service['name']} — {service['price']}", f"slot:srv:{code}:{idx}")])
    for service in BOOKING.get(code, {}).get("services", []):
        if service.get("virtual"):
            callback_data = f"slot:4h_start:{service['virtual']}"
            if _fits_callback(callback_data):
                rows.append([_btn(f"🤝 {service['name']}", callback_data)])

    rows.append([_btn("◀️ К категориям", "slot:back:cats")])
    rows.append(_main_menu_row())

    hint = "Выберите раздел:" if "sub" in cat else "Выберите услугу:"
    return (
        hp(
            f"📅 Запись → {master_name} → {cat['title']}",
            f"{cat['title']}\n\n{hint}",
        ),
        rows,
    )


def sub_with_subs_screen(
    parent_code: str,
    parent: dict,
    sub: dict,
    master_name: str,
) -> tuple[str, list[Row]]:
    rows = [
        [_btn(sub2["title"], f"slot:sub2:{parent_code}:{sub['code']}:{sub2['code']}")]
        for sub2 in sub["sub"]
    ]
    rows.append([_btn("◀️ К категориям", f"slot:cat:{parent_code}")])
    rows.append(_main_menu_row())
    return (
        hp(
            f"📅 Запись → {master_name} → {parent['title']} → {sub['title']}",
            f"{sub['title']}\n\nВыберите раздел:",
        ),
        rows,
    )


def service_label(service: dict) -> str:
    label = f"{service['name']} — {service['price']}"
    if service.get("duration"):
        label += f" · {_format_duration(service['duration'])}"
    return label


def services_screen(
    services: list[dict],
    *,
    master_name: str,
    parent_code: str,
    breadcrumb: str,
    sub_code: str | None = None,
    sub2_code: str | None = None,
    description: str | None = None,
) -> tuple[str, list[Row]]:
    rows: list[Row] = []
    for idx, service in enumerate(services):
        if sub_code and sub2_code:
            callback_data = f"slot:srv3:{parent_code}:{sub_code}:{sub2_code}:{idx}"
        elif sub_code:
            callback_data = f"slot:srv2:{parent_code}:{sub_code}:{idx}"
        else:
            callback_data = f"slot:srv:{parent_code}:{idx}"
        rows.append([_btn(service_label(service), callback_data)])

    if parent_code == "epilation":
        for service in BOOKING.get("epilation", {}).get("services", []):
            if service.get("virtual"):
                callback_data = f"slot:4h_start:{service['virtual']}"
                if _fits_callback(callback_data):
                    rows.append([_btn(f"🤝 {service['name']}", callback_data)])

    if sub_code and sub2_code:
        back_cb = f"slot:sub:{parent_code}:{sub_code}"
        back_label = "◀️ К разделу"
    elif sub_code:
        back_cb = f"slot:cat:{parent_code}"
        back_label = "◀️ К категории"
    else:
        back_cb = "slot:back:cats"
        back_label = "◀️ К категориям"

    rows.append([_btn(back_label, back_cb)])
    rows.append(_main_menu_row())

    body = f"{breadcrumb}\n\n"
    if description:
        body += f"{description}\n\n"
    body += "Выберите услугу:"

    return hp(f"📅 Запись → {master_name} → {breadcrumb}", body), rows


# ==============================================
# ВЕТКА «УСЛУГА → МАСТЕРА»
# ==============================================


def service_not_found_screen(back_cb: str) -> tuple[str, list[Row]]:
    rows = [
        [_btn("◀️ К услугам", back_cb)],
        _main_menu_row(),
    ]
    return "⚠️ Услуга не найдена.", rows


def no_master_for_service_screen(service: dict, back_cb: str) -> tuple[str, list[Row]]:
    rows = [
        [_btn("◀️ К услугам", back_cb)],
        _main_menu_row(),
    ]
    return (
        f"⚠️ К сожалению, ни один мастер сейчас не выполняет услугу «{service['name']}».",
        rows,
    )


def masters_for_service_screen(
    service: dict,
    masters: dict[str, str],
    back_cb: str,
    *,
    show_back: bool = True,
) -> tuple[str, list[Row]]:
    rows = [[_btn(name, f"slot:msrv_go:{mid}")] for mid, name in masters.items()]
    if show_back:
        rows.append([_btn("◀️ К услугам", back_cb)])
    rows.append(_main_menu_row())
    return (
        hp(
            f"📅 Запись → {service['name']}",
            f"✅ {service['name']} — {service['price']}\n\nВыберите мастера:",
        ),
        rows,
    )


def other_masters_screen(
    service: dict,
    masters: dict[str, str],
    current_master_id: str = "",
) -> tuple[str, list[Row]]:
    """Мастера, которые делают ту же услугу: дата и услуга остаются выбранными."""
    rows = [
        [_btn(name, f"slot:om:{mid}")]
        for mid, name in masters.items()
        if str(mid) != str(current_master_id)
    ]
    rows.append([_btn("◀️ К датам", "slot:back:dates")])
    rows.append(_main_menu_row())
    return (
        hp(
            f"📅 Запись → {service['name']} → Другой мастер",
            f"✅ {service['name']} — {service['price']}\n\n"
            "Выберите мастера — услуга останется та же:",
        ),
        rows,
    )


def stale_session_screen() -> tuple[str, list[Row]]:
    rows = [
        [_btn("🔄 Заново", "slot:start")],
        _main_menu_row(),
    ]
    return "⚠️ Сессия устарела. Начни заново.", rows


def main_menu_only_stale_screen() -> tuple[str, list[Row]]:
    return "⚠️ Сессия устарела. Начни заново.", [_main_menu_row()]


# ==============================================
# ДАТЫ
# ==============================================


def _dates_header(service: dict, master_name: str) -> str:
    header = f"👩 {master_name}\n✅ {service['name']}"
    if service.get("price"):
        header += f" — {service['price']}"
    return header


def prep_and_abonement_rows(service_id: str) -> list[Row]:
    rows: list[Row] = []
    path = SERVICE_PATH.get(service_id)
    if not path:
        return rows
    booking_cb, parent_code = path
    if parent_code in ABONEMENT_SECTIONS:
        callback_data = f"subs:calc:{booking_cb}"
        if _fits_callback(callback_data):
            rows.append([_btn("📦 Абонемент", callback_data)])
    if parent_code in PREP_SECTIONS:
        callback_data = f"prep_srv:{parent_code}:{booking_cb}"
        if _fits_callback(callback_data):
            rows.append([_btn("📚 Как подготовиться", callback_data)])
    return rows


def dates_screen(
    *,
    days: list,
    service: dict,
    master_name: str,
    back_cb: str,
    service_id: str = "",
    had_error: bool = False,
) -> tuple[str, str, list[Row]]:
    """Возвращает (состояние, текст, клавиатура).

    Состояние: "error" — расписание не получено, "empty" — окон нет,
    "list" — есть даты.
    """
    is_msrv = (back_cb or "").startswith("slot:msrv")
    back_label = "◀️ К мастерам" if is_msrv else "◀️ К услугам"
    other_master_cb = "slot:msrv_back" if is_msrv else "slot:om"

    if had_error and not days:
        body = f"{_dates_header(service, master_name)}\n\n⚠️ Не удалось получить расписание.\n\nПопробуйте ещё раз через минуту."
        rows = [
            [_btn("🔄 Обновить", "slot:back:dates")],
            _main_menu_row(),
        ]
        return "error", hp(f"📅 Запись → {master_name} → {service['name']}", body), rows

    if not days:
        body = (
            f"{_dates_header(service, master_name)}\n\n"
            "⚠️ На ближайшие 30 дней свободных окон нет.\n\n"
            "Можно попробовать другого мастера — у него может быть другое расписание."
        )
        rows = [
            [_btn("👩 Другой мастер", other_master_cb)],
            [_btn(back_label, back_cb)],
            _main_menu_row(),
        ]
        return "empty", hp(f"📅 Запись → {master_name} → {service['name']}", body), rows

    rows = [[_btn(_format_ru_date(day), f"slot:date:{day.isoformat()}")] for day, _ in days]
    if len(days) < MAX_DATES:
        body = f"{_dates_header(service, master_name)}\n\nВыберите дату:\n\nНа ближайшие 30 дней больше окон нет."
    else:
        body = f"{_dates_header(service, master_name)}\n\nВыберите дату:"

    if service_id:
        rows.extend(prep_and_abonement_rows(service_id))

    rows.append([_btn(back_label, back_cb)])
    rows.append(_main_menu_row())

    return (
        "list",
        hp(f"📅 Запись → {master_name} → {service['name']}", body),
        rows,
    )


# ==============================================
# ВРЕМЯ
# ==============================================


def _time_buttons(date_str: str, times: list[str]) -> list[Row]:
    return [
        [_btn(t, f"slot:time:{date_str}:{t}") for t in times[i : i + 3]]
        for i in range(0, len(times), 3)
    ]


def times_unavailable_screen(
    date_str: str,
    *,
    day: date | None = None,
    master_name: str = "",
    service_name: str = "",
) -> tuple[str, list[Row]]:
    rows = [
        [_btn("🔄 Обновить", f"slot:date:{date_str}")],
        [_btn("◀️ Другая дата", "slot:back:dates")],
        _main_menu_row(),
    ]
    path = _times_path(master_name, service_name, day)
    body = "⚠️ Не удалось получить расписание. Попробуйте проверить ещё раз."
    return hp(path, body), rows


def times_empty_screen(
    day: date, date_str: str, *, master_name: str = "", service_name: str = ""
) -> tuple[str, list[Row]]:
    rows = [
        [_btn("🔄 Обновить", f"slot:date:{date_str}")],
        [_btn("◀️ Другая дата", "slot:back:dates")],
        _main_menu_row(),
    ]
    body = (
        f"На {day.strftime('%d.%m.%Y')} свободных окон не осталось. "
        "Можно проверить ещё раз или выбрать другую дату."
    )
    return hp(_times_path(master_name, service_name, day), body), rows


def time_taken_screen(
    *,
    day: date,
    date_str: str,
    time_text: str,
    times: list[str],
    master_name: str,
    service_name: str,
) -> tuple[str, list[Row]]:
    """Выбранное время заняли между показом экрана и нажатием кнопки."""
    path = _times_path(master_name, service_name, day)

    if times:
        rows = _time_buttons(date_str, times)
        rows.append([_btn("◀️ Другая дата", "slot:back:dates")])
        rows.append(_main_menu_row())
        body = (
            f"⏳ Время {time_text} только что заняли — так бывает, когда "
            "записываются сразу несколько человек.\n\n"
            "Ниже — что ещё свободно в этот день:"
        )
        return hp(path, body), rows

    rows = [
        [_btn("◀️ Другая дата", "slot:back:dates")],
        _main_menu_row(),
    ]
    body = (
        f"⏳ Время {time_text} только что заняли.\n\n"
        f"На {day.strftime('%d.%m.%Y')} свободных окон больше не осталось — "
        "выберите другую дату."
    )
    return hp(path, body), rows


def _times_path(master_name: str, service_name: str, day: date | None = None) -> str:
    if master_name and service_name:
        path = f"📅 Запись → {master_name} → {service_name}"
    else:
        path = "📅 Запись → Время"
    if day is not None:
        path += f" → {day.strftime('%d.%m')}"
    return path


def times_screen(
    *,
    slots: list,
    day: date,
    date_str: str,
    master_name: str,
    service_name: str,
    service_id: str,
) -> tuple[str, list[Row]]:
    """date_str — исходная дата из callback_data: она же уходит обратно в кнопки."""
    times = [slot.strftime("%H:%M") for slot in slots]

    rows: list[Row] = _time_buttons(date_str, times)
    rows.extend(prep_and_abonement_rows(service_id))
    rows.append([_btn("◀️ Другая дата", "slot:back:dates")])
    rows.append(_main_menu_row())

    body = (
        f"👩 {master_name}\n✅ {service_name}\n"
        f"📅 {day.strftime('%d.%m.%Y')}\n\nВыберите удобное время:"
    )
    return hp(_times_path(master_name, service_name, day), body), rows


# ==============================================
# СБОР КОНТАКТОВ
# ==============================================


def contacts_request_screen(bookings: list[dict]) -> tuple[str, list[Row]]:
    lines = ["📝 Осталось уточнить контакты для записи.\n"]
    for i, booking in enumerate(bookings, 1):
        day = date.fromisoformat(booking["date"]).strftime("%d.%m.%Y")
        lines.append(
            f"{i}. {booking['service_name']} — {booking['master_name']}, {day} в {booking['time']}"
        )
    lines.append("\n\nКак вас зовут?")

    rows = [
        [_btn("◀️ Другое время", "slot:back:dates")],
        [_btn("❌ Отменить", "booking:cancel")],
    ]
    return hp("📅 Запись", "\n".join(lines)), rows


# ==============================================
# ОШИБКИ ОФОРМЛЕНИЯ
# ==============================================

DURATION_CHECK_FAILED = (
    "⚠️ Не удалось проверить длительность услуги в DiKidi.\n"
    "Автоматическая запись не выполнена. Попробуйте позже "
    "или обратитесь к администратору."
)

FOUR_HANDS_DURATION_FAILED = (
    "⚠️ Не удалось проверить длительность услуги у обоих мастеров "
    "в DiKidi.\nАвтоматическая запись в четыре руки не выполнена. "
    "Попробуйте позже или обратитесь к администратору."
)

BOOKING_DATA_MISSING = "⚠️ Не хватает данных для записи. Начните оформление заново."
BOOKING_BUSY = "⏳ Запись уже обрабатывается. Пожалуйста, подождите."
BOOKING_CREATING = "⏳ Создаю и проверяю запись в DiKidi…"


def booking_result_rows(*, full_success: bool, admin_chat_url: str = "") -> list[Row]:
    """Кнопки под итогом записи: у успеха и у провала разные следующие шаги."""
    if full_success:
        rows: list[Row] = [
            [_btn("📍 Как добраться", url=URL_MAPS_YANDEX)],
            [_btn("❌ Отменить запись", url=URL_CANCEL)],
        ]
    elif admin_chat_url:
        rows = [[_btn("💬 Написать в чат", url=admin_chat_url)]]
    else:
        rows = []

    rows.append(_main_menu_row())
    return rows


def restart_rows() -> list[Row]:
    return [
        [_btn("🔄 Начать заново", "slot:start")],
        _main_menu_row(),
    ]


def duration_check_failed_screen() -> tuple[str, list[Row]]:
    return DURATION_CHECK_FAILED, restart_rows()


def four_hands_duration_failed_screen() -> tuple[str, list[Row]]:
    return FOUR_HANDS_DURATION_FAILED, restart_rows()


def main_menu_only_screen(text: str) -> tuple[str, list[Row]]:
    return text, [_main_menu_row()]
