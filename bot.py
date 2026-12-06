# bot.py
import asyncio
import datetime
import logging
import os
import re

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

import stats_store
from booking_service import close_booking_client, reconcile_deleted_bookings
from content import (
    ABONEMENT_SECTIONS,
    ADDRESS_TEXT,
    AFTER_TEXTS,
    BOOKING,
    DIKIDI_URL,
    FAQ_TEXTS,
    MASTERS,
    PHONE_DISPLAY,
    PHONE_TEL,
    PREP_TEXTS,
    PRICE_TEXTS,
    PROMO_TEXTS,
    URL_BONUS_BALANCE,
    URL_CANCEL,
    URL_CERTIFICATE,
    URL_CLIENT_REVIEWS,
    URL_ENTRANCE_PHOTO,
    URL_FRIEND,
    URL_INSTAGRAM,
    URL_LATE,
    URL_MAPS_GOOGLE,
    URL_MAPS_YANDEX,
    URL_MAX,
    URL_NEW_MASTER,
    URL_PAYMENT,
    URL_QUESTION,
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
    chat_url,
)
from dikidi_client import service_id_from_url
from slot_finder import (
    MAX_4H_OPTIONS,
    SERVICE_BY_ID,
    VIRTUAL_SERVICES,
    _4h_search,
    _format_ru_date,
    _get_filterable_masters,
    _masters_for_service,
    _sort_masters,
    dikidi,
    slot_callback,
)
from stats_store import MSK, stats
from utils import hp, kb, safe_edit

log = logging.getLogger(__name__)

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
ADMIN_CHAT_ID = os.getenv("ADMIN_CHAT_ID")

if not TELEGRAM_TOKEN:
    raise ValueError("TELEGRAM_TOKEN должен быть задан!")

ADMIN_ID = int(ADMIN_CHAT_ID) if ADMIN_CHAT_ID else None

PREP_SECTIONS = ("epilation", "laser", "depilation")
MAX_CALLBACK_LEN = 60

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
    "slot_path",
    "slot_service_id",
    "slot_service_name",
    "slot_service_url",
    "slot_service_booking_cb",
    "slot_service_parent_code",
    "slot_back_to_services",
    "slot_day",
    "slot_selected_time",
    "slot_msrv_sid",
    "slot_msrv_back_cb",
    "slot_msrv_masters",
    "awaiting",
    "pending_bookings",
    "client_name",
    "client_phone",
    "pending_booking_kind",
    "pending_booking_attempt_id",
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
        "body": "🔸 Эстетика тела",
        "cosmetology": "🔹 Эстетика лица",
    }
    items = sorted(stats["categories"].items(), key=lambda x: -x[1])[:3]
    return "\n".join(f"{i}. {title_map.get(c, c)} — {n}" for i, (c, n) in enumerate(items, 1))


def build_report():
    now = datetime.datetime.now(MSK)
    f = stats["funnel"]
    lines = [
        "📊 Отчёт по боту MintGlow",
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
        "",
        "🤝 В 4 руки:",
        f"• Открытий: {f['4hands_used']}",
        f"• До подтверждения: {f['4hands_completed']}",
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
    try:
        await context.bot.send_message(chat_id=ADMIN_ID, text=build_report())
        log.info("Ежедневный отчёт отправлен")
        stats_store.reset()
    except Exception:
        log.exception("Ошибка отправки отчёта")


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
            try:
                await context.bot.send_message(chat_id=ADMIN_ID, text=msg)
            except Exception:
                log.exception("Не удалось отправить healthcheck-уведомление")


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

    rows = [
        [InlineKeyboardButton(n, callback_data=f"slot:msrv_go:{mid}")]
        for mid, n in sorted_masters.items()
    ]
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    await message.reply_text(
        hp(
            f"📅 Хочу записаться → {service['name']}",
            f"✅ {service['name']} — {service['price']}\n\nВыберите мастера:",
        ),
        reply_markup=kb(*rows),
    )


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
        msg = (
            f"Здравствуйте! Хочу записаться на {service['name'].lower()}. "
            f"Подскажите, как это можно организовать."
        )
        admin_url = chat_url(msg)

        if error == "not_enough_masters":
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
        if virtual_code == "4hands_3h" and error != "not_enough_masters":
            rows.append(
                [
                    InlineKeyboardButton(
                        "🤝 Показать варианты на 2 часа",
                        callback_data="slot:4h_start:4hands_2h",
                    )
                ]
            )
        rows.append([InlineKeyboardButton("💬 Написать администратору", url=admin_url)])
        rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

        await message.reply_text(
            hp(f"🤝 {service['name']}", body),
            reply_markup=kb(*rows),
        )
        return

    context.user_data["4h_all_options"] = options
    context.user_data["4h_virtual"] = virtual_code
    context.user_data["4h_service_name"] = service["name"]
    context.user_data["4h_searched_days"] = days
    context.user_data["4h_filter_mid"] = None
    context.user_data["4h_filter_reason"] = None
    context.user_data["4h_context_name"] = None

    service_name = service["name"]
    n_dates = len({o["date"] for o in options})

    lines = [f"🤝 {service_name}", ""]
    lines.append(f"Найдено вариантов: {len(options)} (на {n_dates} датах)")
    if len(options) < MAX_4H_OPTIONS:
        lines.append(f"Поиск расширен на {days} дней.")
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

    filterable = _get_filterable_masters(context)
    if len(filterable) >= 2:
        names = list(filterable.items())
        for i in range(0, len(names), 2):
            row = [
                InlineKeyboardButton(f"👩 {name}", callback_data=f"slot:4h_filter:{mid}")
                for mid, name in names[i : i + 2]
            ]
            rows.append(row)

    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    await message.reply_text(
        hp(f"🤝 {service_name}", "\n".join(lines)),
        reply_markup=kb(*rows),
    )


# ==============================================
# УТИЛИТЫ
# ==============================================


def parse_price(price_str: str) -> int:
    main_part = price_str.split("/")[0]
    compact = main_part.replace(" ", "")
    nums = re.findall(r"\d+", compact)
    return int(nums[0]) if nums else 0


def format_money(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def find_service(service_callback: str):
    parts = service_callback.split(":")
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
    return None, None, None


def get_parent_short_name(parent_code):
    return {
        "laser": "лазерную эпиляцию",
        "body": "эстетику тела",
        "epilation": "электроэпиляцию",
        "depilation": "депиляцию",
        "cosmetology": "эстетику лица",
    }.get(parent_code, parent_code)


def _back_title_for(code):
    return {
        "epilation": "выбору длительности",
        "laser": "выбору зоны",
        "depilation": "выбору зоны",
        "body": "выбору процедуры",
        "cosmetology": "эстетике лица",
    }.get(code, "назад")


# ==============================================
# УВЕДОМЛЕНИЯ АДМИНУ
# ==============================================


async def notify_admin(update, context, tag="", extra=""):
    if not ADMIN_ID:
        return False
    user = update.effective_user
    if not user:
        return False
    username = f"@{user.username}" if user.username else user.first_name or "без имени"
    header = f"🔔 {tag}" if tag else "🔔 Новое сообщение"
    try:
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=(
                f"{header}\n\n"
                f"👤 Клиент: {username}\n"
                f"🆔 ID: {user.id}\n"
                f"{extra}\n\n"
                f"➡️ Ответить: /reply {user.id} [текст]"
            ),
        )
        stats_store.bump("admin_requests_other")
        stats_store.save()
        return True
    except Exception:
        log.exception("Ошибка отправки уведомления админу")
        return False


async def notify_admin_button(update, context, tag, extra="", kind="other"):
    if not ADMIN_ID:
        return
    query = update.callback_query
    user = query.from_user
    if not user:
        return
    username = f"@{user.username}" if user.username else user.first_name or "без имени"
    try:
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=(
                f"🔔 {tag}\n\n"
                f"👤 Клиент: {username}\n"
                f"🆔 ID: {user.id}\n"
                f"{extra}\n\n"
                f"➡️ Ответить: /reply {user.id} [текст]"
            ),
        )
        if kind == "booking":
            stats_store.bump("admin_requests_booking")
        else:
            stats_store.bump("admin_requests_other")
        stats_store.save()
    except Exception:
        log.exception("Ошибка отправки уведомления админу")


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
    rows = [
        [InlineKeyboardButton("📅 Записаться", callback_data="main:booking")],
        [InlineKeyboardButton("📚 Подготовка к эпиляции", callback_data="main:prep")],
        [InlineKeyboardButton("💆 Уход после эпиляции", callback_data="main:after")],
        [InlineKeyboardButton("📋 Прайс-лист", callback_data="main:price")],
        [InlineKeyboardButton("🎁 Бонусы и специальные предложения", callback_data="main:promo")],
        [InlineKeyboardButton("ℹ️ О студии", callback_data="main:about")],
        [InlineKeyboardButton("✍️ Задать вопрос", callback_data="main:ask")],
    ]
    if ADMIN_ID and user_id == ADMIN_ID:
        rows.append([InlineKeyboardButton("📊 Статистика", callback_data="main:stats")])
    return kb(*rows)


MAIN_TEXT = (
    "👋 Добро пожаловать в MintGlow!\n\n"
    "Здесь вы можете выбрать процедуру и мастера, "
    "посмотреть стоимость и записаться на удобное время.\n\n"
    "Выберите нужный раздел ниже. Если нужна помощь — "
    "нажмите «✍️ Задать вопрос»."
)


async def start_command(update, context):
    for k in _EPHEMERAL_KEYS:
        context.user_data.pop(k, None)

    stats_store.bump("starts")
    stats_store.bump("funnel.main_menu")
    stats_store.save()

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


async def show_main_menu(update, context):
    stats_store.bump("funnel.main_menu")
    stats_store.save()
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
        if data == "main:menu_confirm":
            for k in _EPHEMERAL_KEYS:
                context.user_data.pop(k, None)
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

        triggers = {
            "notify:certificate": "🎁 СЕРТИФИКАТ",
            "notify:bonus": "💰 БАЛАНС БОНУСОВ",
            "notify:friend": "👯 ПРИВЕДИ ПОДРУГУ",
            "notify:review": "⭐ ОТЗЫВ",
            "notify:payment": "💳 ОПЛАТА",
            "notify:transfer": "🔄 ПЕРЕНОС",
            "notify:cancel": "❌ ОТМЕНА",
            "notify:late": "⏰ ОПОЗДАНИЕ",
            "notify:same_day": "📅 ЗАПИСЬ ДЕНЬ В ДЕНЬ",
            "notify:question": "✍️ ВОПРОС",
            "notify:subscription": "📦 АБОНЕМЕНТ",
        }
        if data in triggers:
            await notify_admin_button(update, context, triggers[data], kind="other")
            return

        if data.startswith("sub_calc:"):
            stats_store.bump("subscriptions")
            stats_store.save()
            await show_subscription_calc(update, context)
            return
        if data.startswith("buy:"):
            await process_buy_subscription(update, context)
            return
        if data.startswith(("book:", "sub:", "sub2:", "srv:", "srv2:", "srv3:")):
            await booking_callback(update, context)
            return
        if data.startswith("master:"):
            await master_callback(update, context)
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

        log.warning("Неизвестный callback: %s", data)

    except Exception as e:
        err_text = str(e)
        log.exception("Ошибка в callback %s", data)
        if "message is not modified" in err_text:
            return
        if "Too Many Requests" in err_text or "retry after" in err_text.lower():
            return
        if ADMIN_ID:
            try:
                await context.bot.send_message(
                    chat_id=ADMIN_ID,
                    text=f"⚠️ Ошибка обработки callback\n\n🔘 {data}\n❌ {err_text}",
                )
            except Exception:
                pass


# ==============================================
# 1. ЗАПИСЬ
# ==============================================


async def show_booking(update, context):
    query = update.callback_query
    rows = [
        [
            InlineKeyboardButton(
                "📋 Выбрать услугу — знаю, что хочу",
                callback_data="book:start_services",
            )
        ],
        [
            InlineKeyboardButton(
                "👩 Выбрать мастера — есть предпочтения",
                callback_data="slot:start",
            )
        ],
    ]
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])
    await safe_edit(
        query,
        context,
        hp("📅 Хочу записаться", "📅 Хочу записаться\n\nКак вам удобнее выбрать?"),
        kb(*rows),
    )


async def booking_callback(update, context):
    query = update.callback_query
    data = query.data

    if data == "book:start_services":
        stats_store.bump("funnel.services_branch")
        stats_store.save()
        rows = []
        for code, cat in BOOKING.items():
            rows.append([InlineKeyboardButton(cat["title"], callback_data=f"book:{code}")])
        rows.append([InlineKeyboardButton("◀️ Назад", callback_data="main:booking")])
        rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])
        await safe_edit(
            query,
            context,
            hp("📅 Хочу записаться", "📅 Выберите тип услуги:"),
            kb(*rows),
        )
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

        rows = []
        if "sub" in cat:
            for sub in cat["sub"]:
                rows.append(
                    [InlineKeyboardButton(sub["title"], callback_data=f"sub:{code}:{sub['code']}")]
                )
        if "services" in cat:
            for i, s in enumerate(cat["services"]):
                if s.get("virtual"):
                    cb = f"slot:4h_start:{s['virtual']}"
                    if len(cb.encode("utf-8")) > MAX_CALLBACK_LEN:
                        continue
                    rows.append([InlineKeyboardButton(f"🤝 {s['name']}", callback_data=cb)])
                else:
                    rows.append(
                        [
                            InlineKeyboardButton(
                                f"{s['name']} — {s['price']}",
                                callback_data=f"srv:{code}:{i}",
                            )
                        ]
                    )

        if code in PREP_SECTIONS:
            rows.append(
                [InlineKeyboardButton("📚 Как подготовиться", callback_data=f"prep:{code}")]
            )
        rows.append([InlineKeyboardButton("◀️ К категориям", callback_data="book:start_services")])
        rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

        hint = "Выберите раздел:" if "sub" in cat else "Выберите услугу:"
        await safe_edit(
            query,
            context,
            hp(f"📅 Хочу записаться → {cat['title']}", f"{cat['title']}\n\n{hint}"),
            kb(*rows),
        )
        return

    if data.startswith("sub:"):
        parts = data.split(":")
        parent_code, sub_code = parts[1], parts[2]
        parent = BOOKING[parent_code]
        sub = next((s for s in parent["sub"] if s["code"] == sub_code), None)
        if not sub:
            await safe_edit(query, context, "⚠️ Подкатегория не найдена.")
            return

        rows = []
        if "sub" in sub:
            for s2 in sub["sub"]:
                rows.append(
                    [
                        InlineKeyboardButton(
                            s2["title"],
                            callback_data=f"sub2:{parent_code}:{sub_code}:{s2['code']}",
                        )
                    ]
                )
        if "services" in sub:
            for i, s in enumerate(sub["services"]):
                rows.append(
                    [
                        InlineKeyboardButton(
                            f"{s['name']} — {s['price']}",
                            callback_data=f"srv2:{parent_code}:{sub_code}:{i}",
                        )
                    ]
                )

        if parent_code in PREP_SECTIONS:
            rows.append(
                [InlineKeyboardButton("📚 Как подготовиться", callback_data=f"prep:{parent_code}")]
            )
        rows.append(
            [InlineKeyboardButton(f"◀️ К {parent['title']}", callback_data=f"book:{parent_code}")]
        )
        rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

        header = f"{sub['title']}\n\n"
        if sub.get("description"):
            header += f"{sub['description']}\n\n"
        header += "Выберите:" if "sub" in sub else "Выберите услугу:"

        await safe_edit(
            query,
            context,
            hp(f"📅 Хочу записаться → {parent['title']} → {sub['title']}", header),
            kb(*rows),
        )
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

        rows = []
        for i, s in enumerate(sub2.get("services", [])):
            rows.append(
                [
                    InlineKeyboardButton(
                        f"{s['name']} — {s['price']}",
                        callback_data=f"srv3:{parent_code}:{sub_code}:{sub2_code}:{i}",
                    )
                ]
            )

        if parent_code in PREP_SECTIONS:
            rows.append(
                [InlineKeyboardButton("📚 Как подготовиться", callback_data=f"prep:{parent_code}")]
            )
        rows.append(
            [
                InlineKeyboardButton(
                    f"◀️ К {sub['title']}", callback_data=f"sub:{parent_code}:{sub_code}"
                )
            ]
        )
        rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

        header = f"{sub2['title']}\n\n"
        if sub2.get("description"):
            header += f"{sub2['description']}\n\n"
        header += "Выберите:"

        await safe_edit(
            query,
            context,
            hp(f"📅 Хочу записаться → {parent['title']} → {sub2['title']}", header),
            kb(*rows),
        )
        return

    if data.startswith("srv:") and data.count(":") == 2:
        parts = data.split(":")
        code, idx = parts[1], int(parts[2])
        s = BOOKING[code]["services"][idx]
        if s.get("virtual"):
            await slot_callback(update, context)
            return
        stats_store.bump("funnel.service")
        stats_store.save()
        await show_service_result(
            query,
            context,
            s,
            service_callback=data,
            back_callback=f"book:{code}",
            back_title="категориям",
            parent_code=code,
            breadcrumb=f"📅 Хочу записаться → {BOOKING[code]['title']}",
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
        s = sub["services"][idx]
        stats_store.bump("funnel.service")
        stats_store.save()
        await show_service_result(
            query,
            context,
            s,
            service_callback=data,
            back_callback=f"sub:{parent_code}:{sub_code}",
            back_title=sub["title"],
            parent_code=parent_code,
            breadcrumb=f"📅 Хочу записаться → {parent['title']} → {sub['title']}",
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
        s = sub2["services"][idx]
        stats_store.bump("funnel.service")
        stats_store.save()
        await show_service_result(
            query,
            context,
            s,
            service_callback=data,
            back_callback=f"sub2:{parent_code}:{sub_code}:{sub2_code}",
            back_title=sub2["title"],
            parent_code=parent_code,
            breadcrumb=f"📅 Хочу записаться → {parent['title']} → {sub2['title']}",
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
    sid = service_id_from_url(service.get("url", ""))

    prep_cb = None
    if parent_code in PREP_SECTIONS:
        cb = f"prep_srv:{parent_code}:{service_callback}"
        if len(cb.encode("utf-8")) <= MAX_CALLBACK_LEN:
            prep_cb = cb

    abon_cb = None
    if parent_code in ABONEMENT_SECTIONS:
        cb = f"sub_calc:{service_callback}"
        if len(cb.encode("utf-8")) <= MAX_CALLBACK_LEN:
            abon_cb = cb

    keyboard = []

    if sid:
        text = (
            f"✅ {service['name']} — {service['price']}\n\n"
            "Здесь можно посмотреть свободные окна у мастеров "
            "и сразу оформить запись онлайн."
        )
        msrv_cb = f"slot:msrv:{sid}:{service_callback}"
        if len(msrv_cb.encode("utf-8")) <= MAX_CALLBACK_LEN:
            keyboard.append(
                [InlineKeyboardButton("👩 Выбрать мастера и время", callback_data=msrv_cb)]
            )
    else:
        text = (
            f"✅ {service['name']} — {service['price']}\n\n"
            f"Запись на эту услугу — только через администратора: {PHONE_DISPLAY}"
        )
        keyboard.append([InlineKeyboardButton("💬 Написать администратору", url=URL_QUESTION)])

    if abon_cb:
        keyboard.append([InlineKeyboardButton("📦 Узнать про абонемент", callback_data=abon_cb)])
    if prep_cb:
        keyboard.append([InlineKeyboardButton("📚 Как подготовиться", callback_data=prep_cb)])

    keyboard.append([InlineKeyboardButton(f"◀️ К {back_title}", callback_data=back_callback)])
    keyboard.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    await safe_edit(query, context, hp(breadcrumb, text), kb(*keyboard))


# ==============================================
# АБОНЕМЕНТ
# ==============================================


async def show_subscription_calc(update, context):
    query = update.callback_query
    service_callback = query.data.split(":", 1)[1]

    service, parent_code, _ = find_service(service_callback)
    if not service:
        await safe_edit(query, context, "⚠️ Услуга не найдена.")
        return

    price = parse_price(service["price"])
    if price == 0:
        await safe_edit(query, context, "⚠️ Не удалось рассчитать стоимость.")
        return

    sum_5 = round(price * 5 * 0.95)
    sum_10 = round(price * 10 * 0.85)
    save_5 = price * 5 - sum_5
    save_10 = price * 10 - sum_10

    text = (
        f"📦 Абонемент на «{service['name']}»\n\n"
        f"Цена одной процедуры — {service['price']}.\n\n"
        f"🎁 При покупке курса вы экономите:\n\n"
        f"▸ 5 процедур — скидка 5%\n"
        f"   Стоимость: от {format_money(sum_5)} ₽\n"
        f"   Экономия: от {format_money(save_5)} ₽\n\n"
        f"▸ 10 процедур — скидка 15%\n"
        f"   Стоимость: от {format_money(sum_10)} ₽\n"
        f"   Экономия: от {format_money(save_10)} ₽\n\n"
        f"📌 Точная стоимость — у администратора."
    )

    short_name = service["name"].split(" (")[0].lower()

    keyboard = [
        [
            InlineKeyboardButton(
                "💬 Хочу купить 5 процедур", callback_data=f"buy:5:{service_callback}"
            )
        ],
        [
            InlineKeyboardButton(
                "💬 Хочу купить 10 процедур", callback_data=f"buy:10:{service_callback}"
            )
        ],
        [InlineKeyboardButton(f"◀️ Вернуться к {short_name}", callback_data=service_callback)],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
    ]

    await safe_edit(query, context, hp("📅 Хочу записаться → Абонемент", text), kb(*keyboard))


async def process_buy_subscription(update, context):
    query = update.callback_query
    parts = query.data.split(":", 2)
    count = int(parts[1])
    service_callback = parts[2]

    service, parent_code, breadcrumb = find_service(service_callback)
    if not service:
        await safe_edit(query, context, "⚠️ Услуга не найдена.")
        return

    price = parse_price(service["price"])
    coeff = 0.95 if count == 5 else 0.85
    total = round(price * count * coeff)

    parent_label = get_parent_short_name(parent_code)

    extra = (
        f"💬 Услуга: {service['name']}\n"
        f"📊 Категория: {breadcrumb}\n"
        f"🔢 Количество: {count} процедур\n"
        f"💰 Сумма: {format_money(total)} ₽"
    )
    await notify_admin_button(update, context, "📦 АБОНЕМЕНТ", extra, kind="booking")

    message_text = (
        f"Хочу приобрести абонемент на {parent_label} "
        f"«{service['name']}» — {count} процедур за {format_money(total)} ₽."
    )
    buy_url = chat_url(message_text)
    if len(buy_url) > 2000:
        buy_url = URL_SUBSCRIPTION

    text = (
        f"📦 Абонемент на «{service['name']}»\n\n"
        f"🔢 Количество: {count} процедур\n"
        f"💰 Стоимость: {format_money(total)} ₽\n\n"
        f"Нажмите кнопку ниже — откроется чат с администратором, "
        f"где уже будет подготовлено сообщение с деталями."
    )

    keyboard = [
        [InlineKeyboardButton("💬 Отправить администратору", url=buy_url)],
        [
            InlineKeyboardButton(
                "◀️ Вернуться к абонементу", callback_data=f"sub_calc:{service_callback}"
            )
        ],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
    ]

    await safe_edit(
        query,
        context,
        hp("📅 Хочу записаться → Абонемент → Покупка", text),
        kb(*keyboard),
    )


# ==============================================
# 2. ПОДГОТОВКА
# ==============================================


async def show_prep_menu(update, context):
    query = update.callback_query
    keyboard = [
        [InlineKeyboardButton("⚡ Электроэпиляция", callback_data="prep:epilation")],
        [InlineKeyboardButton("💡 Лазерная эпиляция", callback_data="prep:laser")],
        [InlineKeyboardButton("🌿 Депиляция", callback_data="prep:depilation")],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
    ]
    await safe_edit(
        query,
        context,
        hp(
            "📚 Подготовка к эпиляции",
            "📚 Подготовка к эпиляции\n\nВыберите тип эпиляции:",
        ),
        kb(*keyboard),
    )


async def prep_callback(update, context):
    query = update.callback_query
    data = query.data

    from_service = False
    back_to_service = None

    if data.startswith("prep_srv:"):
        parts = data.split(":", 2)
        code = parts[1]
        back_to_service = parts[2] if len(parts) > 2 else None
        from_service = True
    else:
        code = data.split(":", 1)[1]

    text = PREP_TEXTS.get(code, "Информация недоступна.")
    titles = {
        "epilation": "электроэпиляции",
        "laser": "лазерной эпиляции",
        "depilation": "депиляции",
    }
    after_title = titles.get(code, "процедуры")

    keyboard = []
    if from_service and back_to_service:
        keyboard.append(
            [InlineKeyboardButton("↩️ Вернуться к записи", callback_data=back_to_service)]
        )

    if from_service and back_to_service:
        after_cb = f"after_srv:{code}:{back_to_service}"
    else:
        after_cb = f"after:{code}"

    keyboard.append([InlineKeyboardButton(f"💆 Уход после {after_title}", callback_data=after_cb)])
    keyboard.append([InlineKeyboardButton("◀️ К подготовке", callback_data="main:prep")])
    keyboard.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    await safe_edit(query, context, hp(f"📚 Подготовка → {after_title}", text), kb(*keyboard))


# ==============================================
# 3. УХОД
# ==============================================


async def show_after_menu(update, context):
    query = update.callback_query
    keyboard = [
        [InlineKeyboardButton("⚡ Электроэпиляция", callback_data="after:epilation")],
        [InlineKeyboardButton("💡 Лазерная эпиляция", callback_data="after:laser")],
        [InlineKeyboardButton("🌿 Депиляция", callback_data="after:depilation")],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
    ]
    await safe_edit(
        query,
        context,
        hp("💆 Уход после эпиляции", "💆 Уход после эпиляции\n\nВыберите тип эпиляции:"),
        kb(*keyboard),
    )


async def after_callback(update, context):
    query = update.callback_query
    data = query.data

    from_service = False
    back_to_service = None

    if data.startswith("after_srv:"):
        parts = data.split(":", 2)
        code = parts[1]
        back_to_service = parts[2] if len(parts) > 2 else None
        from_service = True
    else:
        code = data.split(":", 1)[1]

    text = AFTER_TEXTS.get(code, "Информация недоступна.")
    titles = {
        "epilation": "электроэпиляции",
        "laser": "лазерной эпиляции",
        "depilation": "депиляции",
    }
    prep_title = titles.get(code, "процедуры")

    keyboard = []
    if from_service and back_to_service:
        keyboard.append(
            [InlineKeyboardButton("↩️ Вернуться к записи", callback_data=back_to_service)]
        )

    if from_service and back_to_service:
        prep_cb = f"prep_srv:{code}:{back_to_service}"
    else:
        prep_cb = f"prep:{code}"

    keyboard.append([InlineKeyboardButton(f"📚 Подготовка к {prep_title}", callback_data=prep_cb)])
    keyboard.append([InlineKeyboardButton("◀️ К уходу", callback_data="main:after")])
    keyboard.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    await safe_edit(query, context, hp(f"💆 Уход → {prep_title}", text), kb(*keyboard))


# ==============================================
# 4. ПРАЙС-ЛИСТ
# ==============================================


async def show_price_menu(update, context):
    query = update.callback_query
    keyboard = [
        [InlineKeyboardButton("⚡ Электроэпиляция", callback_data="price:epilation")],
        [InlineKeyboardButton("💡 Лазерная эпиляция", callback_data="price:laser")],
        [InlineKeyboardButton("🌿 Депиляция (воск)", callback_data="price:depilation")],
        [InlineKeyboardButton("🔸 Эстетика тела", callback_data="price:body")],
        [InlineKeyboardButton("🔹 Эстетика лица", callback_data="price:cosmetology")],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
    ]
    await safe_edit(
        query,
        context,
        hp("📋 Прайс-лист", "📋 Прайс-лист MintGlow\n\nВыберите раздел:"),
        kb(*keyboard),
    )


async def price_callback(update, context):
    query = update.callback_query
    code = query.data.split(":", 1)[1]

    text = PRICE_TEXTS.get(code, "Информация недоступна.")

    keyboard = [[InlineKeyboardButton("📅 Записаться", callback_data="main:booking")]]
    if code in PREP_SECTIONS:
        keyboard.append(
            [InlineKeyboardButton("📚 Как подготовиться", callback_data=f"prep:{code}")]
        )
    if code in ABONEMENT_SECTIONS:
        keyboard.append(
            [InlineKeyboardButton("📦 Узнать про абонемент", callback_data="promo:subscriptions")]
        )
    keyboard.append([InlineKeyboardButton("◀️ К прайс-листу", callback_data="main:price")])
    keyboard.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    await safe_edit(query, context, hp(f"📋 Прайс-лист → {code}", text), kb(*keyboard))


# ==============================================
# 5. АКЦИИ
# ==============================================


async def show_promo_menu(update, context):
    query = update.callback_query
    keyboard = [
        [InlineKeyboardButton("⭐ Отзывы и бонусы", callback_data="promo:review")],
        [InlineKeyboardButton("✨ Знакомство с мастером", callback_data="promo:new")],
        [InlineKeyboardButton("📦 Абонементы", callback_data="promo:subscriptions")],
        [InlineKeyboardButton("💰 Мои бонусы", callback_data="promo:bonus")],
        [InlineKeyboardButton("🎁 Подарочный сертификат", callback_data="promo:certificate")],
        [InlineKeyboardButton("👯 Приведи подругу", callback_data="promo:friend")],
        [InlineKeyboardButton("📢 Другие акции", callback_data="promo:other")],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
    ]
    await safe_edit(
        query,
        context,
        hp(
            "🎁 Акции и бонусы",
            "🎁 Акции и бонусы\n\n💡 Не нашли нужное? Нажмите «✍️ Задать вопрос».",
        ),
        kb(*keyboard),
    )


async def promo_callback(update, context):
    query = update.callback_query
    code = query.data.split(":", 1)[1]
    text = PROMO_TEXTS.get(code, "Информация недоступна.")

    if code == "review":
        keyboard = [
            [
                InlineKeyboardButton("Яндекс Карты", url=URL_REVIEW_YANDEX),
                InlineKeyboardButton("2ГИС", url=URL_REVIEW_2GIS),
            ],
            [
                InlineKeyboardButton("Zoon", url=URL_REVIEW_Zoon),
                InlineKeyboardButton("Google", url=URL_REVIEW_GOOGLE),
            ],
            [InlineKeyboardButton("Stilistic", url=URL_REVIEW_STILISTIC)],
            [InlineKeyboardButton("💬 Сообщить об отзыве", url=URL_REVIEW)],
            [InlineKeyboardButton("◀️ К акциям", callback_data="main:promo")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
    elif code == "new":
        keyboard = [
            [InlineKeyboardButton("💬 Узнать подробнее", url=URL_NEW_MASTER)],
            [InlineKeyboardButton("◀️ К акциям", callback_data="main:promo")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
    elif code == "subscriptions":
        keyboard = [
            [InlineKeyboardButton("💬 Узнать подробнее", url=URL_SUBSCRIPTION)],
            [InlineKeyboardButton("◀️ К акциям", callback_data="main:promo")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
    elif code == "bonus":
        keyboard = [
            [InlineKeyboardButton("💬 Узнать баланс бонусов", url=URL_BONUS_BALANCE)],
            [InlineKeyboardButton("◀️ К акциям", callback_data="main:promo")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
    elif code == "certificate":
        keyboard = [
            [InlineKeyboardButton("💬 Купить сертификат", url=URL_CERTIFICATE)],
            [InlineKeyboardButton("◀️ К акциям", callback_data="main:promo")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
    elif code == "friend":
        keyboard = [
            [InlineKeyboardButton("💬 Сообщить администратору", url=URL_FRIEND)],
            [InlineKeyboardButton("◀️ К акциям", callback_data="main:promo")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
    elif code == "other":
        keyboard = [
            [InlineKeyboardButton("💬 Уточнить актуальные акции", url=URL_QUESTION)],
            [InlineKeyboardButton("✈️ Telegram-канал", url=URL_TELEGRAM_CHANNEL)],
            [InlineKeyboardButton("📸 Instagram", url=URL_INSTAGRAM)],
            [InlineKeyboardButton("🅥 VK", url=URL_VK)],
            [InlineKeyboardButton("◀️ К акциям", callback_data="main:promo")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
    else:
        keyboard = [
            [InlineKeyboardButton("◀️ К акциям", callback_data="main:promo")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]

    await safe_edit(query, context, hp(f"🎁 Акции → {code}", text), kb(*keyboard))


# ==============================================
# 6. О СТУДИИ
# ==============================================


async def show_about_menu(update, context):
    query = update.callback_query
    keyboard = [
        [InlineKeyboardButton("👩‍🎨 Наши мастера", callback_data="about:masters")],
        [InlineKeyboardButton("📍 Как добраться", callback_data="about:route")],
        [InlineKeyboardButton("⭐ Оставить отзыв", callback_data="about:review")],
        [InlineKeyboardButton("📢 Мы в соцсетях", callback_data="about:social")],
        [InlineKeyboardButton("❓ Ответы про запись и оплату", callback_data="about:faq")],
        [InlineKeyboardButton("📖 Отзывы клиентов", callback_data="about:client_reviews")],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
    ]
    await safe_edit(
        query,
        context,
        hp("ℹ️ О студии", "ℹ️ О студии\n\nВыберите раздел:"),
        kb(*keyboard),
    )


async def about_callback(update, context):
    query = update.callback_query
    data = query.data.split(":", 1)[1]

    if data == "masters":
        keyboard = []
        for code, m in MASTERS.items():
            keyboard.append([InlineKeyboardButton(m["title"], callback_data=f"master:{code}")])
        keyboard.append(
            [InlineKeyboardButton("◀️ К разделу «О студии»", callback_data="main:about")]
        )
        keyboard.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])
        await safe_edit(
            query,
            context,
            hp("ℹ️ О студии → Наши мастера", "👩‍🎨 Наши мастера\n\nВыберите мастера:"),
            kb(*keyboard),
        )
        return

    if data == "route":
        keyboard = [
            [InlineKeyboardButton("📸 Фото входа", url=URL_ENTRANCE_PHOTO)],
            [InlineKeyboardButton("🗺 Яндекс.Карты", url=URL_MAPS_YANDEX)],
            [InlineKeyboardButton("🗺 Google Maps", url=URL_MAPS_GOOGLE)],
            [InlineKeyboardButton("◀️ К разделу «О студии»", callback_data="main:about")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
        await safe_edit(
            query,
            context,
            hp("ℹ️ О студии → Как добраться", ADDRESS_TEXT),
            kb(*keyboard),
        )
        return

    if data == "review":
        text = (
            "⭐ Ваше мнение очень важно!\n\n"
            "За отзыв начисляем +300 баллов,\n"
            "за отзыв с фото — +100 баллов.\n\n"
            "Оставить отзыв:\n\n"
            "После того как вы оставили отзыв — нажмите кнопку ниже, "
            "и отправьте скриншот, чтобы администратор начислил бонусы."
        )
        keyboard = [
            [
                InlineKeyboardButton("Яндекс Карты", url=URL_REVIEW_YANDEX),
                InlineKeyboardButton("2ГИС", url=URL_REVIEW_2GIS),
            ],
            [
                InlineKeyboardButton("Zoon", url=URL_REVIEW_Zoon),
                InlineKeyboardButton("Google", url=URL_REVIEW_GOOGLE),
            ],
            [InlineKeyboardButton("Stilistic", url=URL_REVIEW_STILISTIC)],
            [InlineKeyboardButton("💬 Сообщить об отзыве", url=URL_REVIEW)],
            [InlineKeyboardButton("◀️ К разделу «О студии»", callback_data="main:about")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
        await safe_edit(query, context, hp("ℹ️ О студии → Оставить отзыв", text), kb(*keyboard))
        return

    if data == "social":
        text = (
            "📢 Мы в соцсетях\n\n"
            "• Telegram-канал — акции и горящие места\n"
            "• Instagram — фото, отзывы, истории\n"
            "• VK — новости студии"
        )
        keyboard = [
            [InlineKeyboardButton("✈️ Telegram-канал", url=URL_TELEGRAM_CHANNEL)],
            [InlineKeyboardButton("📸 Instagram", url=URL_INSTAGRAM)],
            [InlineKeyboardButton("🅥 VK", url=URL_VK)],
            [InlineKeyboardButton("◀️ К разделу «О студии»", callback_data="main:about")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
        await safe_edit(query, context, hp("ℹ️ О студии → Соцсети", text), kb(*keyboard))
        return

    if data == "faq":
        keyboard = [
            [InlineKeyboardButton("Как можно оплатить?", callback_data="faq:pay")],
            [
                InlineKeyboardButton(
                    "Как отменить или перенести запись?", callback_data="faq:cancel"
                )
            ],
            [InlineKeyboardButton("Что делать, если опаздываю?", callback_data="faq:late")],
            [
                InlineKeyboardButton(
                    "Можно ли записаться день в день?", callback_data="faq:same_day"
                )
            ],
            [InlineKeyboardButton("Как связаться с администратором?", callback_data="faq:contact")],
            [InlineKeyboardButton("◀️ К разделу «О студии»", callback_data="main:about")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
        await safe_edit(
            query,
            context,
            hp(
                "ℹ️ О студии → Ответы про запись и оплату",
                "❓ Ответы про запись и оплату\n\nВыберите вопрос:",
            ),
            kb(*keyboard),
        )
        return

    if data == "client_reviews":
        text = "📖 Отзывы клиентов\n\nЧитайте реальные отзывы о студии MintGlow на Яндекс.Картах."
        keyboard = [
            [InlineKeyboardButton("📖 Читать отзывы", url=URL_CLIENT_REVIEWS)],
            [InlineKeyboardButton("◀️ К разделу «О студии»", callback_data="main:about")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
        await safe_edit(query, context, hp("ℹ️ О студии → Отзывы клиентов", text), kb(*keyboard))
        return


async def master_callback(update, context):
    query = update.callback_query
    code = query.data.split(":", 1)[1]
    m = MASTERS.get(code)
    if not m:
        await safe_edit(query, context, "⚠️ Мастер не найден.")
        return

    keyboard = [
        [InlineKeyboardButton("📅 Записаться", url=DIKIDI_URL)],
        [InlineKeyboardButton("◀️ К мастерам", callback_data="about:masters")],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
    ]
    await safe_edit(
        query,
        context,
        hp(f"ℹ️ О студии → Мастера → {m['title']}", m["card"]),
        kb(*keyboard),
    )


# ==============================================
# FAQ
# ==============================================


async def faq_callback(update, context):
    query = update.callback_query
    code = query.data.split(":", 1)[1]

    if code == "contact":
        text = f"📞 {PHONE_DISPLAY}\n(нажмите, чтобы позвонить)"
        keyboard = [
            [InlineKeyboardButton("📞 Позвонить", url=PHONE_TEL)],
            [InlineKeyboardButton("✈️ Telegram", url=URL_QUESTION)],
            [InlineKeyboardButton("💬 WhatsApp", url=URL_WHATSAPP)],
            [InlineKeyboardButton("📱 МАХ", url=URL_MAX)],
            [InlineKeyboardButton("◀️ К вопросам", callback_data="about:faq")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
        await safe_edit(query, context, hp("ℹ️ О студии → FAQ → Связь", text), kb(*keyboard))
        return

    text = FAQ_TEXTS.get(code, "Информация недоступна.")

    if code == "cancel":
        keyboard = [
            [InlineKeyboardButton("🔄 Перенести запись", url=URL_TRANSFER)],
            [InlineKeyboardButton("❌ Отменить запись", url=URL_CANCEL)],
            [InlineKeyboardButton("◀️ К вопросам", callback_data="about:faq")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
    elif code == "pay":
        keyboard = [
            [InlineKeyboardButton("💬 Написать администратору", url=URL_PAYMENT)],
            [InlineKeyboardButton("◀️ К вопросам", callback_data="about:faq")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
    elif code == "late":
        keyboard = [
            [InlineKeyboardButton("💬 Написать администратору", url=URL_LATE)],
            [InlineKeyboardButton("◀️ К вопросам", callback_data="about:faq")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
    elif code == "same_day":
        keyboard = [
            [InlineKeyboardButton("💬 Написать администратору", url=URL_SAME_DAY)],
            [InlineKeyboardButton("◀️ К вопросам", callback_data="about:faq")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
    else:
        keyboard = [
            [InlineKeyboardButton("◀️ К вопросам", callback_data="about:faq")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]

    await safe_edit(query, context, hp("ℹ️ О студии → FAQ", text), kb(*keyboard))


# ==============================================
# 7. ЗАДАТЬ ВОПРОС
# ==============================================


async def show_ask(update, context):
    query = update.callback_query
    text = (
        "✍️ Задать вопрос администратору\n\n"
        "Перейдите в чат со студией — администратор ответит в ближайшее время."
    )
    keyboard = [
        [InlineKeyboardButton("💬 Написать администратору", url=URL_QUESTION)],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
    ]
    await safe_edit(query, context, hp("✍️ Задать вопрос", text), kb(*keyboard))


# ==============================================
# ОБРАБОТКА ТЕКСТА
# ==============================================


def _parse_booking_contact_message(value: str) -> tuple[str | None, str | None]:
    """Извлекает имя и российский телефон из сообщения в любом порядке."""
    digits = re.sub(r"\D", "", value or "")
    phone = None

    if len(digits) == 10:
        phone = "+7" + digits
    elif len(digits) == 11 and digits.startswith("8"):
        phone = "+7" + digits[1:]
    elif len(digits) == 11 and digits.startswith("7"):
        phone = "+" + digits

    name_candidate = re.sub(r"\d", "", value or "")
    name_candidate = re.sub(r"[+().,\-/]+", " ", name_candidate)
    name_candidate = " ".join(name_candidate.split()).strip()

    valid_name = (
        2 <= len(name_candidate) <= 80
        and re.fullmatch(
            r"[^\W\d_]+(?:[ '-][^\W\d_]+)*",
            name_candidate,
            flags=re.UNICODE,
        )
        is not None
    )
    return (name_candidate if valid_name else None), phone


async def handle_message(update, context):
    user_text = update.message.text or ""
    if not user_text.strip():
        return

    # --- Сбор контактов для прямой записи ---
    awaiting = context.user_data.get("awaiting")
    if awaiting == "client_name":
        name, phone = _parse_booking_contact_message(user_text)
        phone = phone or context.user_data.get("client_phone")

        if name:
            context.user_data["client_name"] = name
        if phone:
            context.user_data["client_phone"] = phone

        if name and phone:
            context.user_data["awaiting"] = None
            from slot_finder import _process_pending_bookings

            await _process_pending_bookings(update, context, admin_id=ADMIN_ID)
            return

        if name:
            context.user_data["awaiting"] = "client_phone"
            await update.message.reply_text(
                "📞 Укажите номер телефона для связи.\n"
                "Например: +7 999 123-45-67"
            )
            return

        if phone:
            await update.message.reply_text(
                "👤 Спасибо! Теперь укажите ваше имя. Например: Анна."
            )
            return

        await update.message.reply_text(
            "Не удалось распознать данные. Напишите имя и телефон одним сообщением "
            "или сначала только имя.\n"
            "Например: Анна +7 999 123-45-67"
        )
        return

    if awaiting == "client_phone":
        _, phone = _parse_booking_contact_message(user_text)
        if not phone:
            await update.message.reply_text(
                "Не удалось распознать номер. Укажите российский номер "
                "из 10 или 11 цифр. Например: +7 999 123-45-67."
            )
            return

        context.user_data["client_phone"] = phone
        context.user_data["awaiting"] = None
        from slot_finder import _process_pending_bookings

        await _process_pending_bookings(update, context, admin_id=ADMIN_ID)
        return

    text_lower = user_text.lower()

    if any(k in text_lower for k in ["записаться", "запись", "запишите"]):
        stats_store.bump("funnel.booking_choice")
        stats_store.save()
        rows = [
            [InlineKeyboardButton("📋 Выбрать услугу", callback_data="book:start_services")],
            [InlineKeyboardButton("👩 Выбрать мастера", callback_data="slot:start")],
        ]
        rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])
        await update.message.reply_text(
            hp("📅 Хочу записаться", "📅 Хочу записаться\n\nКак вам удобнее выбрать?"),
            reply_markup=kb(*rows),
        )
        return

    if any(k in text_lower for k in ["подготовка", "подготовиться"]):
        keyboard = [
            [InlineKeyboardButton("⚡ Электроэпиляция", callback_data="prep:epilation")],
            [InlineKeyboardButton("💡 Лазерная эпиляция", callback_data="prep:laser")],
            [InlineKeyboardButton("🌿 Депиляция", callback_data="prep:depilation")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
        await update.message.reply_text(
            hp("📚 Подготовка к эпиляции", "📚 Подготовка к эпиляции\n\nВыберите тип:"),
            reply_markup=kb(*keyboard),
        )
        return

    if any(k in text_lower for k in ["уход", "после процедуры"]):
        keyboard = [
            [InlineKeyboardButton("⚡ Электроэпиляция", callback_data="after:epilation")],
            [InlineKeyboardButton("💡 Лазерная эпиляция", callback_data="after:laser")],
            [InlineKeyboardButton("🌿 Депиляция", callback_data="after:depilation")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
        await update.message.reply_text(
            hp("💆 Уход после эпиляции", "💆 Уход после эпиляции\n\nВыберите тип:"),
            reply_markup=kb(*keyboard),
        )
        return

    if any(k in text_lower for k in ["акции", "скидки", "бонусы"]):
        keyboard = [
            [InlineKeyboardButton("⭐ Отзывы и бонусы", callback_data="promo:review")],
            [InlineKeyboardButton("✨ Знакомство с мастером", callback_data="promo:new")],
            [InlineKeyboardButton("📦 Абонементы", callback_data="promo:subscriptions")],
            [InlineKeyboardButton("💰 Мои бонусы", callback_data="promo:bonus")],
            [InlineKeyboardButton("🎁 Подарочный сертификат", callback_data="promo:certificate")],
            [InlineKeyboardButton("👯 Приведи подругу", callback_data="promo:friend")],
            [InlineKeyboardButton("📢 Другие акции", callback_data="promo:other")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
        await update.message.reply_text(
            hp("🎁 Акции и бонусы", "🎁 Акции и бонусы\n\nВыберите раздел:"),
            reply_markup=kb(*keyboard),
        )
        return

    if any(k in text_lower for k in ["цена", "прайс", "стоимость"]):
        keyboard = [
            [InlineKeyboardButton("⚡ Электроэпиляция", callback_data="price:epilation")],
            [InlineKeyboardButton("💡 Лазерная эпиляция", callback_data="price:laser")],
            [InlineKeyboardButton("🌿 Депиляция", callback_data="price:depilation")],
            [InlineKeyboardButton("🔸 Эстетика тела", callback_data="price:body")],
            [InlineKeyboardButton("🔹 Эстетика лица", callback_data="price:cosmetology")],
            [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
        ]
        await update.message.reply_text(
            hp("📋 Прайс-лист", "📋 Прайс-лист MintGlow\n\nВыберите раздел:"),
            reply_markup=kb(*keyboard),
        )
        return

    sent = await notify_admin(update, context, tag="", extra=f"💬 Сообщение: {user_text}")

    if sent:
        text = (
            "✍️ Я передал ваш вопрос администратору. "
            "Он ответит в ближайшее время.\n\n"
            "Если срочно — напишите напрямую:"
        )
    else:
        text = "✍️ Ваш вопрос будет передан администратору.\n\nЕсли срочно — напишите напрямую:"

    keyboard = [
        [InlineKeyboardButton("💬 Написать администратору", url=URL_QUESTION)],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
    ]
    await update.message.reply_text(text, reply_markup=kb(*keyboard))


# ==============================================
# ЗАПУСК
# ==============================================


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


def run_bot():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    # Не записываем URL HTTP-запросов: в Telegram API URL содержит токен.
    for logger_name in ("httpx", "httpcore", "telegram.request"):
        logging.getLogger(logger_name).setLevel(logging.WARNING)

    app = Application.builder().token(TELEGRAM_TOKEN).post_stop(_on_shutdown).build()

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
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)


if __name__ == "__main__":
    run_bot()
