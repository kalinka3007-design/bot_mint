# bot.py
import asyncio
import datetime
import logging
import os
import time

from dotenv import load_dotenv

load_dotenv(".env.local")
load_dotenv()

from telegram import InlineKeyboardButton, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import admin_notify
import db
import menu_views
import slot_views
import stats_store
from booking_flow import escalation_message, parse_booking_contact_message
from booking_service import (
    close_booking_client,
    list_escalations,
    mark_escalations,
    reconcile_deleted_bookings,
    reconcile_uncertain_locks,
    release_stale_booking_locks,
)
from content import BOOKING, MASTERS, STUDIO_NAME
from menu_views import find_service
from slot_finder import (
    SERVICE_BY_ID,
    VIRTUAL_SERVICES,
    _4h_search,
    _masters_for_service,
    _sort_masters,
    dikidi,
    open_master_booking,
    slot_callback,
)
from stats_store import MSK, stats
from utils import kb, safe_edit

log = logging.getLogger(__name__)

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID")

if not TELEGRAM_TOKEN:
    raise ValueError("TELEGRAM_TOKEN должен быть задан!")

ADMIN_ID = int(ADMIN_CHAT_ID) if ADMIN_CHAT_ID else None

REPORT_TIME = datetime.time(hour=10, minute=0, tzinfo=MSK)

# Ключи user_data, сбрасываемые при /start (висящее состояние)
_EPHEMERAL_KEYS = (
    "4h_all_options",
    "4h_virtual",
    "4h_service_name",
    "4h_filter_mid",
    "4h_filter_reason",
    "4h_context_name",
    "4h_selected",
    "4h_searched_days",
    "slot_master_id",
    "slot_master_name",
    "slot_tree",
    "slot_service_id",
    "slot_service_name",
    "slot_back_to_services",
    "slot_msrv_sid",
    "slot_msrv_back_cb",
    "slot_msrv_group",
    "slot_msrv_masters",
    "awaiting",
    "pending_bookings",
    "client_name",
    "client_phone",
    "pending_booking_kind",
    "pending_booking_attempt_id",
    "admin_reply_to",
    "slot_om_masters",
)


# ==============================================
# ОТЧЁТ
# ==============================================


def fmt_top_categories():
    if not stats.get("categories"):
        return "— нет данных —"
    title_map = {
        "epilation": "⚡ Электроэпиляция",
        "laser": "💡 Лазерная эпиляция",
        "depilation": "🌿 Депиляция",
        "body": "🔸 Коррекция фигуры",
        "cosmetology": "🔹 Эстетика лица",
    }
    items = sorted(stats["categories"].items(), key=lambda x: -x[1])[:3]
    return "\n".join(f"{i}. {title_map.get(c, c)} — {n}" for i, (c, n) in enumerate(items, 1))


def build_report():
    now = datetime.datetime.now(MSK)
    f = stats["funnel"]
    lines = [
        f"📊 Отчёт по боту {STUDIO_NAME}",
        f"за {now.strftime('%d.%m.%Y')}",
        "",
        "👥 Активность:",
        f"• Открытий бота (/start): {stats['starts']}",
        f"• Нажатий кнопок: {stats['clicks']}",
        "",
        "🎯 Воронка (обе ветки):",
        f"• Открыли развилку «Хочу записаться»: {f['booking_choice']}",
        f"•   → 📋 Выбрать услугу: {f['services_branch']}",
        f"•   → 👩 Выбрать мастера: {f['masters_branch']}",
        f"• Выбрали мастера: {f['master']}",
        f"• Выбрали категорию: {f['category']}",
        f"• Дошли до услуги: {f['service']}",
        f"• Выбрали мастера для услуги: {f['masters_for_service']}",
        f"• Увидели список дат: {f['dates_shown']}",
        f"•   → «Окон нет за 30 дней»: {f['no_slots_30days']}",
        f"• Увидели времена: {f['times_shown']}",
        f"•   → Выбрали время: {f['time_clicked']}",
        f"•   → Время заняли до нажатия: {f.get('time_taken', 0)}",
        "",
        "🤝 В 4 руки:",
        f"• Открытий: {f['4hands_used']}",
        f"• До подтверждения: {f['4hands_completed']}",
        "",
        "📉 Где останавливаются:",
        stats_store.format_screen_flow(),
        "",
        "🔥 Топ-3 категории:",
        fmt_top_categories(),
        "",
        f"📦 Показов экрана абонемента: {stats['subscriptions']}",
        "💬 Обращений к админу:",
        f"•   Запись/абонемент: {stats['admin_requests_booking']}",
        f"•   Остальные вопросы: {stats['admin_requests_other']}",
    ]
    return "\n".join(lines)


async def send_daily_report(context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_ID:
        log.warning("ADMIN_CHAT_ID не задан — отчёт не отправлен")
        return
    if stats["starts"] == 0 and stats["clicks"] == 0:
        log.info("Отчёт пустой — не отправляем")
        stats_store.reset()
        return
    result = await admin_notify.send_admin(
        context.bot,
        build_report(),
        chat_id=ADMIN_ID,
        kind=admin_notify.KIND_SYSTEM,
        buttons=False,
    )

    if not result:
        log.error("Ежедневный отчёт не отправлен")
        return

    log.info("Ежедневный отчёт отправлен")
    stats_store.reset()


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not ADMIN_ID or update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("У вас нет прав.")
        return
    await update.message.reply_text(build_report())


# ==============================================
# HEALTHCHECK DiKidi (раз в час)
# ==============================================

_last_healthcheck_ok: bool = True


async def _healthcheck_job(context: ContextTypes.DEFAULT_TYPE):
    global _last_healthcheck_ok
    ok = await dikidi.healthcheck()
    if ok != _last_healthcheck_ok:
        _last_healthcheck_ok = ok
        if ADMIN_ID:
            msg = "✅ DiKidi API снова доступен" if ok else "⚠️ DiKidi API не отвечает"
            await admin_notify.send_admin(
                context.bot,
                msg,
                chat_id=ADMIN_ID,
                kind=admin_notify.KIND_SYSTEM,
                buttons=False,
            )


# ==============================================
# DEEP-LINK (?start=...)
# ==============================================


async def _deeplink_slots(update: Update, context: ContextTypes.DEFAULT_TYPE, sid: str):
    message = update.effective_message
    if not message:
        return

    service = SERVICE_BY_ID.get(sid)
    if not service:
        await message.reply_text(
            "⚠️ Услуга не найдена.\n\nПопробуйте начать с главного меню.",
            reply_markup=kb([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]),
        )
        return

    stats_store.bump("funnel.masters_for_service")
    stats_store.save()

    context.user_data["slot_msrv_sid"] = sid
    context.user_data["slot_msrv_back_cb"] = "main:booking"

    filtered = await _masters_for_service(sid)
    if not filtered:
        await message.reply_text(
            f"⚠️ К сожалению, ни один мастер сейчас не выполняет услугу «{service['name']}».",
            reply_markup=kb([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]),
        )
        return

    sorted_masters = dict(_sort_masters(filtered))
    context.user_data["slot_msrv_masters"] = sorted_masters

    text, rows = slot_views.masters_for_service_screen(
        service,
        sorted_masters,
        "main:booking",
        show_back=False,
    )
    await message.reply_text(text, reply_markup=kb(*rows))


async def _deeplink_4hands(update: Update, context: ContextTypes.DEFAULT_TYPE, virtual_code: str):
    message = update.effective_message
    if not message:
        return

    service = VIRTUAL_SERVICES.get(virtual_code)
    if not service:
        await message.reply_text(
            "⚠️ Услуга не найдена.\n\nПопробуйте начать с главного меню.",
            reply_markup=kb([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]),
        )
        return

    stats_store.bump("funnel.4hands_used")
    stats_store.save()

    options, error, days = await _4h_search(service["base_service_id"])

    if error == "not_enough_masters" or not options:
        # В deep-link нет дерева категорий и кнопки возврата, а отказ DiKidi
        # показывается как «нет вариантов»: повторный поиск здесь не предлагаем.
        reason = "not_enough_masters" if error == "not_enough_masters" else "no_slots"
        text, rows = slot_views.four_hands_no_options_screen(
            virtual_code,
            reason,
            False,
            admin_label="💬 Написать в чат",
            show_back=False,
        )
        await message.reply_text(text, reply_markup=kb(*rows))
        return

    context.user_data["4h_all_options"] = options
    context.user_data["4h_virtual"] = virtual_code
    context.user_data["4h_service_name"] = service["name"]
    context.user_data["4h_searched_days"] = days
    context.user_data["4h_filter_mid"] = None
    context.user_data["4h_filter_reason"] = None
    context.user_data["4h_context_name"] = None

    text, rows = slot_views.four_hands_list_screen(
        options=options,
        all_options=options,
        service_name=service["name"],
        filter_mid=None,
        filter_reason=None,
        context_name="",
        searched_days=days,
        has_tree=False,
        show_back=False,
        head_spacer=False,
    )
    await message.reply_text(text, reply_markup=kb(*rows))


# ==============================================
# УТИЛИТЫ
# ==============================================


def _admin_notification_text(header: str, username: str, user_id, extra: str = "") -> str:
    """Собирает текст уведомления: без лишних пустых строк, когда нет extra."""
    lines = [header, "", f"👤 Клиент: {username}", f"🆔 ID: {user_id}"]

    if extra:
        lines.extend(["", extra])

    lines.extend(["", admin_notify.reply_hint(user_id)])

    return "\n".join(lines)


async def notify_admin(update, context, tag="", extra=""):
    if not ADMIN_ID:
        return False
    user = update.effective_user
    if not user:
        return False
    username = f"@{user.username}" if user.username else user.first_name or "без имени"
    header = f"🔔 {tag}" if tag else "🔔 Новое сообщение"

    result = await admin_notify.send_admin(
        context.bot,
        _admin_notification_text(header, username, user.id, extra),
        chat_id=ADMIN_ID,
        client_id=user.id,
        kind=admin_notify.KIND_QUESTION,
    )

    if not result:
        return False

    stats_store.bump("admin_requests_other")
    stats_store.save()
    return True


async def notify_admin_button(update, context, tag, extra="", kind="other"):
    if not ADMIN_ID:
        return
    query = update.callback_query
    user = query.from_user
    if not user:
        return
    username = f"@{user.username}" if user.username else user.first_name or "без имени"

    result = await admin_notify.send_admin(
        context.bot,
        _admin_notification_text(f"🔔 {tag}", username, user.id, extra),
        chat_id=ADMIN_ID,
        client_id=user.id,
        kind=(admin_notify.KIND_SUBSCRIPTION if kind == "booking" else admin_notify.KIND_QUESTION),
    )

    if not result:
        return

    if kind == "booking":
        stats_store.bump("admin_requests_booking")
    else:
        stats_store.bump("admin_requests_other")
    stats_store.save()


async def reply_to_user(update, context):
    if not ADMIN_ID:
        await update.message.reply_text("Администратор не настроен.")
        return
    if update.effective_user.id != ADMIN_ID:
        await update.message.reply_text("У вас нет прав.")
        return
    args = context.args
    if len(args) < 2:
        await update.message.reply_text("Использование: /reply [user_id] [текст]")
        return
    try:
        user_id = int(args[0])
        text = " ".join(args[1:])
        await context.bot.send_message(chat_id=user_id, text=f"Администратор: {text}")
        await update.message.reply_text(f"✅ Отправлено пользователю {user_id}.")
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка: {e}")


# ==============================================
# ГЛАВНОЕ МЕНЮ
# ==============================================


def main_menu_keyboard(user_id=None):
    is_admin = bool(ADMIN_ID and user_id == ADMIN_ID)
    return kb(*menu_views.main_menu_rows(is_admin=is_admin))


MAIN_TEXT = (
    f"👋 Добро пожаловать в {STUDIO_NAME}!\n\n"
    "Здесь вы можете выбрать процедуру и мастера, "
    "посмотреть стоимость и записаться на удобное время.\n\n"
    "Выберите нужный раздел ниже. Если нужна помощь — "
    "нажмите «✍️ Задать вопрос»."
)


async def start_command(update, context):
    for k in _EPHEMERAL_KEYS:
        context.user_data.pop(k, None)

    # /start — начало нового разговора: переход с прошлого экрана не считаем.
    context.user_data.pop("funnel_screen", None)

    stats_store.bump("starts")
    stats_store.bump("funnel.main_menu")
    stats_store.save()
    _track(context, "menu")

    if context.args:
        arg = (context.args[0] or "").strip()
        if arg.startswith("slots_"):
            sid = arg[len("slots_") :].strip()
            if sid.isdigit():
                await _deeplink_slots(update, context, sid)
                return
        elif arg.startswith("4hands_"):
            await _deeplink_4hands(update, context, arg.strip())
            return

    await update.message.reply_text(
        MAIN_TEXT,
        reply_markup=main_menu_keyboard(update.effective_user.id),
    )


async def cancel_command(update, context):
    """Отменяет незавершённое оформление записи."""
    for key in _EPHEMERAL_KEYS:
        context.user_data.pop(key, None)

    await update.message.reply_text(
        "Оформление записи отменено.",
        reply_markup=main_menu_keyboard(update.effective_user.id),
    )


def _track(context, name: str) -> None:
    """Отмечает экран, на который пришёл человек (для отчёта о потерях)."""
    stats_store.track_screen(context.user_data, name)


async def show_main_menu(update, context):
    stats_store.bump("funnel.main_menu")
    stats_store.save()
    _track(context, "menu")
    user_id = update.effective_user.id if update.effective_user else None
    markup = main_menu_keyboard(user_id)
    if update.callback_query:
        await safe_edit(update.callback_query, context, MAIN_TEXT, markup)
    else:
        await update.message.reply_text(MAIN_TEXT, reply_markup=markup)


# ==============================================
# УНИВЕРСАЛЬНЫЙ ОБРАБОТЧИК
# ==============================================


async def universal_callback(update, context):
    query = update.callback_query
    data = query.data
    log.info("callback: %s", data)

    stats_store.bump("clicks")
    stats_store.save()

    try:
        await query.answer()
    except Exception as e:
        log.warning("answer failed: %s", e)

    try:
        if data.startswith(f"{admin_notify.CALLBACK_REPLY}:"):
            await admin_reply_callback(update, context)
            return

        if data == admin_notify.CALLBACK_DONE:
            await admin_done_callback(update, context)
            return

        if data == "main:menu":
            for key in _EPHEMERAL_KEYS:
                context.user_data.pop(key, None)
            await show_main_menu(update, context)
            return

        if data == "booking:cancel":
            for key in _EPHEMERAL_KEYS:
                context.user_data.pop(key, None)
            await show_main_menu(update, context)
            return
        if data == "main:stats":
            if not ADMIN_ID or query.from_user.id != ADMIN_ID:
                return
            await safe_edit(
                query,
                context,
                build_report(),
                kb([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]),
            )
            return
        if data == "main:booking":
            stats_store.bump("funnel.booking_choice")
            stats_store.save()
            await show_booking(update, context)
            return
        if data == "main:prep":
            await show_prep_menu(update, context)
            return
        if data == "main:after":
            await show_after_menu(update, context)
            return
        if data == "main:price":
            await show_price_menu(update, context)
            return
        if data == "main:promo":
            await show_promo_menu(update, context)
            return
        if data == "main:about":
            await show_about_menu(update, context)
            return
        if data == "main:ask":
            await show_ask(update, context)
            return

        if data.startswith("faq:"):
            await faq_callback(update, context)
            return
        if data.startswith("promo:"):
            await promo_callback(update, context)
            return

        if data.startswith("subs:calc:"):
            stats_store.bump("subscriptions")
            stats_store.save()
            await show_subscription_calc(update, context)
            return
        if data.startswith("subs:buy:"):
            await process_buy_subscription(update, context)
            return
        if data.startswith(("book:", "sub:", "sub2:", "srv:", "srv2:", "srv3:")):
            await booking_callback(update, context)
            return
        if data.startswith("master:"):
            await master_callback(update, context)
            return
        if data.startswith("mb:"):
            await book_master_callback(update, context)
            return
        if data.startswith(("prep:", "prep_srv:")):
            await prep_callback(update, context)
            return
        if data.startswith(("after:", "after_srv:")):
            await after_callback(update, context)
            return
        if data.startswith("price:"):
            await price_callback(update, context)
            return
        if data.startswith("about:"):
            await about_callback(update, context)
            return

        # Кнопка из старого сообщения: меню уже другое. Ведём в главное,
        # иначе нажатие выглядит как «ничего не произошло».
        log.info("Устаревшая кнопка: %s", data)
        text, rows = menu_views.outdated_button_screen()
        await safe_edit(query, context, text, kb(*rows))

    except Exception as e:
        err_text = str(e)
        log.exception("Ошибка в callback %s", data)
        # Telegram отвечает «Message is not modified» с большой буквы: без
        # lower() админ получал уведомление на каждое повторное нажатие кнопки.
        if "message is not modified" in err_text.lower():
            return
        if "Too Many Requests" in err_text or "retry after" in err_text.lower():
            return
        if ADMIN_ID:
            await admin_notify.send_admin(
                context.bot,
                f"⚠️ Ошибка обработки callback\n\n🔘 {data}\n❌ {err_text}",
                chat_id=ADMIN_ID,
                kind=admin_notify.KIND_SYSTEM,
                buttons=False,
            )


# ==============================================
# 1. ЗАПИСЬ
# ==============================================


async def _render(query, context, screen):
    text, rows = screen
    await safe_edit(query, context, text, kb(*rows))


async def show_booking(update, context):
    _track(context, "booking_choice")
    await _render(update.callback_query, context, menu_views.booking_choice_screen())


async def booking_callback(update, context):
    query = update.callback_query
    data = query.data

    if data == "book:start_services":
        stats_store.bump("funnel.services_branch")
        stats_store.save()
        _track(context, "sections")
        await _render(query, context, menu_views.category_list_screen())
        return

    if data.startswith("book:"):
        code = data.split(":", 1)[1]
        cat = BOOKING.get(code)
        if not cat:
            await safe_edit(query, context, "⚠️ Раздел не найден.")
            return

        stats_store.bump("funnel.category")
        stats_store.bump_category(code)
        stats_store.save()
        _track(context, "category")
        await _render(query, context, menu_views.category_screen(code, cat))
        return

    if data.startswith("sub:"):
        parts = data.split(":")
        parent_code, sub_code = parts[1], parts[2]
        parent = BOOKING[parent_code]
        sub = next((s for s in parent["sub"] if s["code"] == sub_code), None)
        if not sub:
            await safe_edit(query, context, "⚠️ Подкатегория не найдена.")
            return
        _track(context, "sub")
        await _render(query, context, menu_views.sub_screen(parent_code, parent, sub))
        return

    if data.startswith("sub2:"):
        parts = data.split(":")
        if len(parts) < 4:
            await safe_edit(query, context, "⚠️ Некорректный callback.")
            return
        parent_code, sub_code, sub2_code = parts[1], parts[2], parts[3]
        parent = BOOKING[parent_code]
        sub = next(s for s in parent["sub"] if s["code"] == sub_code)
        sub2 = next(s for s in sub["sub"] if s["code"] == sub2_code)
        _track(context, "sub")
        await _render(query, context, menu_views.sub2_screen(parent_code, parent, sub, sub2))
        return

    if data.startswith("srv:") and data.count(":") == 2:
        parts = data.split(":")
        code, idx = parts[1], int(parts[2])
        service = BOOKING[code]["services"][idx]
        if service.get("virtual"):
            await slot_callback(update, context)
            return
        stats_store.bump("funnel.service")
        stats_store.save()
        await show_service_result(
            query,
            context,
            service,
            service_callback=data,
            back_callback=f"book:{code}",
            back_title="категориям",
            parent_code=code,
            breadcrumb=f"📅 Запись → {BOOKING[code]['title']}",
        )
        return

    if data.startswith("srv2:"):
        parts = data.split(":")
        if len(parts) < 4:
            await safe_edit(query, context, "⚠️ Некорректный callback.")
            return
        parent_code, sub_code, idx = parts[1], parts[2], int(parts[3])
        parent = BOOKING[parent_code]
        sub = next(s for s in parent["sub"] if s["code"] == sub_code)
        service = sub["services"][idx]
        stats_store.bump("funnel.service")
        stats_store.save()
        await show_service_result(
            query,
            context,
            service,
            service_callback=data,
            back_callback=f"sub:{parent_code}:{sub_code}",
            back_title=sub["title"],
            parent_code=parent_code,
            breadcrumb=f"📅 Запись → {parent['title']} → {sub['title']}",
        )
        return

    if data.startswith("srv3:"):
        parts = data.split(":")
        if len(parts) < 5:
            await safe_edit(query, context, "⚠️ Некорректный callback.")
            return
        parent_code, sub_code, sub2_code, idx = (
            parts[1],
            parts[2],
            parts[3],
            int(parts[4]),
        )
        parent = BOOKING[parent_code]
        sub = next(s for s in parent["sub"] if s["code"] == sub_code)
        sub2 = next(s for s in sub["sub"] if s["code"] == sub2_code)
        service = sub2["services"][idx]
        stats_store.bump("funnel.service")
        stats_store.save()
        await show_service_result(
            query,
            context,
            service,
            service_callback=data,
            back_callback=f"sub2:{parent_code}:{sub_code}:{sub2_code}",
            back_title=sub2["title"],
            parent_code=parent_code,
            breadcrumb=f"📅 Запись → {parent['title']} → {sub2['title']}",
        )
        return


async def show_service_result(
    query,
    context,
    service,
    service_callback,
    back_callback,
    back_title,
    parent_code,
    breadcrumb,
):
    _track(context, "service_card")
    await _render(
        query,
        context,
        menu_views.service_card_screen(
            service,
            service_callback=service_callback,
            back_callback=back_callback,
            back_title=back_title,
            parent_code=parent_code,
            breadcrumb=breadcrumb,
        ),
    )


# ==============================================
# АБОНЕМЕНТ
# ==============================================


async def show_subscription_calc(update, context):
    query = update.callback_query
    service_callback = query.data.split(":", 2)[2]

    service, _parent_code, _ = find_service(service_callback)
    if not service:
        await safe_edit(query, context, "⚠️ Услуга не найдена.")
        return

    screen = menu_views.subscription_screen(service, service_callback)
    if not screen:
        await safe_edit(query, context, "⚠️ Не удалось рассчитать стоимость.")
        return

    _track(context, "abonement")
    await _render(query, context, screen)


async def process_buy_subscription(update, context):
    query = update.callback_query
    parts = query.data.split(":", 3)
    count = int(parts[2])
    service_callback = parts[3]

    service, parent_code, breadcrumb = find_service(service_callback)
    if not service:
        await safe_edit(query, context, "⚠️ Услуга не найдена.")
        return

    screen = menu_views.purchase_screen(
        service,
        parent_code=parent_code,
        breadcrumb=breadcrumb,
        count=count,
        service_callback=service_callback,
    )
    await notify_admin_button(update, context, "📦 АБОНЕМЕНТ", screen["extra"], kind="booking")
    _track(context, "abonement")
    await safe_edit(query, context, screen["text"], kb(*screen["rows"]))


# ==============================================
# 2. ПОДГОТОВКА
# ==============================================


async def show_prep_menu(update, context):
    _track(context, "prep")
    await _render(update.callback_query, context, menu_views.prep_menu_screen())


def _split_code_and_back(data: str, prefix: str) -> tuple[str, str | None]:
    """«prefix:код» или «prefix:код:callback» → (код, callback возврата)."""
    if data.startswith(f"{prefix}:"):
        parts = data.split(":", 2)
        return parts[1], parts[2] if len(parts) > 2 else None
    return data.split(":", 1)[1], None


async def prep_callback(update, context):
    query = update.callback_query
    code, back_to_service = _split_code_and_back(query.data, "prep_srv")
    _track(context, "prep")
    await _render(query, context, menu_views.prep_screen(code, back_to_service))


# ==============================================
# 3. УХОД
# ==============================================


async def show_after_menu(update, context):
    _track(context, "after")
    await _render(update.callback_query, context, menu_views.after_menu_screen())


async def after_callback(update, context):
    query = update.callback_query
    code, back_to_service = _split_code_and_back(query.data, "after_srv")
    _track(context, "after")
    await _render(query, context, menu_views.after_screen(code, back_to_service))


# ==============================================
# 4. ПРАЙС-ЛИСТ
# ==============================================


async def show_price_menu(update, context):
    _track(context, "price")
    await _render(update.callback_query, context, menu_views.price_menu_screen())


async def price_callback(update, context):
    query = update.callback_query
    code = query.data.split(":", 1)[1]
    _track(context, "price")
    await _render(query, context, menu_views.price_screen(code))


# ==============================================
# 5. АКЦИИ
# ==============================================


async def show_promo_menu(update, context):
    _track(context, "promo")
    await _render(update.callback_query, context, menu_views.promo_menu_screen())


async def promo_callback(update, context):
    query = update.callback_query
    parts = query.data.split(":", 2)
    code = parts[1]
    section = parts[2] if len(parts) > 2 else None
    _track(context, "promo")
    await _render(query, context, menu_views.promo_screen(code, section))


# ==============================================
# 6. О СТУДИИ
# ==============================================

_ABOUT_SCREENS = {
    "masters": menu_views.about_masters_screen,
    "route": menu_views.about_route_screen,
    "social": menu_views.about_social_screen,
    "faq": menu_views.about_faq_screen,
    "client_reviews": menu_views.about_reviews_screen,
}


async def show_about_menu(update, context):
    _track(context, "about")
    await _render(update.callback_query, context, menu_views.about_menu_screen())


async def about_callback(update, context):
    query = update.callback_query
    data = query.data.split(":", 1)[1]

    screen_builder = _ABOUT_SCREENS.get(data)
    if not screen_builder:
        log.info("Устаревшая кнопка «О студии»: %s", data)
        text, rows = menu_views.outdated_button_screen()
        await _render(query, context, (text, rows))
        return

    _track(context, "about")
    await _render(query, context, screen_builder())


async def master_callback(update, context):
    query = update.callback_query
    code = query.data.split(":", 1)[1]
    master = MASTERS.get(code)
    if not master:
        await safe_edit(query, context, "⚠️ Мастер не найден.")
        return

    _track(context, "about")
    await _render(query, context, menu_views.master_card_screen(code, master))


async def book_master_callback(update, context):
    """«📅 Записаться» в карточке мастера: сразу его услуги внутри бота."""
    query = update.callback_query
    code = query.data.split(":", 1)[1]
    master = MASTERS.get(code)
    if not master:
        await safe_edit(query, context, "⚠️ Мастер не найден.")
        return

    await open_master_booking(update, context, str(master.get("match", "")))


# ==============================================
# FAQ
# ==============================================


async def faq_callback(update, context):
    query = update.callback_query
    code = query.data.split(":", 1)[1]
    _track(context, "faq")
    await _render(query, context, menu_views.faq_screen(code))


# ==============================================
# 7. ЗАДАТЬ ВОПРОС
# ==============================================


async def show_ask(update, context):
    await _render(update.callback_query, context, menu_views.ask_screen())


# ==============================================
# ОТВЕТЫ АДМИНИСТРАТОРА
# ==============================================


async def admin_reply_callback(update, context):
    """Кнопка «💬 Ответить клиенту»: следующий текст админа уйдёт клиенту."""
    query = update.callback_query

    try:
        client_id = int(query.data.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        log.warning("Некорректный callback ответа админу: %s", query.data)
        return

    context.user_data["admin_reply_to"] = client_id
    await context.bot.send_message(
        chat_id=ADMIN_ID,
        text=f"✍️ Напишите ответ — он уйдёт клиенту {client_id}.\nОтмена: /cancel",
    )


async def admin_done_callback(update, context):
    """Кнопка «✅ Обработано»: убирает кнопки и помечает уведомление."""
    query = update.callback_query
    text = (getattr(query.message, "text", None) or "").rstrip()

    if "✅ Обработано" not in text:
        text = f"{text}\n\n✅ Обработано"

    try:
        await query.edit_message_text(text)
    except Exception as exc:
        log.warning("Не удалось отметить уведомление обработанным (%s)", type(exc).__name__)


async def _handle_admin_text(update, context) -> bool:
    """Текст от администратора: ответ клиенту. True — сообщение обработано здесь.

    Свайп-ответ на уведомление уходит клиенту из этого уведомления; режим,
    включённый кнопкой «Ответить клиенту», ждёт обычного сообщения.
    """
    if not ADMIN_ID or getattr(update.effective_user, "id", None) != ADMIN_ID:
        return False

    text = (update.message.text or "").strip()
    if not text:
        return True

    reply_to = getattr(update.message, "reply_to_message", None)

    if reply_to is not None:
        client_id = admin_notify.client_for_message(getattr(reply_to, "message_id", None))
        if client_id is None:
            await update.message.reply_text(
                "К этому сообщению ответить клиенту нельзя — оно служебное. "
                "Ответьте на уведомление о клиенте или используйте "
                "/reply <id> <текст>."
            )
            return True
    else:
        client_id = context.user_data.pop("admin_reply_to", None)
        if client_id is None:
            await update.message.reply_text(
                "Не понял, кому переслать. Ответьте на уведомление о клиенте "
                "или нажмите «💬 Ответить клиенту» под ним."
            )
            return True

    try:
        await context.bot.send_message(chat_id=client_id, text=f"Администратор: {text}")
    except Exception as exc:
        await update.message.reply_text(f"❌ Не удалось отправить: {exc}")
        return True

    await update.message.reply_text(f"✅ Отправлено клиенту {client_id}.")
    return True


# ==============================================
# ОБРАБОТКА ТЕКСТА
# ==============================================


async def _collect_contacts(update, context, awaiting: str) -> bool:
    """Сбор имени и телефона. True — сообщение обработано здесь."""
    user_text = update.message.text or ""

    if awaiting == "client_name":
        name, phone = parse_booking_contact_message(user_text)
        phone = phone or context.user_data.get("client_phone")

        if name:
            context.user_data["client_name"] = name
        if phone:
            context.user_data["client_phone"] = phone

        if name and phone:
            context.user_data["awaiting"] = None
            from slot_finder import _process_pending_bookings

            await _process_pending_bookings(update, context, admin_id=ADMIN_ID)
            return True

        if name:
            context.user_data["awaiting"] = "client_phone"
            await update.message.reply_text(
                "📞 Укажите номер телефона для связи.\nНапример: +7 999 123-45-67"
            )
            return True

        if phone:
            await update.message.reply_text("👤 Спасибо! Теперь укажите ваше имя. Например: Анна.")
            return True

        await update.message.reply_text(
            "Не удалось распознать данные. Напишите имя и телефон одним сообщением "
            "или сначала только имя.\n"
            "Например: Анна +7 999 123-45-67"
        )
        return True

    if awaiting == "client_phone":
        _, phone = parse_booking_contact_message(user_text)
        if not phone:
            await update.message.reply_text(
                "Не удалось распознать номер. Укажите российский номер "
                "из 10 или 11 цифр. Например: +7 999 123-45-67."
            )
            return True

        context.user_data["client_phone"] = phone
        context.user_data["awaiting"] = None
        from slot_finder import _process_pending_bookings

        await _process_pending_bookings(update, context, admin_id=ADMIN_ID)
        return True

    return False


async def handle_message(update, context):
    user_text = update.message.text or ""
    if not user_text.strip():
        return

    if await _handle_admin_text(update, context):
        return

    awaiting = context.user_data.get("awaiting")
    if awaiting and await _collect_contacts(update, context, awaiting):
        return

    intent = menu_views.text_intent(user_text)
    screen = menu_views.text_intent_screen(intent) if intent else None
    if screen:
        if intent == "booking":
            stats_store.bump("funnel.booking_choice")
            stats_store.save()
        text, rows = screen
        await update.message.reply_text(text, reply_markup=kb(*rows))
        return

    sent = await notify_admin(update, context, tag="", extra=f"💬 Сообщение: {user_text}")
    text, rows = menu_views.ask_followup_screen(sent)
    await update.message.reply_text(text, reply_markup=kb(*rows))


# ==============================================
# ЗАПУСК
# ==============================================


async def _escalate_uncertain_bookings(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Напоминает администратору о заявках, которые никто не проверил.

    Первое уведомление уходит сразу после записи. Если заявка так и осталась
    «требует проверки», через BOOKING_ESCALATION_MINUTES (по умолчанию час)
    приходит второе — с пометкой, что это повтор.
    """
    if not ADMIN_ID:
        return

    candidates = await asyncio.to_thread(list_escalations)
    if not candidates:
        return

    sent_ids: list[str] = []

    for attempt in candidates:
        sent = await admin_notify.send_admin(
            context.bot,
            escalation_message(attempt),
            chat_id=ADMIN_ID,
            client_id=attempt.get("user_id"),
            kind=admin_notify.KIND_BOOKING,
        )
        if sent:
            sent_ids.append(str(attempt.get("attempt_id", "")))

    if sent_ids:
        await asyncio.to_thread(mark_escalations, sent_ids)
        log.warning("Администратору напомнили о непроверенных заявках: %s", len(sent_ids))


async def _reconcile_deleted_bookings_job(context: ContextTypes.DEFAULT_TYPE):
    """Проверяет удалённые записи, не блокируя Telegram event loop."""
    try:
        result = await asyncio.to_thread(reconcile_deleted_bookings)
        if result.get("released"):
            log.info("Проверка DiKidi: освобождено блокировок %s", result["released"])
        if result.get("errors"):
            log.warning("Проверка DiKidi: не удалось проверить блокировок %s", result["errors"])
    except Exception as exc:
        log.error("Ошибка фоновой проверки удалённых записей (%s)", type(exc).__name__)

    try:
        uncertain = await asyncio.to_thread(reconcile_uncertain_locks)
        if uncertain.get("confirmed") or uncertain.get("released"):
            log.info(
                "Сверка неподтверждённых блокировок: подтверждено %s, снято %s",
                uncertain["confirmed"],
                uncertain["released"],
            )
        if uncertain.get("errors"):
            log.warning(
                "Сверка неподтверждённых блокировок: не проверено %s",
                uncertain["errors"],
            )
    except Exception as exc:
        log.error("Ошибка сверки неподтверждённых блокировок (%s)", type(exc).__name__)

    # Напоминаем после сверки с журналом: заявки, чей итог уже известен,
    # сюда не попадут.
    try:
        await _escalate_uncertain_bookings(context)
    except Exception as exc:
        log.error("Ошибка напоминаний о непроверенных заявках (%s)", type(exc).__name__)

    try:
        swept = await asyncio.to_thread(release_stale_booking_locks)
    except Exception as exc:
        log.error("Ошибка снятия зависших блокировок (%s)", type(exc).__name__)
        return

    if not swept.get("released"):
        return

    log.warning("Снято зависших блокировок времени: %s", swept["released"])

    if not ADMIN_ID:
        return

    await admin_notify.send_admin(
        context.bot,
        (
            f"⚠️ Снято зависших блокировок времени: {swept['released']}.\n\n"
            "Эти записи не подтвердились за отведённое время, и время "
            "снова доступно для записи. Проверьте журнал DiKidi: если "
            "запись всё-таки создалась, её нужно поправить вручную."
        ),
        chat_id=ADMIN_ID,
        kind=admin_notify.KIND_SYSTEM,
    )


async def _on_shutdown(application):
    try:
        await dikidi.close()
        log.info("DiKidi catalog client closed")
    except Exception:
        log.exception("Ошибка при закрытии DiKidi catalog client")

    try:
        close_booking_client()
        log.info("Shared DiKidi booking client closed")
    except Exception:
        log.exception("Ошибка при закрытии общего клиента бронирования")

    try:
        db.close()
        log.info("Соединение с базой закрыто")
    except Exception:
        log.exception("Ошибка при закрытии соединения с базой")


# ==============================================
# ТАЙМИНГ И СТАРТОВАЯ ОЧИСТКА ОБНОВЛЕНИЙ
# ==============================================

# Обновления, накопленные за простой дольше этого времени, на старте пропускаются.
STALE_UPDATE_SECONDS = float(os.getenv("STALE_UPDATE_SECONDS", "120"))
_DRAIN_MAX_BATCHES = 50


def _update_kind(update) -> str:
    if getattr(update, "callback_query", None) is not None:
        return "callback_query"
    if getattr(update, "message", None) is not None:
        return "message"
    return type(update).__name__


async def _timed_process_update(process_update, update) -> None:
    update_id = getattr(update, "update_id", "?")
    kind = _update_kind(update)
    started = time.monotonic()
    log.info("Обновление %s (%s): начало обработки", update_id, kind)
    try:
        await process_update(update)
    finally:
        log.info(
            "Обновление %s (%s): обработано за %.2f с",
            update_id,
            kind,
            time.monotonic() - started,
        )


class TimedApplication(Application):
    """Application, которая пишет в лог длительность обработки каждого обновления."""

    async def process_update(self, update) -> None:
        await _timed_process_update(super().process_update, update)


def _update_timestamp(update):
    """Когда обновление пришло в Telegram (по возможности точно)."""
    if getattr(update, "message", None) is not None:
        when = getattr(update.message, "date", None)
    else:
        query = getattr(update, "callback_query", None)
        message = getattr(query, "message", None) if query is not None else None
        # У нажатия кнопки своей даты нет: берём время последнего изменения
        # сообщения с кнопками (когда экран открыли), иначе время его отправки.
        when = getattr(message, "edit_date", None) or getattr(message, "date", None)
    if not isinstance(when, datetime.datetime):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=datetime.UTC)
    return when


def _is_stale_update(update, *, now=None) -> bool:
    when = _update_timestamp(update)
    if when is None:
        return False
    if now is None:
        now = datetime.datetime.now(datetime.UTC)
    return (now - when).total_seconds() > STALE_UPDATE_SECONDS


async def _drain_stale_updates(application) -> None:
    """Разбирает накопившиеся за простой обновления: старые пропускает, свежие обрабатывает.

    Без этого после перезапуска бот последовательно отвечает на старые нажатия
    (каждое обращение к DiKidi — секунды), и новый /start ждёт их в очереди.
    Вызывается как post_init: до старта поллинга, после initialize().
    """
    fresh = 0
    dropped = 0
    offset = None

    try:
        for _ in range(_DRAIN_MAX_BATCHES):
            updates = await application.bot.get_updates(offset=offset, limit=100, timeout=0)
            if not updates:
                break
            for update in updates:
                if _is_stale_update(update):
                    dropped += 1
                    continue
                fresh += 1
                try:
                    await application.process_update(update)
                except Exception:
                    log.exception(
                        "Ошибка обработки свежего обновления %s на старте",
                        getattr(update, "update_id", "?"),
                    )
            offset = updates[-1].update_id + 1
    except Exception:
        log.exception("Не удалось разобрать накопленные обновления на старте")
        return

    if dropped or fresh:
        log.info(
            "Старт: пропущено устаревших обновлений %d, обработано свежих %d",
            dropped,
            fresh,
        )


def run_bot():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    # Не записываем URL HTTP-запросов: в Telegram API URL содержит токен.
    for logger_name in ("httpx", "httpcore", "telegram.request"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)

    app = (
        Application.builder()
        .token(TELEGRAM_TOKEN)
        .application_class(TimedApplication)
        .post_stop(_on_shutdown)
        .post_init(_drain_stale_updates)
        .build()
    )

    if app.job_queue is not None:
        try:
            app.job_queue.run_daily(send_daily_report, time=REPORT_TIME)
            log.info("Отчёт будет отправляться ежедневно в 10:00 МСК")
        except Exception:
            log.exception("Не удалось запустить планировщик отчёта")

        try:
            app.job_queue.run_repeating(_healthcheck_job, interval=3600, first=120)
            log.info("Healthcheck DiKidi включён (раз в час)")
        except Exception:
            log.exception("Не удалось запустить healthcheck-job")

        try:
            app.job_queue.run_repeating(
                _reconcile_deleted_bookings_job,
                interval=60,
                first=300,
            )
            log.info("Проверка удалённых записей DiKidi включена (раз в минуту)")
        except Exception:
            log.exception("Не удалось запустить проверку удалённых записей")
    else:
        log.warning(
            "job_queue недоступен — проверьте requirements.txt "
            "(нужен python-telegram-bot[job-queue])"
        )

    app.add_handler(CommandHandler("start", start_command))
    app.add_handler(CommandHandler("cancel", cancel_command))
    app.add_handler(CommandHandler("reply", reply_to_user))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
    app.add_handler(CallbackQueryHandler(slot_callback, pattern=r"^slot:"))
    app.add_handler(CallbackQueryHandler(universal_callback))

    async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        log.error("Необработанная ошибка при обработке обновления", exc_info=context.error)

    app.add_error_handler(error_handler)

    log.info("Бот запущен!")
    # drop_pending_updates=False: иначе всё, что пришло в окно деплоя,
    # молча выбрасывается и человек, нажавший «Записаться», не получает ответа.
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=False)


if __name__ == "__main__":
    run_bot()
