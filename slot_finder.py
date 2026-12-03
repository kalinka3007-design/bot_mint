# slot_finder.py
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from collections import defaultdict
from datetime import date, timedelta
from datetime import time as dtime
from itertools import combinations

from telegram import InlineKeyboardButton, Update
from telegram.ext import ContextTypes

import stats_store
from booking_service import execute_registered_booking, register_booking
from content import ABONEMENT_SECTIONS, BOOKING, chat_url
from dikidi_client import DikidiClient, DikidiError, service_id_from_url
from utils import hp, kb, safe_edit

log = logging.getLogger(__name__)

SLOT_FINDER_PREFIX = "slot:"
COMPANY_ID = os.getenv("DIKIDI_COMPANY_ID", "1330084")
DAYS_AHEAD = 14
MAX_DATES = 5
MAX_CALLBACK_LEN = 60
MASTER_ORDER = ["Алла", "Мария", "Алёна", "Римма", "Зульфия"]
PREP_SECTIONS = ("epilation", "laser", "depilation")

# 4hands
DAYS_4H_INITIAL = 30
DAYS_4H_EXTENDED = 37
MAX_4H_OPTIONS = 12
FOUR_HANDS_INTERVALS = [
    (dtime(10, 0), dtime(13, 0)),
    (dtime(13, 0), dtime(17, 0)),
    (dtime(17, 0), dtime(21, 0)),
]

# Корзина

RU_WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]

dikidi = DikidiClient(COMPANY_ID)

# ==============================================
# ИНДЕКСЫ УСЛУГ
# ==============================================


def _build_indexes():
    by_id: dict[str, dict] = {}
    path: dict[str, tuple[str, str]] = {}
    for cat_code, cat in BOOKING.items():
        for idx, s in enumerate(cat.get("services", [])):
            if s.get("virtual"):
                continue
            sid = service_id_from_url(s.get("url", ""))
            if sid:
                by_id[sid] = s
                path[sid] = (f"srv:{cat_code}:{idx}", cat_code)
        for sub in cat.get("sub", []):
            for idx, s in enumerate(sub.get("services", [])):
                sid = service_id_from_url(s.get("url", ""))
                if sid:
                    by_id[sid] = s
                    path[sid] = (f"srv2:{cat_code}:{sub['code']}:{idx}", cat_code)
            for sub2 in sub.get("sub", []):
                for idx, s in enumerate(sub2.get("services", [])):
                    sid = service_id_from_url(s.get("url", ""))
                    if sid:
                        by_id[sid] = s
                        path[sid] = (
                            f"srv3:{cat_code}:{sub['code']}:{sub2['code']}:{idx}",
                            cat_code,
                        )
    return by_id, path


SERVICE_BY_ID, SERVICE_PATH = _build_indexes()


def _build_virtual_index():
    out = {}
    for cat in BOOKING.values():
        for s in cat.get("services", []):
            if s.get("virtual"):
                out[s["virtual"]] = s
    return out


VIRTUAL_SERVICES = _build_virtual_index()


# ==============================================
# ХЕЛПЕРЫ — форматирование
# ==============================================


def _format_ru_date(d) -> str:
    """date | str(ISO) → 'пт 18.10'"""
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return f"{RU_WEEKDAYS[d.weekday()]} {d.strftime('%d.%m')}"


def _format_duration(minutes) -> str:
    if not minutes:
        return ""
    minutes = int(minutes)
    h, m = divmod(minutes, 60)
    if m == 0:
        return f"{h} ч"
    if h == 0:
        return f"{m} мин"
    return f"{h} ч {m} мин"


# ==============================================
# ХЕЛПЕРЫ — мастера/услуги
# ==============================================


def _sort_masters(masters: dict[str, str]):
    def key(kv):
        _, name = kv
        idx = next((i for i, n in enumerate(MASTER_ORDER) if n.lower() in name.lower()), 999)
        return (idx, name.lower())

    return sorted(masters.items(), key=key)


def _filter_node(node: dict, dikidi_ids: set[str]) -> dict | None:
    new = dict(node)
    if "services" in node:
        services = [
            s
            for s in node["services"]
            if not s.get("virtual") and service_id_from_url(s.get("url", "")) in dikidi_ids
        ]
        if services:
            new["services"] = services
        else:
            new.pop("services", None)
    if "sub" in node:
        subs = []
        for sub in node["sub"]:
            filtered = _filter_node(sub, dikidi_ids)
            if filtered:
                subs.append(filtered)
        if subs:
            new["sub"] = subs
        else:
            new.pop("sub", None)
    if "services" not in new and "sub" not in new:
        return None
    return new


def _filter_booking(booking: dict, dikidi_ids: set[str]) -> dict:
    result = {}
    for cat_code, cat in booking.items():
        filtered = _filter_node(cat, dikidi_ids)
        if filtered:
            result[cat_code] = filtered
    return result


def _clear_master_state(user_data: dict):
    for k in (
        "slot_master_id",
        "slot_master_name",
        "slot_tree",
        "slot_path",
        "slot_service_id",
        "slot_service_name",
        "slot_service_url",
        "slot_service_booking_cb",
        "slot_service_parent_code",
        "slot_back_to_services",
        "slot_day",
        "slot_selected_time",
    ):
        user_data.pop(k, None)


def _clear_msrv_state(user_data: dict):
    user_data.pop("slot_msrv_sid", None)
    user_data.pop("slot_msrv_back_cb", None)


def _clear_4h_state(user_data: dict):
    for k in (
        "4h_all_options",
        "4h_virtual",
        "4h_service_name",
        "4h_filter_mid",
        "4h_filter_reason",
        "4h_context_name",
        "4h_selected",
        "4h_searched_days",
    ):
        user_data.pop(k, None)


# ==============================================
# ХЕЛПЕРЫ — поиск слотов
# ==============================================


async def _check_days(service_ids, master_id, days_ahead=DAYS_AHEAD):
    """Возвращает (found_days, had_error). service_ids: str | list[str]."""
    today = date.today()
    had_error = False

    async def check(day):
        nonlocal had_error
        try:
            slots = await dikidi.available_slots(service_ids, master_id, day)
            return (day, slots) if slots else None
        except DikidiError as e:
            log.warning("slot check %s %s: %s", service_ids, day, e)
            had_error = True
            return None

    results = await asyncio.gather(*(check(today + timedelta(days=i)) for i in range(days_ahead)))
    found = [r for r in results if r]
    found.sort(key=lambda x: x[0])
    return found[:MAX_DATES], had_error


async def _masters_for_service(sid: str) -> dict[str, str]:
    try:
        masters = await dikidi.get_masters()
    except DikidiError as e:
        log.warning("masters for service: %s", e)
        return {}

    async def has_service(mid: str) -> bool:
        try:
            cats = await dikidi.get_service_categories(mid)
            for cat in cats.values():
                if sid in cat["services"]:
                    return True
            return False
        except DikidiError as e:
            log.warning("check master %s for service %s: %s", mid, sid, e)
            return False

    results = await asyncio.gather(*(has_service(mid) for mid in masters))
    return {mid: name for (mid, name), ok in zip(masters.items(), results, strict=False) if ok}


async def _master_service_matrix(service_ids: set[str]) -> dict[str, dict]:
    """Вернуть мастеров и наборы услуг, которые каждый из них выполняет."""
    try:
        masters = await dikidi.get_masters()
    except DikidiError as e:
        log.warning("master service matrix: %s", e)
        return {}

    async def load(mid: str, name: str):
        try:
            cats = await dikidi.get_service_categories(mid)
        except DikidiError as e:
            log.warning("master %s service matrix: %s", mid, e)
            return mid, name, set()
        available = set()
        for cat in cats.values():
            available.update(str(service_id) for service_id in cat.get("services", {}))
        return mid, name, available.intersection(service_ids)

    loaded = await asyncio.gather(*(load(mid, name) for mid, name in masters.items()))
    return {mid: {"name": name, "service_ids": available} for mid, name, available in loaded}


def _service_category(sid: str) -> str:
    path = SERVICE_PATH.get(sid)
    return path[1] if path else "other"


def _service_entry(sid: str) -> dict:
    service = SERVICE_BY_ID[sid]
    return {
        "service_id": sid,
        "name": service["name"],
        "price": service.get("price", ""),
        "time": service.get("duration"),
        "parent_code": _service_category(sid),
    }


def _prep_and_abonement_rows(sid: str) -> list:
    rows = []
    path = SERVICE_PATH.get(sid)
    if not path:
        return rows
    booking_cb, parent_code = path
    if parent_code in ABONEMENT_SECTIONS:
        cb = f"sub_calc:{booking_cb}"
        if len(cb.encode("utf-8")) <= MAX_CALLBACK_LEN:
            rows.append([InlineKeyboardButton("📦 Узнать про абонемент", callback_data=cb)])
    if parent_code in PREP_SECTIONS:
        cb = f"prep_srv:{parent_code}:{booking_cb}"
        if len(cb.encode("utf-8")) <= MAX_CALLBACK_LEN:
            rows.append([InlineKeyboardButton("📚 Как подготовиться", callback_data=cb)])
    return rows


# ==============================================
# КОРЗИНА — низкоуровневые хелперы
# ==============================================

# ==============================================
# 4HANDS — поиск и рендер
# ==============================================


async def _4h_search_range(
    base_sid: str, masters: dict[str, str], days_from: int = 0, days_to: int = None
) -> tuple[list[dict], bool]:
    """Возвращает (options, had_error)."""
    if days_to is None:
        days_to = days_from + DAYS_4H_INITIAL

    today = date.today()
    d_start = today + timedelta(days=days_from)
    d_end = today + timedelta(days=days_to)
    had_error = False

    # Шаг 1: get_dates для всех мастеров параллельно
    async def fetch_dates(mid):
        nonlocal had_error
        try:
            return (mid, await dikidi.get_dates(base_sid, mid, d_start, d_end))
        except DikidiError as e:
            log.warning("4h get_dates %s: %s", mid, e)
            had_error = True
            return (mid, [])

    master_dates_list = await asyncio.gather(*(fetch_dates(mid) for mid in masters))
    master_dates = dict(master_dates_list)

    # Шаг 2: собираем нужные (master, date)
    pairs = list(combinations(masters.keys(), 2))
    needed: set[tuple[str, str]] = set()
    for mid_a, mid_b in pairs:
        common = set(master_dates.get(mid_a, [])) & set(master_dates.get(mid_b, []))
        for d in common:
            needed.add((mid_a, d))
            needed.add((mid_b, d))

    if not needed:
        return [], had_error

    # Шаг 3: available_slots параллельно
    async def fetch_slots(mid, date_str):
        nonlocal had_error
        try:
            day = date.fromisoformat(date_str)
            return ((mid, date_str), await dikidi.available_slots(base_sid, mid, day))
        except (DikidiError, ValueError) as e:
            log.warning("4h slots %s %s: %s", mid, date_str, e)
            had_error = True
            return ((mid, date_str), [])

    slot_results = await asyncio.gather(*(fetch_slots(mid, d) for mid, d in needed))
    master_slots = dict(slot_results)

    # Шаг 4: пересечение
    options = []
    for mid_a, mid_b in pairs:
        common_dates = set(master_dates.get(mid_a, [])) & set(master_dates.get(mid_b, []))
        for date_str in common_dates:
            times_a = {t.strftime("%H:%M") for t in master_slots.get((mid_a, date_str), [])}
            times_b = {t.strftime("%H:%M") for t in master_slots.get((mid_b, date_str), [])}
            for t in sorted(times_a & times_b):
                options.append(
                    {
                        "mid_a": mid_a,
                        "name_a": masters[mid_a],
                        "mid_b": mid_b,
                        "name_b": masters[mid_b],
                        "date": date_str,
                        "time": t,
                    }
                )

    return options, had_error


def _diversify_slots(options: list[dict]) -> list[dict]:
    """
    ≤2 на (pair, date, interval)
    ≤3 на (pair, date)
    """
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for opt in options:
        key = (opt["mid_a"], opt["mid_b"], opt["date"])
        groups[key].append(opt)

    result: list[dict] = []
    for _key, group in groups.items():
        intervals: dict[str, list[dict]] = {
            "early": [],
            "mid": [],
            "late": [],
            "outside": [],
        }
        for opt in group:
            t = dtime.fromisoformat(opt["time"])
            if dtime(10, 0) <= t < dtime(13, 0):
                intervals["early"].append(opt)
            elif dtime(13, 0) <= t < dtime(17, 0):
                intervals["mid"].append(opt)
            elif dtime(17, 0) <= t < dtime(21, 0):
                intervals["late"].append(opt)
            else:
                intervals["outside"].append(opt)

        for k in intervals:
            intervals[k].sort(key=lambda o: o["time"])
            if len(intervals[k]) > 2:
                intervals[k] = [intervals[k][0], intervals[k][-1]]

        picked: list[dict] = []
        order = ["early", "mid", "late", "outside"]
        while len(picked) < 3:
            progress = False
            for name in order:
                if len(picked) >= 3:
                    break
                if intervals[name]:
                    picked.append(intervals[name].pop(0))
                    progress = True
            if not progress:
                break
        result.extend(picked)

    return result


async def _4h_search(base_sid: str) -> tuple[list[dict], str | None, int]:
    masters = await _masters_for_service(base_sid)
    if len(masters) < 2:
        return [], "not_enough_masters", 0

    options, err1 = await _4h_search_range(base_sid, masters, days_from=0, days_to=DAYS_4H_INITIAL)
    options = _diversify_slots(options)
    days = DAYS_4H_INITIAL
    err2 = False

    if len(options) < MAX_4H_OPTIONS:
        extra, err2 = await _4h_search_range(
            base_sid, masters, days_from=DAYS_4H_INITIAL, days_to=DAYS_4H_EXTENDED
        )
        extra = _diversify_slots(extra)
        seen = {(o["mid_a"], o["mid_b"], o["date"], o["time"]) for o in options}
        for opt in extra:
            k = (opt["mid_a"], opt["mid_b"], opt["date"], opt["time"])
            if k not in seen:
                options.append(opt)
                seen.add(k)
        days = DAYS_4H_EXTENDED

    options.sort(key=lambda o: (o["date"], o["time"]))
    options = options[:MAX_4H_OPTIONS]
    return options, None, days


def _get_filterable_masters(context) -> dict[str, str]:
    opts = context.user_data.get("4h_all_options", [])
    seen: dict[str, str] = {}
    for o in opts:
        seen[o["mid_a"]] = o["name_a"]
        seen[o["mid_b"]] = o["name_b"]
    return seen


def _get_filtered_options(context) -> list[dict]:
    opts = context.user_data.get("4h_all_options", [])
    mid = context.user_data.get("4h_filter_mid")
    if mid:
        return [o for o in opts if mid in (o["mid_a"], o["mid_b"])]
    return opts


async def slot_4h_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = q.data.split(":", 2)
    if len(parts) < 3:
        await safe_edit(q, context, "⚠️ Некорректный вызов.")
        return
    virtual_code = parts[2]
    service = VIRTUAL_SERVICES.get(virtual_code)
    if not service:
        await safe_edit(q, context, "⚠️ Услуга не найдена.")
        return

    stats_store.bump("funnel.4hands_used")
    stats_store.save()

    options, error, days = await _4h_search(service["base_service_id"])

    if error == "not_enough_masters":
        await _render_4h_no_options(update, context, virtual_code, "not_enough_masters")
        return
    if not options:
        await _render_4h_no_options(update, context, virtual_code, "no_slots")
        return

    context.user_data["4h_all_options"] = options
    context.user_data["4h_virtual"] = virtual_code
    context.user_data["4h_service_name"] = service["name"]
    context.user_data["4h_searched_days"] = days

    # Автофильтр по контекстному мастеру (из новой ветки)
    ctx_mid = context.user_data.get("slot_master_id")
    ctx_name = context.user_data.get("slot_master_name")
    if ctx_mid and any(ctx_mid in (o["mid_a"], o["mid_b"]) for o in options):
        context.user_data["4h_filter_mid"] = ctx_mid
        context.user_data["4h_filter_reason"] = "context"
        context.user_data["4h_context_name"] = ctx_name
    else:
        context.user_data["4h_filter_mid"] = None
        context.user_data["4h_filter_reason"] = None
        context.user_data["4h_context_name"] = None

    await _render_4h_list(update, context)


async def _render_4h_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    options = _get_filtered_options(context)
    all_opts = context.user_data.get("4h_all_options", [])
    service_name = context.user_data.get("4h_service_name", "")
    filter_mid = context.user_data.get("4h_filter_mid")
    reason = context.user_data.get("4h_filter_reason")
    ctx_name = context.user_data.get("4h_context_name", "")

    lines = [f"🤝 {service_name}", ""]
    if filter_mid and reason == "context":
        lines.append(f"👩 Мастер: {ctx_name}")
    elif filter_mid:
        fname = next(
            (
                o["name_a"] if o["mid_a"] == filter_mid else o["name_b"]
                for o in all_opts
                if filter_mid in (o["mid_a"], o["mid_b"])
            ),
            "",
        )
        lines.append(f"👩 Фильтр: только с {fname}")

    n_dates = len({o["date"] for o in options})
    lines.append("")
    lines.append(f"Найдено вариантов: {len(options)} (на {n_dates} датах)")
    if len(all_opts) < MAX_4H_OPTIONS:
        lines.append(f"Поиск расширен на {context.user_data.get('4h_searched_days', 30)} дней.")
    if filter_mid:
        lines.append("")
        if reason == "context":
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

    for i, o in enumerate(options, 1):
        lines.append(
            f"{i}. {o['name_a']} + {o['name_b']} — {_format_ru_date(o['date'])} в {o['time']}"
        )

    rows = []
    for i in range(0, len(options), 3):
        row = [
            InlineKeyboardButton(str(j + 1), callback_data=f"slot:4h_pick:{j}")
            for j in range(i, min(i + 3, len(options)))
        ]
        rows.append(row)

    if reason == "context":
        rows.append(
            [InlineKeyboardButton("🔍 Показать все пары", callback_data="slot:4h_filter:all")]
        )
    else:
        filterable = _get_filterable_masters(context)
        if len(filterable) >= 2:
            names = list(filterable.items())
            for i in range(0, len(names), 2):
                row = [
                    InlineKeyboardButton(f"👩 {name}", callback_data=f"slot:4h_filter:{mid}")
                    for mid, name in names[i : i + 2]
                ]
                rows.append(row)
            if filter_mid:
                rows.append(
                    [
                        InlineKeyboardButton(
                            "🔍 Показать все пары", callback_data="slot:4h_filter:all"
                        )
                    ]
                )

    back_cb = "slot:back:cats" if context.user_data.get("slot_tree") else "book:start_services"
    rows.append([InlineKeyboardButton("◀️ К выбору длительности", callback_data=back_cb)])
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    await safe_edit(q, context, hp(f"🤝 {service_name}", "\n".join(lines)), kb(*rows))


async def slot_4h_filter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = q.data.split(":", 2)
    mid = parts[2] if len(parts) > 2 else "all"
    if mid == "all":
        context.user_data["4h_filter_mid"] = None
    else:
        context.user_data["4h_filter_mid"] = mid
    context.user_data["4h_filter_reason"] = None
    await _render_4h_list(update, context)


async def slot_4h_pick(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    try:
        idx = int(q.data.split(":", 2)[2])
    except (ValueError, IndexError):
        await _render_4h_list(update, context)
        return
    options = _get_filtered_options(context)
    if idx >= len(options):
        await _render_4h_list(update, context)
        return
    context.user_data["4h_selected"] = options[idx]
    await _render_4h_confirm(update, context)


async def _render_4h_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    opt = context.user_data.get("4h_selected")
    service_name = context.user_data.get("4h_service_name", "")
    if not opt:
        await _render_4h_list(update, context)
        return

    day = date.fromisoformat(opt["date"]).strftime("%d.%m.%Y")

    text = (
        "✅ Вы выбрали:\n\n"
        f"🤝 Услуга: {service_name}\n"
        f"👩 Мастера: {opt['name_a']} и {opt['name_b']}\n"
        f"📅 Дата: {day}\n"
        f"⏰ Время: {opt['time']}\n\n"
        "Будут созданы 2 записи — по одной на каждого мастера, "
        "на одно и то же время.\n\n"
        "Нажмите «Подтвердить», укажите имя и телефон — "
        "и мы запишем вас сразу к обоим мастерам."
    )

    keyboard = [
        [InlineKeyboardButton("✅ Подтвердить запись", callback_data="slot:4h_book")],
        [InlineKeyboardButton("◀️ К вариантам", callback_data="slot:4h_back:list")],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
    ]

    await safe_edit(
        q,
        context,
        hp(f"🤝 {service_name} → {opt['name_a']} + {opt['name_b']}", text),
        kb(*keyboard),
    )


async def _render_4h_no_options(
    update: Update, context: ContextTypes.DEFAULT_TYPE, virtual_code: str, reason: str
):
    q = update.callback_query
    service = VIRTUAL_SERVICES.get(virtual_code, {})
    sname = service.get("name", "Электроэпиляция в 4 руки")

    msg = (
        f"Здравствуйте! Хочу записаться на {sname.lower()}. Подскажите, как это можно организовать."
    )
    admin_url = chat_url(msg)

    if reason == "not_enough_masters":
        body = (
            "⚠️ Сейчас недостаточно мастеров, которые выполняют эту услугу.\n\n"
            "Напишите администратору — он подскажет, как организовать процедуру."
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

    rows = []
    if virtual_code == "4hands_3h" and reason == "no_slots":
        rows.append(
            [
                InlineKeyboardButton(
                    "🤝 Показать варианты на 2 часа",
                    callback_data="slot:4h_start:4hands_2h",
                )
            ]
        )
    rows.append([InlineKeyboardButton("💬 Уточнить время у администратора", url=admin_url)])
    back_cb = "slot:back:cats" if context.user_data.get("slot_tree") else "book:start_services"
    rows.append([InlineKeyboardButton("◀️ К выбору длительности", callback_data=back_cb)])
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    await safe_edit(q, context, hp(f"🤝 {sname}", body), kb(*rows))


# ==============================================
# ВЕТКА «СНАЧАЛА МАСТЕР»
# ==============================================


async def slot_show_masters(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    _clear_master_state(context.user_data)
    _clear_msrv_state(context.user_data)
    _clear_4h_state(context.user_data)
    try:
        masters = await dikidi.get_masters()
    except DikidiError as e:
        log.warning("slot masters: %s", e)
        await safe_edit(
            q,
            context,
            "⚠️ Не удалось загрузить мастеров из DiKidi.",
            kb(
                [InlineKeyboardButton("🔄 Повторить поиск времени", callback_data="slot:start")],
                [InlineKeyboardButton("◀️ К выбору записи", callback_data="main:booking")],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return
    context.user_data["slot_masters"] = dict(_sort_masters(masters))
    rows = [
        [InlineKeyboardButton(n, callback_data=f"slot:master:{mid}")]
        for mid, n in context.user_data["slot_masters"].items()
    ]
    rows.append([InlineKeyboardButton("◀️ К выбору записи", callback_data="main:booking")])
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])
    await safe_edit(
        q,
        context,
        hp("📅 Хочу записаться → Мастера", "👩 Выбери специалиста:"),
        kb(*rows),
    )


async def slot_choose_master(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    mid = q.data.split(":", 2)[2]
    name = context.user_data.get("slot_masters", {}).get(mid)
    if not name:
        await slot_show_masters(update, context)
        return

    stats_store.bump("funnel.master")
    stats_store.save()

    context.user_data["slot_master_id"] = mid
    context.user_data["slot_master_name"] = name
    for k in (
        "slot_path",
        "slot_service_id",
        "slot_service_name",
        "slot_service_url",
        "slot_service_booking_cb",
        "slot_service_parent_code",
        "slot_back_to_services",
        "slot_day",
        "slot_selected_time",
    ):
        context.user_data.pop(k, None)
    _clear_4h_state(context.user_data)

    try:
        dikidi_cats = await dikidi.get_service_categories(mid)
    except DikidiError as e:
        log.warning("slot cats for %s: %s", mid, e)
        await safe_edit(
            q,
            context,
            "⚠️ Не удалось загрузить услуги мастера.",
            kb(
                [
                    InlineKeyboardButton(
                        "🔄 Повторить поиск времени", callback_data=f"slot:master:{mid}"
                    )
                ],
                [InlineKeyboardButton("◀️ К мастерам", callback_data="slot:back:masters")],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return

    dikidi_ids: set[str] = set()
    for cat in dikidi_cats.values():
        dikidi_ids.update(cat["services"].keys())

    filtered = _filter_booking(BOOKING, dikidi_ids)
    if not filtered:
        await safe_edit(
            q,
            context,
            f"⚠️ У мастера {name} пока нет доступных услуг.",
            kb(
                [InlineKeyboardButton("◀️ К мастерам", callback_data="slot:back:masters")],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return

    context.user_data["slot_tree"] = filtered
    context.user_data["slot_path"] = []
    await _render_categories(update, context)


async def _render_categories(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    tree = context.user_data.get("slot_tree")
    if not tree:
        await slot_show_masters(update, context)
        return
    name = context.user_data.get("slot_master_name", "")
    rows = [
        [InlineKeyboardButton(cat["title"], callback_data=f"slot:cat:{code}")]
        for code, cat in tree.items()
    ]
    rows.append([InlineKeyboardButton("◀️ К мастерам", callback_data="slot:back:masters")])
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])
    await safe_edit(
        q,
        context,
        hp(f"📅 Хочу записаться → {name}", f"👩 {name}\n\nВыберите тип услуги:"),
        kb(*rows),
    )


async def slot_show_category(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    code = q.data.split(":", 2)[2]
    tree = context.user_data.get("slot_tree") or {}
    cat = tree.get(code)
    if not cat:
        await _render_categories(update, context)
        return

    stats_store.bump("funnel.category")
    stats_store.bump_category(code)
    stats_store.save()

    context.user_data["slot_path"] = [code]
    name = context.user_data["slot_master_name"]

    rows = []
    if "sub" in cat:
        for sub in cat["sub"]:
            rows.append(
                [InlineKeyboardButton(sub["title"], callback_data=f"slot:sub:{code}:{sub['code']}")]
            )
    if "services" in cat:
        for i, s in enumerate(cat["services"]):
            rows.append(
                [
                    InlineKeyboardButton(
                        f"{s['name']} — {s['price']}",
                        callback_data=f"slot:srv:{code}:{i}",
                    )
                ]
            )
    for s in BOOKING.get(code, {}).get("services", []):
        if s.get("virtual"):
            cb = f"slot:4h_start:{s['virtual']}"
            if len(cb.encode("utf-8")) <= MAX_CALLBACK_LEN:
                rows.append([InlineKeyboardButton(f"🤝 {s['name']}", callback_data=cb)])

    rows.append([InlineKeyboardButton("◀️ К категориям", callback_data="slot:back:cats")])
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    hint = "Выберите раздел:" if "sub" in cat else "Выберите услугу:"
    await safe_edit(
        q,
        context,
        hp(f"📅 Хочу записаться → {name} → {cat['title']}", f"{cat['title']}\n\n{hint}"),
        kb(*rows),
    )


async def slot_show_sub(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = q.data.split(":")
    parent_code, sub_code = parts[2], parts[3]
    tree = context.user_data.get("slot_tree") or {}
    parent = tree.get(parent_code)
    if not parent or "sub" not in parent:
        await _render_categories(update, context)
        return
    sub = next((s for s in parent["sub"] if s["code"] == sub_code), None)
    if not sub:
        await _render_categories(update, context)
        return

    context.user_data["slot_path"] = [parent_code, sub_code]
    name = context.user_data.get("slot_master_name")

    if "sub" in sub:
        rows = [
            [
                InlineKeyboardButton(
                    sub2["title"],
                    callback_data=f"slot:sub2:{parent_code}:{sub_code}:{sub2['code']}",
                )
            ]
            for sub2 in sub["sub"]
        ]
        rows.append(
            [InlineKeyboardButton("◀️ К категориям", callback_data=f"slot:cat:{parent_code}")]
        )
        rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])
        await safe_edit(
            q,
            context,
            hp(
                f"📅 Хочу записаться → {name} → {parent['title']} → {sub['title']}",
                f"{sub['title']}\n\nВыберите раздел:",
            ),
            kb(*rows),
        )
        return

    await _render_services(
        update,
        context,
        sub["services"],
        parent_code=parent_code,
        sub_code=sub_code,
        breadcrumb=sub["title"],
        description=sub.get("description"),
    )


async def slot_show_sub2(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = q.data.split(":")
    parent_code, sub_code, sub2_code = parts[2], parts[3], parts[4]
    tree = context.user_data.get("slot_tree") or {}
    try:
        parent = tree[parent_code]
        sub = next(s for s in parent["sub"] if s["code"] == sub_code)
        sub2 = next(s for s in sub["sub"] if s["code"] == sub2_code)
    except (KeyError, StopIteration):
        await _render_categories(update, context)
        return

    context.user_data["slot_path"] = [parent_code, sub_code, sub2_code]
    await _render_services(
        update,
        context,
        sub2["services"],
        parent_code=parent_code,
        sub_code=sub_code,
        sub2_code=sub2_code,
        breadcrumb=sub2["title"],
    )


async def _render_services(
    update,
    context,
    services,
    parent_code,
    sub_code=None,
    sub2_code=None,
    breadcrumb="",
    description=None,
):
    q = update.callback_query
    name = context.user_data["slot_master_name"]

    rows = []
    for idx, s in enumerate(services):
        if sub_code and sub2_code:
            cb = f"slot:srv3:{parent_code}:{sub_code}:{sub2_code}:{idx}"
        elif sub_code:
            cb = f"slot:srv2:{parent_code}:{sub_code}:{idx}"
        else:
            cb = f"slot:srv:{parent_code}:{idx}"
        label = f"{s['name']} — {s['price']}"
        if s.get("duration"):
            label += f" · {_format_duration(s['duration'])}"
        rows.append([InlineKeyboardButton(label, callback_data=cb)])

    if parent_code == "epilation":
        for s in BOOKING.get("epilation", {}).get("services", []):
            if s.get("virtual"):
                cb = f"slot:4h_start:{s['virtual']}"
                if len(cb.encode("utf-8")) <= MAX_CALLBACK_LEN:
                    rows.append([InlineKeyboardButton(f"🤝 {s['name']}", callback_data=cb)])

    if sub_code and sub2_code:
        back_cb = f"slot:sub:{parent_code}:{sub_code}"
    elif sub_code:
        back_cb = f"slot:cat:{parent_code}"
    else:
        back_cb = "slot:back:cats"

    rows.append([InlineKeyboardButton("◀️ Назад", callback_data=back_cb)])
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    text = f"{breadcrumb}\n\n"
    if description:
        text += f"{description}\n\n"
    text += "Выберите услугу:"

    await safe_edit(q, context, hp(f"📅 Хочу записаться → {name} → {breadcrumb}", text), kb(*rows))


# ==============================================
# СТАРАЯ ВЕТКА: УСЛУГА → МАСТЕРА ДЛЯ НЕЁ
# ==============================================


async def slot_show_masters_for_service(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = q.data.split(":", 3)
    if len(parts) < 4:
        await safe_edit(q, context, "⚠️ Некорректный вызов.")
        return
    sid, back_cb = parts[2], parts[3]

    service = SERVICE_BY_ID.get(sid)
    if not service:
        await safe_edit(
            q,
            context,
            "⚠️ Услуга не найдена.",
            kb(
                [InlineKeyboardButton("◀️ Назад", callback_data=back_cb)],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return

    stats_store.bump("funnel.masters_for_service")
    stats_store.save()

    context.user_data["slot_msrv_sid"] = sid
    context.user_data["slot_msrv_back_cb"] = back_cb

    filtered = await _masters_for_service(sid)
    if not filtered:
        await safe_edit(
            q,
            context,
            f"⚠️ К сожалению, ни один мастер сейчас не выполняет услугу «{service['name']}».",
            kb(
                [InlineKeyboardButton("◀️ Вернуться к услугам", callback_data=back_cb)],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return

    sorted_masters = dict(_sort_masters(filtered))
    context.user_data["slot_msrv_masters"] = sorted_masters

    rows = [
        [InlineKeyboardButton(n, callback_data=f"slot:msrv_go:{mid}")]
        for mid, n in sorted_masters.items()
    ]
    rows.append([InlineKeyboardButton("◀️ Вернуться к услугам", callback_data=back_cb)])
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    await safe_edit(
        q,
        context,
        hp(
            f"📅 Хочу записаться → {service['name']}",
            f"✅ {service['name']} — {service['price']}\n\nВыберите мастера:",
        ),
        kb(*rows),
    )


async def _msrv_back_render(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    sid = context.user_data.get("slot_msrv_sid")
    if not sid:
        await slot_show_masters(update, context)
        return
    service = SERVICE_BY_ID.get(sid)
    if not service:
        await slot_show_masters(update, context)
        return
    filtered = await _masters_for_service(sid)
    sorted_masters = dict(_sort_masters(filtered))
    context.user_data["slot_msrv_masters"] = sorted_masters
    back_cb = context.user_data.get("slot_msrv_back_cb") or "main:booking"

    rows = [
        [InlineKeyboardButton(n, callback_data=f"slot:msrv_go:{mid}")]
        for mid, n in sorted_masters.items()
    ]
    rows.append([InlineKeyboardButton("◀️ Вернуться к услугам", callback_data=back_cb)])
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])
    await safe_edit(
        q,
        context,
        hp(
            f"📅 Хочу записаться → {service['name']}",
            f"✅ {service['name']} — {service['price']}\n\nВыберите мастера:",
        ),
        kb(*rows),
    )


async def slot_msrv_choose_master(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    mid = q.data.split(":", 2)[2]
    sid = context.user_data.get("slot_msrv_sid")
    if not sid:
        await safe_edit(
            q,
            context,
            "⚠️ Сессия устарела. Начни заново.",
            kb([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]),
        )
        return

    name = context.user_data.get("slot_msrv_masters", {}).get(mid)
    if not name:
        await _msrv_back_render(update, context)
        return

    service = SERVICE_BY_ID.get(sid)
    path = SERVICE_PATH.get(sid)
    if not service or not path:
        await safe_edit(
            q,
            context,
            "⚠️ Услуга не найдена. Начни заново.",
            kb([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]),
        )
        return

    booking_cb, parent_code = path

    context.user_data["slot_master_id"] = mid
    context.user_data["slot_master_name"] = name
    context.user_data["slot_service_id"] = sid
    context.user_data["slot_service_name"] = service["name"]
    context.user_data["slot_service_url"] = service.get("url", "")
    context.user_data["slot_service_booking_cb"] = booking_cb
    context.user_data["slot_service_parent_code"] = parent_code
    context.user_data["slot_back_to_services"] = "slot:msrv_back"

    await _render_dates_from_state(q, context)


# ==============================================
# НОВАЯ ВЕТКА: УСЛУГА → 14 ДНЕЙ
# ==============================================


async def slot_choose_service(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    s, back_cb = _parse_service_cb(q.data, context)
    if not s:
        await _render_categories(update, context)
        return

    sid = service_id_from_url(s.get("url", ""))
    if not sid:
        await safe_edit(
            q,
            context,
            "⚠️ У этой услуги нет онлайн-записи DiKidi.",
            kb(
                [InlineKeyboardButton("◀️ Назад", callback_data=back_cb)],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return

    stats_store.bump("funnel.service")
    stats_store.save()

    path = SERVICE_PATH.get(sid)
    booking_cb = path[0] if path else None
    parent_code = path[1] if path else None

    context.user_data["slot_service_id"] = sid
    context.user_data["slot_service_name"] = s["name"]
    context.user_data["slot_service_url"] = s.get("url", "")
    context.user_data["slot_service_booking_cb"] = booking_cb
    context.user_data["slot_service_parent_code"] = parent_code
    context.user_data["slot_back_to_services"] = back_cb
    context.user_data["slot_service_time"] = s.get("duration")
    context.user_data["slot_service_price"] = s.get("price", "")

    await _render_dates_from_state(q, context)


def _parse_service_cb(data: str, context):
    parts = data.split(":")
    tree = context.user_data.get("slot_tree") or {}
    try:
        if parts[1] == "srv" and len(parts) == 4:
            code, idx = parts[2], int(parts[3])
            cat = tree.get(code)
            if cat and "services" in cat:
                return cat["services"][idx], f"slot:cat:{code}"
        elif parts[1] == "srv2" and len(parts) == 5:
            parent_code, sub_code, idx = parts[2], parts[3], int(parts[4])
            parent = tree[parent_code]
            sub = next(s for s in parent["sub"] if s["code"] == sub_code)
            return sub["services"][idx], f"slot:sub:{parent_code}:{sub_code}"
        elif parts[1] == "srv3" and len(parts) == 6:
            parent_code, sub_code, sub2_code, idx = (
                parts[2],
                parts[3],
                parts[4],
                int(parts[5]),
            )
            parent = tree[parent_code]
            sub = next(s for s in parent["sub"] if s["code"] == sub_code)
            sub2 = next(s for s in sub["sub"] if s["code"] == sub2_code)
            return sub2["services"][idx], f"slot:sub2:{parent_code}:{sub_code}:{sub2_code}"
    except (KeyError, IndexError, ValueError, StopIteration):
        return None, ""
    return None, ""


# ==============================================
# ЭКРАН ДАТ (общий)
# ==============================================


async def _render_dates_from_state(q, context, from_cart: bool = False):
    sid = context.user_data.get("slot_service_id")
    mid = context.user_data.get("slot_master_id")
    sname = context.user_data.get("slot_service_name", "")
    mname = context.user_data.get("slot_master_name", "")
    back_cb = context.user_data.get("slot_back_to_services") or "slot:back:cats"
    if not sid or not mid:
        await slot_show_masters(None, context)
        return

    service = SERVICE_BY_ID.get(sid) or {"name": sname, "price": ""}
    days, had_error = await _check_days(sid, mid)
    await _render_dates(
        q,
        context,
        days,
        service,
        mname,
        back_cb,
        from_cart=from_cart,
        had_error=had_error,
    )


async def _render_dates(
    q,
    context,
    days,
    service,
    master_name,
    back_cb,
    from_cart: bool = False,
    had_error: bool = False,
    cart_sids: list[str] | None = None,
    cart_label: str | None = None,
):
    sid = service_id_from_url(service.get("url", "")) or context.user_data.get(
        "slot_service_id", ""
    )
    header = f"👩 {master_name}\n✅ {service['name']}"
    if service.get("price"):
        header += f" — {service['price']}"
    if cart_label:
        header = f"👩 {master_name}\n🛍️ {cart_label}"

    is_msrv = (back_cb or "").startswith("slot:msrv")
    back_label = "◀️ К мастерам" if is_msrv else "◀️ Вернуться к услугам"
    other_master_cb = "slot:msrv_back" if is_msrv else "slot:back:masters"

    stats_store.bump("funnel.dates_shown")
    stats_store.save()

    rows = []
    if had_error and not days:
        text = (
            f"{header}\n\n"
            "⚠️ Не удалось получить расписание.\n\n"
            "Попробуйте ещё раз через минуту."
        )
        retry_cb = "slot:cart_find" if from_cart else "slot:back:dates"
        rows.append([InlineKeyboardButton("🔄 Повторить поиск времени", callback_data=retry_cb)])
        rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])
        await safe_edit(
            q,
            context,
            hp(f"📅 Хочу записаться → {master_name} → {service['name']}", text),
            kb(*rows),
        )
        return

    if not days:
        stats_store.bump("funnel.no_slots_14days")
        stats_store.save()
        if from_cart:
            text = (
                f"{header}\n\n"
                "⚠️ На ближайшие 14 дней нет окон на такой объём.\n\n"
                "Возможно, мастер сможет продлить день — уточните у администратора."
            )
            admin_msg = f"Здравствуйте! Хочу записаться на {cart_label or 'несколько услуг'}. Подскажите, есть ли варианты."
            admin_url = chat_url(admin_msg)
            rows.append([InlineKeyboardButton("💬 Уточнить время у администратора", url=admin_url)])
            rows.append(
                [InlineKeyboardButton("🛍️ Вернуться в корзину", callback_data="slot:cart_view")]
            )
        else:
            text = (
                f"{header}\n\n"
                "⚠️ На ближайшие 14 дней свободных окон нет.\n\n"
                "Можно попробовать другого мастера — у него может быть другое расписание."
            )
            rows.append(
                [InlineKeyboardButton("👩 Выбрать другого мастера", callback_data=other_master_cb)]
            )
            rows.append([InlineKeyboardButton(back_label, callback_data=back_cb)])
        rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])
        await safe_edit(
            q,
            context,
            hp(f"📅 Хочу записаться → {master_name} → {service['name']}", text),
            kb(*rows),
        )
        return

    rows = [
        [InlineKeyboardButton(_format_ru_date(d), callback_data=f"slot:date:{d.isoformat()}")]
        for d, _ in days
    ]
    if len(days) < MAX_DATES:
        text = f"{header}\n\nВыберите дату:\n\n" "На ближайшие 14 дней больше окон нет."
    else:
        text = f"{header}\n\nВыберите дату:"

    if from_cart and cart_sids:
        # «Найти время» — использует нормализованные sid из state
        pass
    elif sid:
        rows.extend(_prep_and_abonement_rows(sid))

    rows.append([InlineKeyboardButton(back_label, callback_data=back_cb)])
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    await safe_edit(
        q,
        context,
        hp(f"📅 Хочу записаться → {master_name} → {service['name']}", text),
        kb(*rows),
    )


async def slot_back_to_dates(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    sid = context.user_data.get("slot_service_id")
    mid = context.user_data.get("slot_master_id")
    if not sid or not mid:
        await slot_show_masters(update, context)
        return
    service = SERVICE_BY_ID.get(sid) or {
        "name": context.user_data.get("slot_service_name", ""),
        "price": "",
    }
    back_cb = context.user_data.get("slot_back_to_services") or "slot:back:cats"
    mname = context.user_data.get("slot_master_name", "")
    days, had_error = await _check_days(sid, mid)
    await _render_dates(q, context, days, service, mname, back_cb, had_error=had_error)


# ==============================================
# ЭКРАН ВРЕМЁН
# ==============================================


async def slot_show_times(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    ds = q.data.split(":", 2)[2]
    try:
        day = date.fromisoformat(ds)
    except ValueError:
        await slot_show_masters(update, context)
        return

    sid = context.user_data.get("slot_service_id")
    mid = context.user_data.get("slot_master_id")
    if not sid or not mid:
        await safe_edit(
            q,
            context,
            "⚠️ Сессия устарела. Начни заново.",
            kb(
                [InlineKeyboardButton("🔄 Заново", callback_data="slot:start")],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return

    try:
        slots = await dikidi.available_slots(sid, mid, day)
    except DikidiError as e:
        log.warning("slot times %s: %s", day, e)
        await safe_edit(
            q,
            context,
            "⚠️ Не удалось получить расписание. Попробуйте проверить ещё раз.",
            kb(
                [
                    InlineKeyboardButton(
                        "🔄 Обновить свободное время", callback_data=f"slot:date:{ds}"
                    )
                ],
                [InlineKeyboardButton("◀️ Выбрать другую дату", callback_data="slot:back:dates")],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return

    if not slots:
        await safe_edit(
            q,
            context,
            f"На {day.strftime('%d.%m.%Y')} свободных окон не осталось. "
            "Можно проверить ещё раз или выбрать другую дату.",
            kb(
                [
                    InlineKeyboardButton(
                        "🔄 Обновить свободное время", callback_data=f"slot:date:{ds}"
                    )
                ],
                [InlineKeyboardButton("◀️ Выбрать другую дату", callback_data="slot:back:dates")],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return

    stats_store.bump("funnel.times_shown")
    stats_store.save()

    context.user_data["slot_day"] = ds

    mname = context.user_data["slot_master_name"]
    sname = context.user_data["slot_service_name"]
    date_str = day.strftime("%d.%m.%Y")

    times = [s.strftime("%H:%M") for s in slots]
    rows = [
        [InlineKeyboardButton(t, callback_data=f"slot:time:{ds}:{t}") for t in times[i : i + 3]]
        for i in range(0, len(times), 3)
    ]

    rows.extend(_prep_and_abonement_rows(sid))
    rows.append([InlineKeyboardButton("◀️ Выбрать другую дату", callback_data="slot:back:dates")])
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    text = f"👩 {mname}\n✅ {sname}\n📅 {date_str}\n\nВыберите удобное время:"

    await safe_edit(q, context, hp(f"📅 Хочу записаться → {mname} → {sname}", text), kb(*rows))


async def _get_service_duration_minutes(
    master_id: str,
    service_id: str,
) -> int:
    """Получает точную длительность услуги из каталога DiKidi."""
    services = await dikidi.get_services(str(master_id))
    service = services.get(str(service_id))

    if not isinstance(service, dict):
        raise DikidiError(f"Услуга {service_id} не найдена в каталоге мастера {master_id}")

    duration = service.get("time")

    if (
        isinstance(duration, bool)
        or not isinstance(duration, int)
        or duration <= 0
        or duration > 1440
    ):
        raise DikidiError(
            f"DiKidi вернул некорректную длительность услуги {service_id}: " f"{duration!r}"
        )

    return duration


async def slot_choose_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = q.data.split(":")
    if len(parts) < 5:
        await safe_edit(q, context, "⚠️ Некорректный выбор.")
        return
    ds, t = parts[2], parts[3] + ":" + parts[4]
    try:
        date.fromisoformat(ds)  # только для валидации формата
    except ValueError:
        await slot_show_masters(update, context)
        return

    sid = context.user_data.get("slot_service_id")
    mid = context.user_data.get("slot_master_id")
    mname = context.user_data.get("slot_master_name", "")
    sname = context.user_data.get("slot_service_name", "")
    if not sid or not mid or not mname or not sname:
        await safe_edit(
            q,
            context,
            "⚠️ Сессия устарела. Начни заново.",
            kb(
                [InlineKeyboardButton("🔄 Заново", callback_data="slot:start")],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return

    stats_store.bump("funnel.time_clicked")
    stats_store.save()

    context.user_data["slot_selected_time"] = t
    context.user_data["slot_day"] = ds

    try:
        duration_minutes = await _get_service_duration_minutes(mid, sid)
    except Exception:
        log.exception(
            "Не удалось получить длительность услуги из DiKidi: " "master_id=%s service_id=%s",
            mid,
            sid,
        )
        await safe_edit(
            q,
            context,
            "⚠️ Не удалось проверить длительность услуги в DiKidi.\n"
            "Автоматическая запись не выполнена. Попробуйте позже "
            "или обратитесь к администратору.",
            kb(
                [InlineKeyboardButton("🔄 Начать заново", callback_data="slot:start")],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return

    bookings = [
        {
            "master_id": mid,
            "master_name": mname,
            "service_ids": [sid],
            "service_name": sname,
            "date": ds,
            "time": t,
            "duration_minutes": duration_minutes,
        }
    ]

    await _ask_client_and_book(update, context, bookings)


# ==============================================


def _plural_services(n: int) -> str:
    if n == 1:
        return "услуга"
    if n in (2, 3, 4):
        return "услуги"
    return "услуг"


def _parse_price_int(price_str) -> int:
    if not price_str:
        return 0
    s = str(price_str).replace(" ", "").replace("\u00a0", "")
    digits = ""
    for ch in s:
        if ch.isdigit():
            digits += ch
        else:
            break
    return int(digits) if digits else 0


# ==============================================
# КОРЗИНА — рендер
# ==============================================

# ==============================================
# КОРЗИНА — добавление
# ==============================================

# ==============================================
# КОРЗИНА — просмотр / удаление
# ==============================================

# ==============================================
# КОРЗИНА — «добавить услугу» → дерево мастера
# ==============================================

# ==============================================
# КОРЗИНА — поиск времени
# ==============================================


async def _render_dates_cart(q, context, mid, sids, days, label, mname, had_error):
    context.user_data["slot_master_id"] = mid
    context.user_data["slot_master_name"] = mname
    context.user_data["slot_cart_sids"] = sids
    context.user_data["slot_cart_label"] = label

    header = f"👩 {mname}\n🛍️ {label}\nИщем окно на всё сразу."

    stats_store.bump("funnel.dates_shown")
    stats_store.save()

    if had_error and not days:
        text = (
            f"{header}\n\n"
            "⚠️ Не удалось получить расписание.\n\n"
            "Попробуйте ещё раз через минуту."
        )
        rows = [
            [InlineKeyboardButton("🔄 Повторить поиск времени", callback_data="slot:cart_find")],
            [InlineKeyboardButton("🛍️ Вернуться в корзину", callback_data=f"slot:cart_view:{mid}")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
        await safe_edit(q, context, hp(f"📅 Хочу записаться → {mname} → {label}", text), kb(*rows))
        return

    if not days:
        stats_store.bump("funnel.no_slots_14days")
        stats_store.save()
        admin_msg = (
            f"Здравствуйте! Хочу записаться на {label.lower()} "
            f"у мастера {mname}. Подскажите, есть ли варианты."
        )
        admin_url = chat_url(admin_msg)
        text = (
            f"{header}\n\n"
            "⚠️ На ближайшие 14 дней нет окон на такой объём.\n\n"
            "Возможно, мастер сможет продлить день — уточните у администратора."
        )
        rows = [
            [InlineKeyboardButton("💬 Уточнить время у администратора", url=admin_url)],
            [InlineKeyboardButton("🛍️ Вернуться в корзину", callback_data=f"slot:cart_view:{mid}")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
        await safe_edit(q, context, hp(f"📅 Хочу записаться → {mname} → {label}", text), kb(*rows))
        return

    rows = [
        [InlineKeyboardButton(_format_ru_date(d), callback_data=f"slot:cart_date:{d.isoformat()}")]
        for d, _ in days
    ]

    if len(days) < MAX_DATES:
        text = f"{header}\n\nВыберите дату:\n\n" "На ближайшие 14 дней больше окон нет."
    else:
        text = f"{header}\n\nВыберите дату:"

    rows.append(
        [InlineKeyboardButton("🛍️ Вернуться в корзину", callback_data=f"slot:cart_view:{mid}")]
    )
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    await safe_edit(q, context, hp(f"📅 Хочу записаться → {mname} → {label}", text), kb(*rows))


# ==============================================
# КОРЗИНА — экран дат и времён
# ==============================================

# ==============================================
# ДОПОЛНИТЕЛЬНЫЕ ОБРАБОТЧИКИ
# ==============================================


async def slot_4h_back_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _render_4h_list(update, context)


# ==============================================
# РОУТЕР
# ==============================================


async def slot_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data

    long_ops = (
        data in ("slot:start", "slot:back:dates")
        or data.startswith("slot:4h_start:")
        or data.startswith("slot:4h_pick:")
        or data.startswith("slot:4h_book")
        or data.startswith("slot:date:")
        or data.startswith("slot:msrv:")
        or data.startswith("slot:master:")
    )
    try:
        if long_ops:
            await q.answer("⏳ Ищу свободные окна…")
        else:
            await q.answer()
    except Exception:
        pass

    try:
        if data == "slot:start":
            stats_store.bump("funnel.masters_branch")
            stats_store.save()
            await slot_show_masters(update, context)
            return
        if data == "slot:back:masters":
            await slot_show_masters(update, context)
            return
        if data == "slot:back:cats":
            await _render_categories(update, context)
            return
        if data == "slot:back:dates":
            await slot_back_to_dates(update, context)
            return
        if data == "slot:msrv_back":
            await _msrv_back_render(update, context)
            return
        if data == "slot:noop":
            return
        if data == "slot:4h_back:list":
            await slot_4h_back_list(update, context)
            return

        if data == "slot:4h_book":
            await slot_4h_book(update, context)
            return
        if data.startswith("slot:4h_pick:"):
            await slot_4h_pick(update, context)
            return
        if data.startswith("slot:4h_filter:"):
            await slot_4h_filter(update, context)
            return
        if data.startswith("slot:4h_start:"):
            await slot_4h_start(update, context)
            return

        if data.startswith("slot:msrv_go:"):
            await slot_msrv_choose_master(update, context)
            return
        if data.startswith("slot:msrv:"):
            await slot_show_masters_for_service(update, context)
            return

        if data.startswith("slot:master:"):
            await slot_choose_master(update, context)
            return
        if data.startswith("slot:cat:"):
            await slot_show_category(update, context)
            return
        if data.startswith("slot:sub2:"):
            await slot_show_sub2(update, context)
            return
        if data.startswith("slot:sub:"):
            await slot_show_sub(update, context)
            return
        if data.startswith("slot:srv"):
            await slot_choose_service(update, context)
            return
        if data.startswith("slot:time:"):
            await slot_choose_time(update, context)
            return
        if data.startswith("slot:date:"):
            await slot_show_times(update, context)
            return

        log.warning("unknown slot callback: %s", data)
    except Exception as e:
        log.exception("slot callback error %s: %s", data, e)


# ==============================================
# ПРЯМАЯ ЗАПИСЬ — сбор контактов и создание
# ==============================================


def _plural_bookings(n: int) -> str:
    if n == 1:
        return "запись"
    if n in (2, 3, 4):
        return "записи"
    return "записей"


async def _ask_client_and_book(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    bookings: list[dict],
    booking_kind: str = "regular",
):
    """Сохраняет список записей в state и запускает сбор имени."""
    context.user_data["pending_bookings"] = bookings
    context.user_data["pending_booking_kind"] = booking_kind
    context.user_data["pending_booking_attempt_id"] = uuid.uuid4().hex
    context.user_data["awaiting"] = "client_name"

    q = update.callback_query
    lines = ["📝 Осталось уточнить контакты для записи.\n"]
    for i, b in enumerate(bookings, 1):
        day = date.fromisoformat(b["date"]).strftime("%d.%m.%Y")
        lines.append(f"{i}. {b['service_name']} — {b['master_name']}, {day} в {b['time']}")
    lines.append("\n\nКак вас зовут? (Имя и фамилия)")

    await safe_edit(
        q,
        context,
        hp("📅 Запись", "\n".join(lines)),
        kb([InlineKeyboardButton("❌ Отменить оформление", callback_data="booking:cancel")]),
    )


async def _process_pending_bookings(
    update: Update, context: ContextTypes.DEFAULT_TYPE, admin_id=None
):
    """Создаёт и проверяет записи в DiKidi с защитой через Neon."""
    if context.user_data.get("booking_in_progress"):
        await update.message.reply_text("⏳ Запись уже обрабатывается. Пожалуйста, подождите.")
        return

    context.user_data["booking_in_progress"] = True

    try:
        # Пока операция не зарегистрирована в Neon, данные не удаляем.
        bookings = context.user_data.get("pending_bookings", [])
        name = context.user_data.get("client_name", "")
        phone = context.user_data.get("client_phone", "")
        booking_kind = context.user_data.get("pending_booking_kind", "regular")
        attempt_id = context.user_data.get("pending_booking_attempt_id")
        user = update.effective_user

        if not bookings or not name or not phone or not attempt_id or not user:
            await update.message.reply_text(
                "⚠️ Не хватает данных для записи. Начните оформление заново.",
                reply_markup=kb(
                    [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]
                ),
            )
            return

        # Сначала регистрируем операцию и блокируем время в Neon.
        registration = await asyncio.to_thread(
            register_booking,
            attempt_id=attempt_id,
            user_id=user.id,
            bookings=bookings,
            client_phone=phone,
            source="telegram",
        )

        if not registration.registered:
            if registration.conflict:
                log.warning(
                    "Время уже занято другой заявкой: %s",
                    attempt_id,
                )
                await update.message.reply_text(
                    "⚠️ К сожалению, это время уже занято. "
                    "Вернитесь к выбору времени и выберите другой вариант.",
                    reply_markup=kb(
                        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]
                    ),
                )
            elif registration.duplicate:
                log.warning(
                    "Повторная попытка бронирования заблокирована: %s",
                    attempt_id,
                )
                await update.message.reply_text(
                    "⚠️ Эта операция уже была отправлена или обрабатывается. "
                    "Повторный запрос не отправлен. Пожалуйста, обратитесь "
                    "к администратору для проверки записи.",
                    reply_markup=kb(
                        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]
                    ),
                )
            else:
                log.error(
                    "Не удалось зарегистрировать бронирование в Neon: %s",
                    registration.error_type,
                )
                await update.message.reply_text(
                    "⚠️ Не удалось безопасно начать оформление записи. "
                    "Запрос в DiKidi не отправлялся. Попробуйте позже.",
                    reply_markup=kb(
                        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]
                    ),
                )
            return

        # Операция сохранена. Теперь можно очистить временные данные диалога.
        for key in (
            "pending_bookings",
            "client_name",
            "client_phone",
            "pending_booking_kind",
            "pending_booking_attempt_id",
        ):
            context.user_data.pop(key, None)

        await update.message.reply_text("⏳ Создаю и проверяю запись в DiKidi…")

        # Telegram и сайт используют один общий сервис записи.
        operation = await asyncio.to_thread(
            execute_registered_booking,
            attempt_id=attempt_id,
            bookings=bookings,
            client_name=name,
            client_phone=phone,
        )

        results = [(item.booking, item.success, item.result) for item in operation.items]
        ok_count = operation.success_count
        total = operation.total
        journal_saved = operation.journal_saved

        if total > 0 and ok_count == total and journal_saved:
            lines = [
                f"✅ Готово! Запись подтверждена в DiKidi "
                f"({ok_count} {_plural_bookings(ok_count)}):\n"
            ]
            for booking, _, _ in results:
                day = date.fromisoformat(booking["date"]).strftime("%d.%m.%Y")
                lines.append(
                    f"• {booking['service_name']} — {booking['master_name']}, "
                    f"{day} в {booking['time']}"
                )
            lines.append(f"\n📞 {phone}")
            text = "\n".join(lines)

            if booking_kind == "4hands" and total == 2:
                stats_store.bump("funnel.4hands_completed")

        elif not journal_saved:
            text = (
                "⚠️ DiKidi обработал запрос, но не удалось сохранить итог "
                "в защитный журнал. Запись могла быть создана. "
                "Не отправляйте повторную заявку — администратор должен "
                "проверить её вручную."
            )

        elif ok_count > 0:
            lines = [f"⚠️ Подтверждена только часть записи: {ok_count} из {total}.\n"]
            for booking, ok, _ in results:
                day = date.fromisoformat(booking["date"]).strftime("%d.%m.%Y")
                mark = "✅" if ok else "❌"
                lines.append(
                    f"{mark} {booking['service_name']} — "
                    f"{booking['master_name']}, {day} в {booking['time']}"
                )
            lines.append(
                "\nНе создавайте повторную запись самостоятельно. "
                "Напишите администратору — он проверит ситуацию и поможет."
            )
            text = "\n".join(lines)

        else:
            lines = ["⚠️ Не удалось подтвердить запись в DiKidi.\n"]
            for booking, _, _ in results:
                lines.append(f"❌ {booking['master_name']} — {booking['service_name']}")
            lines.append(
                "\nПожалуйста, напишите администратору. "
                "Перед повторной попыткой нужно проверить журнал записей."
            )
            text = "\n".join(lines)

        await update.message.reply_text(
            text,
            reply_markup=kb([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]),
        )

        if admin_id:
            try:
                username = (
                    f"@{user.username}"
                    if user.username
                    else (user.full_name or "Неизвестный клиент")
                )

                if not journal_saved:
                    status = "ТРЕБУЕТ ПРОВЕРКИ: НЕ СОХРАНЁН РЕЗУЛЬТАТ В NEON"
                elif ok_count == total:
                    status = "УСПЕШНО"
                elif ok_count > 0:
                    status = f"ЧАСТИЧНО: {ok_count}/{total}"
                else:
                    status = "НЕ ПОДТВЕРЖДЕНА"

                admin_lines = [
                    f"📋 Прямая запись DiKidi: {status}",
                    f"ID операции: {attempt_id}",
                    f"👤 Клиент: {name}",
                    f"📱 Телефон: {phone}",
                    f"Telegram: {username}",
                    f"Telegram ID: {user.id}",
                    "",
                ]

                for booking, ok, result in results:
                    day = date.fromisoformat(booking["date"]).strftime("%d.%m.%Y")
                    mark = "✅" if ok else "❌"
                    record_id = (
                        getattr(result, "record_id", None) or getattr(result, "id", None)
                        if ok
                        else None
                    )
                    line = (
                        f"{mark} {booking['service_name']} — "
                        f"{booking['master_name']}, {day} в {booking['time']}"
                    )
                    if record_id:
                        line += f" (ID: {record_id})"
                    admin_lines.append(line)

                await context.bot.send_message(
                    chat_id=admin_id,
                    text="\n".join(admin_lines),
                )
            except Exception:
                log.exception("Не удалось отправить админу результат прямой записи")

    finally:
        context.user_data["booking_in_progress"] = False


async def slot_4h_book(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Готовим 2 записи для 4hands и запускаем сбор контактов."""
    q = update.callback_query
    opt = context.user_data.get("4h_selected")
    service_name = context.user_data.get("4h_service_name", "")
    virtual_code = context.user_data.get("4h_virtual", "")
    service = VIRTUAL_SERVICES.get(virtual_code, {})
    base_sid = service.get("base_service_id")

    if not opt or not base_sid:
        await safe_edit(
            q,
            context,
            "⚠️ Сессия устарела. Начните заново.",
            kb([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]),
        )
        return

    try:
        duration_a, duration_b = await asyncio.gather(
            _get_service_duration_minutes(opt["mid_a"], base_sid),
            _get_service_duration_minutes(opt["mid_b"], base_sid),
        )

        if duration_a != duration_b:
            raise DikidiError(
                "Длительность услуги у двух мастеров различается: "
                f"{duration_a} и {duration_b} минут"
            )

        duration_minutes = duration_a

    except Exception:
        log.exception(
            "Не удалось подтвердить одинаковую длительность услуги "
            "для записи в четыре руки: service_id=%s",
            base_sid,
        )
        await safe_edit(
            q,
            context,
            "⚠️ Не удалось проверить длительность услуги у обоих мастеров "
            "в DiKidi.\nАвтоматическая запись в четыре руки не выполнена. "
            "Попробуйте позже или обратитесь к администратору.",
            kb(
                [InlineKeyboardButton("🔄 Начать заново", callback_data="slot:start")],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return

    bookings = [
        {
            "master_id": opt["mid_a"],
            "master_name": opt["name_a"],
            "service_ids": [base_sid],
            "service_name": service_name,
            "date": opt["date"],
            "time": opt["time"],
            "duration_minutes": duration_minutes,
        },
        {
            "master_id": opt["mid_b"],
            "master_name": opt["name_b"],
            "service_ids": [base_sid],
            "service_name": service_name,
            "date": opt["date"],
            "time": opt["time"],
            "duration_minutes": duration_minutes,
        },
    ]

    await _ask_client_and_book(update, context, bookings, booking_kind="4hands")
