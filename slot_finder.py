# slot_finder.py
from __future__ import annotations

import asyncio
import logging
import os
import uuid
from datetime import date, timedelta
from itertools import combinations

from telegram import InlineKeyboardButton, Update
from telegram.ext import ContextTypes

import admin_notify
import menu_views
import slot_views
import stats_store
from booking_flow import (
    DurationError,
    admin_summary,
    booking_results,
    build_booking,
    build_four_hands_bookings,
    is_four_hands_booking,
    is_full_success,
    matching_duration,
    outcome_message,
    registration_failure_message,
    service_duration_minutes,
)
from booking_service import execute_registered_booking, register_booking
from content import (
    BOOKING,
    chat_booking_failed,
    chat_booking_journal,
    chat_booking_partial,
)
from dikidi_client import DikidiClient, DikidiError, service_id_from_url
from slot_logic import (
    SERVICE_BY_ID,
    SERVICE_PATH,
    VIRTUAL_SERVICES,
    _diversify_slots,
    _filter_booking,
    _moscow_today,
    _sort_masters,
    category_service_ids,
    parse_service_callback,
)
from slot_views import MAX_4H_OPTIONS, MAX_DATES
from utils import kb, safe_edit

log = logging.getLogger(__name__)

COMPANY_ID = os.getenv("DIKIDI_COMPANY_ID", "1330084")
DAYS_AHEAD = 30

# 4hands
DAYS_4H_INITIAL = 30
DAYS_4H_EXTENDED = 37


dikidi = DikidiClient(COMPANY_ID)


def _clear_master_state(user_data: dict):
    for k in (
        "slot_master_id",
        "slot_master_name",
        "slot_tree",
        "slot_service_id",
        "slot_service_name",
        "slot_back_to_services",
    ):
        user_data.pop(k, None)


def _clear_msrv_state(user_data: dict):
    user_data.pop("slot_msrv_sid", None)
    user_data.pop("slot_msrv_back_cb", None)
    user_data.pop("slot_msrv_group", None)


def _group_code_from_callback(back_cb: str) -> str | None:
    """«srv:laser:0» или «srv2:laser:legs:0» → «laser»."""
    parts = (back_cb or "").split(":")
    if len(parts) >= 3 and parts[0] in {"srv", "srv2", "srv3"}:
        return parts[1]
    return None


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
    today = _moscow_today()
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


async def _masters_for_service(
    sid: str,
    *,
    raise_on_error: bool = False,
    group_code: str | None = None,
) -> dict[str, str]:
    try:
        masters = await dikidi.get_masters()
    except DikidiError as e:
        log.warning("masters for service: %s", e)
        if raise_on_error:
            raise
        return {}

    group_ids = category_service_ids(group_code) if group_code else set()

    async def has_service(mid: str) -> bool:
        try:
            cats = await dikidi.get_service_categories(mid)
        except DikidiError as e:
            log.warning("check master %s for service %s: %s", mid, sid, e)
            if raise_on_error:
                raise
            return False

        service_ids = {service_id for cat in cats.values() for service_id in cat["services"]}

        if sid not in service_ids:
            return False

        # Консультация есть у всех мастеров: в группе показываем только тех,
        # кто действительно делает другие услуги этой группы.
        if group_ids and not service_ids & group_ids:
            return False

        return True

    results = await asyncio.gather(*(has_service(mid) for mid in masters))
    return {mid: name for (mid, name), ok in zip(masters.items(), results, strict=False) if ok}


def _get_filterable_masters(context) -> dict[str, str]:
    return slot_views.filterable_masters(context.user_data.get("4h_all_options", []))


def _get_filtered_options(context) -> list[dict]:
    return slot_views.filtered_options(
        context.user_data.get("4h_all_options", []),
        context.user_data.get("4h_filter_mid"),
    )


# ==============================================
# 4HANDS — поиск и рендер
# ==============================================


async def _4h_search_range(
    base_sid: str, masters: dict[str, str], days_from: int = 0, days_to: int | None = None
) -> tuple[list[dict], bool]:
    """Возвращает (options, had_error)."""
    if days_to is None:
        days_to = days_from + DAYS_4H_INITIAL

    today = _moscow_today()
    d_start = today + timedelta(days=days_from)
    d_end = today + timedelta(days=days_to)
    had_error = False

    # Шаг 1: get_dates для всех мастеров параллельно
    async def fetch_dates(mid):
        nonlocal had_error
        try:
            return (mid, await dikidi.get_dates(base_sid, mid, d_start, d_end))
        except Exception as exc:
            log.warning("4h get_dates failed for master %s (%s)", mid, type(exc).__name__)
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
        except Exception as exc:
            log.warning(
                "4h slots failed for master %s on %s (%s)",
                mid,
                date_str,
                type(exc).__name__,
            )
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


async def _4h_search(base_sid: str) -> tuple[list[dict], str | None, int]:
    try:
        masters = await _masters_for_service(base_sid, raise_on_error=True)
    except Exception:
        return [], "dikidi_error", 0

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
    if not options and (err1 or err2):
        return [], "dikidi_error", days
    return options, None, days


async def _render_screen(q, context, screen):
    text, rows = screen
    await safe_edit(q, context, text, kb(*rows))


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
        reason = "dikidi_error" if error == "dikidi_error" else "no_slots"
        await _render_4h_no_options(update, context, virtual_code, reason)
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


def _4h_list_screen(context) -> tuple[str, list]:
    return slot_views.four_hands_list_screen(
        options=_get_filtered_options(context),
        all_options=context.user_data.get("4h_all_options", []),
        service_name=context.user_data.get("4h_service_name", ""),
        filter_mid=context.user_data.get("4h_filter_mid"),
        filter_reason=context.user_data.get("4h_filter_reason"),
        context_name=context.user_data.get("4h_context_name", ""),
        searched_days=context.user_data.get("4h_searched_days", DAYS_4H_INITIAL),
        has_tree=bool(context.user_data.get("slot_tree")),
    )


async def _render_4h_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    stats_store.track_screen(context.user_data, "4h_list")
    await _render_screen(update.callback_query, context, _4h_list_screen(context))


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
    option = context.user_data.get("4h_selected")
    if not option:
        await _render_4h_list(update, context)
        return
    stats_store.track_screen(context.user_data, "4h_confirm")
    await _render_screen(
        update.callback_query,
        context,
        slot_views.four_hands_confirm_screen(
            option,
            context.user_data.get("4h_service_name", ""),
        ),
    )


async def _render_4h_no_options(
    update: Update, context: ContextTypes.DEFAULT_TYPE, virtual_code: str, reason: str
):
    await _render_screen(
        update.callback_query,
        context,
        slot_views.four_hands_no_options_screen(
            virtual_code,
            reason,
            has_tree=bool(context.user_data.get("slot_tree")),
        ),
    )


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
        await _render_screen(q, context, slot_views.masters_error_screen())
        return
    context.user_data["slot_masters"] = dict(_sort_masters(masters))
    stats_store.track_screen(context.user_data, "masters")
    await _render_screen(q, context, slot_views.masters_screen(context.user_data["slot_masters"]))


async def slot_choose_master(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    mid = q.data.split(":", 2)[2]
    name = context.user_data.get("slot_masters", {}).get(mid)
    if not name:
        await slot_show_masters(update, context)
        return

    stats_store.bump("funnel.master")
    stats_store.save()

    await _open_master_tree(update, context, mid, name)


def _normalize_master_name(value: str) -> str:
    """«Третяк Алёна» → «третяк алена»: сравниваем без ё и регистра."""
    return str(value or "").strip().lower().replace("ё", "е")


async def open_master_booking(update: Update, context: ContextTypes.DEFAULT_TYPE, match: str):
    """Запись к мастеру из карточки «Наши мастера»: сразу его услуги.

    match — часть имени мастера из карточки: он же есть в DiKidi.
    Если мастера не нашли, показываем общий список — запись не должна
    упираться в тупик.
    """
    q = update.callback_query
    wanted = _normalize_master_name(match)

    try:
        masters = await dikidi.get_masters()
    except DikidiError as e:
        log.warning("master card %s: %s", match, e)
        await _render_screen(q, context, slot_views.masters_error_screen())
        return

    mid = next(
        (mid for mid, name in masters.items() if wanted and wanted in _normalize_master_name(name)),
        None,
    )
    if mid is None:
        await slot_show_masters(update, context)
        return

    context.user_data["slot_masters"] = dict(_sort_masters(masters))
    stats_store.bump("funnel.master")
    stats_store.save()

    await _open_master_tree(update, context, mid, masters[mid])


async def _open_master_tree(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    mid: str,
    name: str,
):
    """Показывает категории услуг выбранного мастера."""
    q = update.callback_query

    context.user_data["slot_master_id"] = mid
    context.user_data["slot_master_name"] = name
    for k in (
        "slot_service_id",
        "slot_service_name",
        "slot_back_to_services",
    ):
        context.user_data.pop(k, None)
    _clear_4h_state(context.user_data)

    try:
        dikidi_cats = await dikidi.get_service_categories(mid)
    except DikidiError as e:
        log.warning("slot cats for %s: %s", mid, e)
        await _render_screen(q, context, slot_views.categories_error_screen(mid))
        return

    dikidi_ids: set[str] = set()
    for cat in dikidi_cats.values():
        dikidi_ids.update(cat["services"].keys())

    filtered = _filter_booking(BOOKING, dikidi_ids)
    if not filtered:
        await _render_screen(q, context, slot_views.no_service_for_master_screen(name))
        return

    context.user_data["slot_tree"] = filtered
    await _render_categories(update, context)


async def slot_other_masters(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """«Другой мастер» на экране дат: мастера, которые делают ту же услугу."""
    q = update.callback_query
    sid = context.user_data.get("slot_service_id")
    service = SERVICE_BY_ID.get(sid or "")
    if not sid or not service:
        await _render_screen(q, context, slot_views.stale_session_screen())
        return

    group_code = (SERVICE_PATH.get(sid) or (None, None))[1]
    current_mid = str(context.user_data.get("slot_master_id", ""))
    masters = await _masters_for_service(sid, group_code=group_code)
    others = {mid: name for mid, name in masters.items() if str(mid) != current_mid}

    if not others:
        await _render_screen(
            q,
            context,
            slot_views.main_menu_only_screen(
                f"⚠️ Других мастеров на «{service['name']}» сейчас нет."
            ),
        )
        return

    sorted_masters = dict(_sort_masters(others))
    context.user_data["slot_om_masters"] = sorted_masters

    stats_store.track_screen(context.user_data, "masters_for_service")
    await _render_screen(
        q,
        context,
        slot_views.other_masters_screen(
            service,
            sorted_masters,
            context.user_data.get("slot_master_id", ""),
        ),
    )


async def slot_pick_other_master(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Выбор другого мастера: услуга остаётся, дальше снова даты."""
    q = update.callback_query
    mid = q.data.split(":", 2)[2]
    sid = context.user_data.get("slot_service_id")

    if not sid:
        await _render_screen(q, context, slot_views.stale_session_screen())
        return

    name = context.user_data.get("slot_om_masters", {}).get(mid)
    if not name:
        await slot_other_masters(update, context)
        return

    # Возврат «◀️ К услугам» должен показывать услуги нового мастера.
    try:
        dikidi_cats = await dikidi.get_service_categories(mid)
    except DikidiError as e:
        log.warning("other master cats %s: %s", mid, e)
        await _render_screen(q, context, slot_views.categories_error_screen(mid))
        return

    dikidi_ids: set[str] = set()
    for cat in dikidi_cats.values():
        dikidi_ids.update(cat["services"].keys())

    tree = _filter_booking(BOOKING, dikidi_ids)
    if tree:
        context.user_data["slot_tree"] = tree

    context.user_data["slot_master_id"] = mid
    context.user_data["slot_master_name"] = name
    context.user_data.pop("slot_om_masters", None)

    await _render_dates_from_state(q, context)


async def _render_categories(update: Update, context: ContextTypes.DEFAULT_TYPE):
    tree = context.user_data.get("slot_tree")
    if not tree:
        await slot_show_masters(update, context)
        return
    stats_store.track_screen(context.user_data, "cats")
    await _render_screen(
        update.callback_query,
        context,
        slot_views.categories_screen(tree, context.user_data.get("slot_master_name", "")),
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

    stats_store.track_screen(context.user_data, "subs" if "sub" in cat else "services")
    await _render_screen(
        q,
        context,
        slot_views.category_screen(code, cat, context.user_data["slot_master_name"]),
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

    name = context.user_data.get("slot_master_name")

    if "sub" in sub:
        stats_store.track_screen(context.user_data, "subs")
        await _render_screen(
            q,
            context,
            slot_views.sub_with_subs_screen(parent_code, parent, sub, name),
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
    stats_store.track_screen(context.user_data, "services")
    await _render_screen(
        update.callback_query,
        context,
        slot_views.services_screen(
            services,
            master_name=context.user_data["slot_master_name"],
            parent_code=parent_code,
            breadcrumb=breadcrumb,
            sub_code=sub_code,
            sub2_code=sub2_code,
            description=description,
        ),
    )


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
        await _render_screen(q, context, slot_views.service_not_found_screen(back_cb))
        return

    stats_store.bump("funnel.masters_for_service")
    stats_store.save()

    context.user_data["slot_msrv_sid"] = sid
    context.user_data["slot_msrv_back_cb"] = back_cb
    context.user_data["slot_msrv_group"] = _group_code_from_callback(back_cb)

    filtered = await _masters_for_service(
        sid,
        group_code=context.user_data["slot_msrv_group"],
    )
    if not filtered:
        await _render_screen(q, context, slot_views.no_master_for_service_screen(service, back_cb))
        return

    sorted_masters = dict(_sort_masters(filtered))
    context.user_data["slot_msrv_masters"] = sorted_masters

    stats_store.track_screen(context.user_data, "masters_for_service")
    await _render_screen(
        q,
        context,
        slot_views.masters_for_service_screen(service, sorted_masters, back_cb),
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
    filtered = await _masters_for_service(
        sid,
        group_code=context.user_data.get("slot_msrv_group"),
    )
    sorted_masters = dict(_sort_masters(filtered))
    context.user_data["slot_msrv_masters"] = sorted_masters
    back_cb = context.user_data.get("slot_msrv_back_cb") or "main:booking"

    stats_store.track_screen(context.user_data, "masters_for_service")
    await _render_screen(
        q,
        context,
        slot_views.masters_for_service_screen(service, sorted_masters, back_cb),
    )


async def slot_msrv_choose_master(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    mid = q.data.split(":", 2)[2]
    sid = context.user_data.get("slot_msrv_sid")
    if not sid:
        await _render_screen(q, context, slot_views.main_menu_only_stale_screen())
        return

    name = context.user_data.get("slot_msrv_masters", {}).get(mid)
    if not name:
        await _msrv_back_render(update, context)
        return

    service = SERVICE_BY_ID.get(sid)
    path = SERVICE_PATH.get(sid)
    if not service or not path:
        await _render_screen(
            q, context, slot_views.main_menu_only_screen("⚠️ Услуга не найдена. Начни заново.")
        )
        return

    booking_cb, parent_code = path

    context.user_data["slot_master_id"] = mid
    context.user_data["slot_master_name"] = name
    context.user_data["slot_service_id"] = sid
    context.user_data["slot_service_name"] = service["name"]
    context.user_data["slot_back_to_services"] = "slot:msrv_back"

    await _render_dates_from_state(q, context)


# ==============================================
# НОВАЯ ВЕТКА: УСЛУГА → 30 ДНЕЙ
# ==============================================


async def slot_choose_service(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    service, back_cb = parse_service_callback(q.data, context.user_data.get("slot_tree") or {})
    if not service:
        await _render_categories(update, context)
        return

    sid = service_id_from_url(service.get("url", ""))
    if not sid:
        await safe_edit(
            q,
            context,
            "⚠️ У этой услуги нет онлайн-записи DiKidi.",
            kb(
                [InlineKeyboardButton("◀️ К услугам", callback_data=back_cb)],
                [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
            ),
        )
        return

    stats_store.bump("funnel.service")
    stats_store.save()

    context.user_data["slot_service_id"] = sid
    context.user_data["slot_service_name"] = service["name"]
    context.user_data["slot_back_to_services"] = back_cb

    await _render_dates_from_state(q, context)


# ==============================================
# ЭКРАН ДАТ (общий)
# ==============================================


async def _render_dates_from_state(q, context):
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
        had_error=had_error,
    )


async def _render_dates(
    q,
    context,
    days,
    service,
    master_name,
    back_cb,
    had_error: bool = False,
):
    sid = service_id_from_url(service.get("url", "")) or context.user_data.get(
        "slot_service_id", ""
    )

    stats_store.bump("funnel.dates_shown")
    stats_store.save()
    stats_store.track_screen(context.user_data, "dates")

    state, text, rows = slot_views.dates_screen(
        days=days,
        service=service,
        master_name=master_name,
        back_cb=back_cb,
        service_id=sid,
        had_error=had_error,
    )

    if state == "empty":
        stats_store.bump("funnel.no_slots_30days")
        stats_store.save()

    await safe_edit(q, context, text, kb(*rows))


async def slot_back_to_dates(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query

    # Возврат из формы контактов: незавершённое оформление больше не ждём.
    for key in (
        "awaiting",
        "pending_bookings",
        "pending_booking_kind",
        "pending_booking_attempt_id",
        "client_name",
        "client_phone",
    ):
        context.user_data.pop(key, None)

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
        await _render_screen(q, context, slot_views.stale_session_screen())
        return

    mname = context.user_data.get("slot_master_name", "")
    sname = context.user_data.get("slot_service_name", "")

    try:
        slots = await dikidi.available_slots(sid, mid, day)
    except DikidiError as e:
        log.warning("slot times %s: %s", day, e)
        await _render_screen(
            q,
            context,
            slot_views.times_unavailable_screen(ds, day=day, master_name=mname, service_name=sname),
        )
        return

    if not slots:
        await _render_screen(
            q,
            context,
            slot_views.times_empty_screen(day, ds, master_name=mname, service_name=sname),
        )
        return

    stats_store.bump("funnel.times_shown")
    stats_store.save()
    stats_store.track_screen(context.user_data, "times")

    await _render_screen(
        q,
        context,
        slot_views.times_screen(
            slots=slots,
            day=day,
            date_str=ds,
            master_name=context.user_data["slot_master_name"],
            service_name=context.user_data["slot_service_name"],
            service_id=sid,
        ),
    )


async def _get_service_duration_minutes(
    master_id: str,
    service_id: str,
) -> int:
    """Получает точную длительность услуги из каталога DiKidi."""
    services = await dikidi.get_services(str(master_id))
    try:
        return service_duration_minutes(
            services.get(str(service_id)),
            service_id=service_id,
            master_id=master_id,
        )
    except DurationError as e:
        raise DikidiError(str(e)) from e


async def slot_choose_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = q.data.split(":")
    if len(parts) < 5:
        await safe_edit(q, context, "⚠️ Некорректный выбор.")
        return
    ds, t = parts[2], parts[3] + ":" + parts[4]
    try:
        day = date.fromisoformat(ds)
    except ValueError:
        await slot_show_masters(update, context)
        return

    sid = context.user_data.get("slot_service_id")
    mid = context.user_data.get("slot_master_id")
    mname = context.user_data.get("slot_master_name", "")
    sname = context.user_data.get("slot_service_name", "")
    if not sid or not mid or not mname or not sname:
        await _render_screen(q, context, slot_views.stale_session_screen())
        return

    stats_store.bump("funnel.time_clicked")
    stats_store.save()

    # Кэш окон живёт минуты: за это время выбранное время могли занять.
    # Проверяем до сбора контактов, чтобы не просить их впустую.
    try:
        fresh = await dikidi.available_slots(sid, mid, day, use_cache=False)
    except DikidiError as e:
        # Проверить не удалось — не мешаем записи, конфликт поймает защита.
        log.warning("recheck time %s %s: %s", ds, t, e)
        fresh = None

    if fresh is not None:
        fresh_times = [slot.strftime("%H:%M") for slot in fresh]
        if t not in fresh_times:
            stats_store.bump("funnel.time_taken")
            stats_store.save()
            stats_store.track_screen(context.user_data, "times")
            await _render_screen(
                q,
                context,
                slot_views.time_taken_screen(
                    day=day,
                    date_str=ds,
                    time_text=t,
                    times=fresh_times,
                    master_name=mname,
                    service_name=sname,
                ),
            )
            return

    try:
        duration_minutes = await _get_service_duration_minutes(mid, sid)
    except Exception:
        log.exception(
            "Не удалось получить длительность услуги из DiKidi: master_id=%s service_id=%s",
            mid,
            sid,
        )
        await _render_screen(q, context, slot_views.duration_check_failed_screen())
        return

    bookings = [
        build_booking(
            master_id=mid,
            master_name=mname,
            service_ids=[sid],
            service_name=sname,
            date_str=ds,
            time_str=t,
            duration_minutes=duration_minutes,
        )
    ]

    await _ask_client_and_book(update, context, bookings)


# ==============================================


async def slot_4h_back_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _render_4h_list(update, context)


async def slot_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data

    long_ops = (
        data in ("slot:start", "slot:back:dates")
        or data.startswith("slot:time:")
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
        if data == "slot:om":
            await slot_other_masters(update, context)
            return
        if data.startswith("slot:om:"):
            await slot_pick_other_master(update, context)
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

        # Кнопка из старого сообщения: меню уже другое. Ведём в главное,
        # иначе нажатие выглядит как «ничего не произошло».
        log.info("Устаревшая кнопка записи: %s", data)
        text, rows = menu_views.outdated_button_screen()
        await safe_edit(q, context, text, kb(*rows))
    except Exception as e:
        log.exception("slot callback error %s: %s", data, e)


# ==============================================
# ПРЯМАЯ ЗАПИСЬ — сбор контактов и создание
# ==============================================


async def _ask_client_and_book(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    bookings: list[dict],
    booking_kind: str = "regular",
):
    """Сохраняет список записей в state и запускает сбор имени."""
    # Контакты предыдущей попытки не должны попасть в новую заявку.
    context.user_data.pop("client_name", None)
    context.user_data.pop("client_phone", None)
    context.user_data["pending_bookings"] = bookings
    context.user_data["pending_booking_kind"] = booking_kind
    context.user_data["pending_booking_attempt_id"] = uuid.uuid4().hex
    context.user_data["awaiting"] = "client_name"

    stats_store.track_screen(context.user_data, "contacts")

    await _render_screen(
        update.callback_query,
        context,
        slot_views.contacts_request_screen(bookings),
    )


async def _process_pending_bookings(
    update: Update, context: ContextTypes.DEFAULT_TYPE, admin_id=None
):
    """Создаёт и проверяет записи в DiKidi с защитой через Neon."""
    if context.user_data.get("booking_in_progress"):
        await update.message.reply_text(slot_views.BOOKING_BUSY)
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
            text, rows = slot_views.main_menu_only_screen(slot_views.BOOKING_DATA_MISSING)
            await update.message.reply_text(text, reply_markup=kb(*rows))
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

        failure_text = registration_failure_message(registration)
        if failure_text:
            if registration.conflict:
                log.warning("Время уже занято другой заявкой: %s", attempt_id)
            elif registration.duplicate:
                log.warning("Повторная попытка бронирования заблокирована: %s", attempt_id)
            else:
                log.error(
                    "Не удалось зарегистрировать бронирование в Neon: %s",
                    registration.error_type,
                )
            text, rows = slot_views.main_menu_only_screen(failure_text)
            await update.message.reply_text(text, reply_markup=kb(*rows))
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

        await update.message.reply_text(slot_views.BOOKING_CREATING)

        # Telegram и сайт используют один общий сервис записи.
        operation = await asyncio.to_thread(
            execute_registered_booking,
            attempt_id=attempt_id,
            bookings=bookings,
            client_name=name,
            client_phone=phone,
        )

        text = outcome_message(operation, phone)

        if is_full_success(operation) and is_four_hands_booking(booking_kind, operation.total):
            stats_store.bump("funnel.4hands_completed")

        stats_store.track_screen(context.user_data, "result")
        rows = slot_views.booking_result_rows(
            full_success=is_full_success(operation),
            admin_chat_url=_result_chat_url(operation, bookings),
        )
        await update.message.reply_text(text, reply_markup=kb(*rows))

        if admin_id:
            await _notify_admin_about_booking(
                context,
                admin_id=admin_id,
                attempt_id=attempt_id,
                name=name,
                phone=phone,
                user=user,
                operation=operation,
            )

    finally:
        context.user_data["booking_in_progress"] = False


def _result_chat_url(operation, bookings: list[dict]) -> str:
    """Ссылка в чат с контекстом записи — для исходов, где нужна проверка."""
    failed = [booking for booking, ok, _ in booking_results(operation) if not ok]
    first = next(iter(failed or bookings), None)

    if not first:
        return ""

    day = date.fromisoformat(str(first["date"])).strftime("%d.%m.%Y")
    service = str(first["service_name"])
    master = str(first["master_name"])
    time_text = str(first["time"])

    if not operation.journal_saved:
        return chat_booking_journal(service, master, day, time_text)
    if operation.success_count > 0:
        return chat_booking_partial(day, time_text)
    return chat_booking_failed(service, master, day, time_text)


async def _notify_admin_about_booking(
    context,
    *,
    admin_id,
    attempt_id,
    name,
    phone,
    user,
    operation,
):
    username = f"@{user.username}" if user.username else (user.full_name or "Неизвестный клиент")

    result = await admin_notify.send_admin(
        context.bot,
        admin_summary(
            attempt_id=attempt_id,
            name=name,
            phone=phone,
            username=username,
            user_id=user.id,
            operation=operation,
        ),
        chat_id=admin_id,
        client_id=getattr(user, "id", None),
        kind=admin_notify.KIND_BOOKING,
    )

    if not result:
        log.error("Результат прямой записи не доставлен администратору")


async def slot_4h_book(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Готовим 2 записи для 4hands и запускаем сбор контактов."""
    q = update.callback_query
    option = context.user_data.get("4h_selected")
    service_name = context.user_data.get("4h_service_name", "")
    virtual_code = context.user_data.get("4h_virtual", "")
    service = VIRTUAL_SERVICES.get(virtual_code, {})
    base_sid = service.get("base_service_id")

    if not option or not base_sid:
        await _render_screen(
            q, context, slot_views.main_menu_only_screen("⚠️ Сессия устарела. Начните заново.")
        )
        return

    try:
        duration_a, duration_b = await asyncio.gather(
            _get_service_duration_minutes(option["mid_a"], base_sid),
            _get_service_duration_minutes(option["mid_b"], base_sid),
        )
        duration_minutes = matching_duration(duration_a, duration_b)
    except Exception:
        log.exception(
            "Не удалось подтвердить одинаковую длительность услуги "
            "для записи в четыре руки: service_id=%s",
            base_sid,
        )
        await _render_screen(q, context, slot_views.four_hands_duration_failed_screen())
        return

    bookings = build_four_hands_bookings(
        option,
        service_ids=[base_sid],
        service_name=service_name,
        duration_minutes=duration_minutes,
    )

    await _ask_client_and_book(update, context, bookings, booking_kind="4hands")
