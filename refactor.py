"""
Рефакторинг bot_mint:
  - убираем корзину
  - 4hands → 2 записи
  - убираем исключение Аллы из 4hands
  - добавляем create_booking и сбор имени/телефона
"""
import re
import shutil
import sys
from pathlib import Path

ROOT = Path('.')
BKP = ROOT / '.backup'
BKP.mkdir(exist_ok=True)

def backup(p):
    if p.exists():
        shutil.copy(p, BKP / (p.name + '.bak'))

def remove_function(src, name):
    pat = re.compile(
        rf'(?m)^(?:async )?def {re.escape(name)}\s*\(.*?(?=^(?:async )?def |^class |^# =|\Z)',
        re.DOTALL,
    )
    new, n = pat.subn('', src)
    if n == 0:
        print(f'  ⚠️  remove_function: {name} — не найдена, пропуск')
        return src
    return new

def replace_function(src, name, new_code):
    pat = re.compile(
        rf'(?m)^(?:async )?def {re.escape(name)}\s*\(.*?(?=^(?:async )?def |^class |^# =|\Z)',
        re.DOTALL,
    )
    m = pat.search(src)
    if not m:
        print(f'  ⚠️  replace_function: {name} — не найдена, пропуск')
        return src
    start, end = m.span()
    return src[:start] + new_code + '\n\n' + src[end:]

def remove_line_containing(src, substr):
    return '\n'.join(l for l in src.split('\n') if substr not in l)

def replace_exact(src, old, new):
    if old not in src:
        print(f'  ⚠️  replace_exact: фрагмент не найден (первые 60 символов: {old[:60]!r})')
        return src
    return src.replace(old, new, 1)


# ============================================================
# 1. slot_finder.py
# ============================================================

def refactor_slot_finder():
    p = ROOT / 'slot_finder.py'
    if not p.exists():
        sys.exit('❌ slot_finder.py не найден')
    src = p.read_text(encoding='utf-8')
    backup(p)

    # 1.1 Удалить все функции корзины и вспомогательные
    for fname in [
        '_cart_get', '_cart_touch', '_cart_count', '_cart_add',
        '_cart_remove', '_cart_remove_last', '_cart_clear',
        '_cart_normalize', '_map_electro_duration', '_cart_rows',
        '_cart_render_empty', '_cart_render_all', '_cart_render_one',
        '_render_cart_added', '_render_cart_unsupported',
        'slot_cart_add_from_state', 'slot_cart_add', 'slot_cart_match',
        'slot_cart_add_to', 'slot_cart_view', 'slot_cart_view_master',
        'slot_cart_remove', 'slot_cart_remove_last', 'slot_cart_clear',
        'slot_cart_clear_yes', 'slot_cart_clear_all', 'slot_cart_clear_all_yes',
        'slot_cart_add_more', 'slot_cart_find', 'slot_cart_date', 'slot_cart_time',
        '_render_service_pick', '_is_excluded_from_4h',
        'slot_direct_find',
    ]:
        src = remove_function(src, fname)

    # 1.2 Удалить константы
    for token in ['CART_MAX_SERVICES', 'CART_TTL_SECONDS', 'FOUR_HANDS_EXCLUDED']:
        src = remove_line_containing(src, token)

    # 1.3 Удалить все вызовы _cart_rows(context)
    src = remove_line_containing(src, '_cart_rows(context)')

    # 1.4 Заменить slot_choose_service — сразу на экран дат
    src = replace_function(src, 'slot_choose_service', '''async def slot_choose_service(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    s, back_cb = _parse_service_cb(q.data, context)
    if not s:
        await _render_categories(update, context)
        return

    sid = service_id_from_url(s.get("url", ""))
    if not sid:
        await safe_edit(q, context, "⚠️ У этой услуги нет онлайн-записи DiKidi.",
                        kb([InlineKeyboardButton("◀️ Назад", callback_data=back_cb)],
                           [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]))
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

    await _render_dates_from_state(q, context)''')

    # 1.5 Заменить slot_choose_time — ведёт на сбор контактов
    src = replace_function(src, 'slot_choose_time', '''async def slot_choose_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
        await safe_edit(q, context, "⚠️ Сессия устарела. Начни заново.",
                        kb([InlineKeyboardButton("🔄 Заново", callback_data="slot:start")],
                           [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]))
        return

    stats_store.bump("funnel.time_clicked")
    stats_store.save()

    context.user_data["slot_selected_time"] = t
    context.user_data["slot_day"] = ds

    bookings = [{
        "master_id": mid,
        "master_name": mname,
        "service_ids": [sid],
        "service_name": sname,
        "date": ds,
        "time": t,
    }]

    await _ask_client_and_book(update, context, bookings)''')

    # 1.6 Заменить _render_4h_confirm — кнопка «Подтвердить запись»
    src = replace_function(src, '_render_4h_confirm', '''async def _render_4h_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    opt = context.user_data.get("4h_selected")
    service_name = context.user_data.get("4h_service_name", "")
    if not opt:
        await _render_4h_list(update, context)
        return

    day = date.fromisoformat(opt["date"]).strftime("%d.%m.%Y")

    text = (
        "✅ Вы выбрали:\\n\\n"
        f"🤝 Услуга: {service_name}\\n"
        f"👩 Мастера: {opt['name_a']} и {opt['name_b']}\\n"
        f"📅 Дата: {day}\\n"
        f"⏰ Время: {opt['time']}\\n\\n"
        "Будут созданы 2 записи — по одной на каждого мастера, "
        "на одно и то же время.\\n\\n"
        "Нажмите «Подтвердить», укажите имя и телефон — "
        "и мы запишем вас сразу к обоим мастерам."
    )

    keyboard = [
        [InlineKeyboardButton("✅ Подтвердить запись", callback_data="slot:4h_book")],
        [InlineKeyboardButton("◀️ К вариантам", callback_data="slot:4h_back:list")],
        [InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")],
    ]

    await safe_edit(q, context,
                    hp(f"🤝 {service_name} → {opt['name_a']} + {opt['name_b']}", text),
                    kb(*keyboard))''')

    # 1.7 Заменить slot_show_category — без _is_excluded
    src = replace_function(src, 'slot_show_category', '''async def slot_show_category(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
            rows.append([InlineKeyboardButton(sub["title"],
                                              callback_data=f"slot:sub:{code}:{sub['code']}")])
    if "services" in cat:
        for i, s in enumerate(cat["services"]):
            rows.append([InlineKeyboardButton(f"{s['name']} — {s['price']}",
                                              callback_data=f"slot:srv:{code}:{i}")])
    for s in BOOKING.get(code, {}).get("services", []):
        if s.get("virtual"):
            cb = f"slot:4h_start:{s['virtual']}"
            if len(cb.encode("utf-8")) <= MAX_CALLBACK_LEN:
                rows.append([InlineKeyboardButton(f"🤝 {s['name']}", callback_data=cb)])

    rows.append([InlineKeyboardButton("◀️ К категориям", callback_data="slot:back:cats")])
    rows.append([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])

    hint = "Выберите раздел:" if "sub" in cat else "Выберите услугу:"
    await safe_edit(q, context,
                    hp(f"📅 Хочу записаться → {name} → {cat['title']}",
                       f"{cat['title']}\\n\\n{hint}"),
                    kb(*rows))''')

    # 1.8 Заменить _render_services — без _is_excluded
    src = replace_function(src, '_render_services', '''async def _render_services(update, context, services, parent_code,
                           sub_code=None, sub2_code=None, breadcrumb="", description=None):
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

    text = f"{breadcrumb}\\n\\n"
    if description:
        text += f"{description}\\n\\n"
    text += "Выберите услугу:"

    await safe_edit(q, context,
                    hp(f"📅 Хочу записаться → {name} → {breadcrumb}", text),
                    kb(*rows))''')

    # 1.9 Заменить _4h_search — без фильтра по Алле
    src = replace_function(src, '_4h_search', '''async def _4h_search(base_sid: str) -> tuple[list[dict], str | None, int]:
    masters = await _masters_for_service(base_sid)
    if len(masters) < 2:
        return [], "not_enough_masters", 0

    options, err1 = await _4h_search_range(base_sid, masters,
                                            days_from=0, days_to=DAYS_4H_INITIAL)
    options = _diversify_slots(options)
    days = DAYS_4H_INITIAL
    err2 = False

    if len(options) < MAX_4H_OPTIONS:
        extra, err2 = await _4h_search_range(base_sid, masters,
                                              days_from=DAYS_4H_INITIAL,
                                              days_to=DAYS_4H_EXTENDED)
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
    return options, None, days''')

    # 1.10 Заменить slot_callback — без корзины, с 4h_book
    src = replace_function(src, 'slot_callback', '''async def slot_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data

    long_ops = (
        data in ("slot:start", "slot:back:dates") or
        data.startswith("slot:4h_start:") or
        data.startswith("slot:4h_pick:") or
        data.startswith("slot:4h_book") or
        data.startswith("slot:date:") or
        data.startswith("slot:msrv:") or
        data.startswith("slot:master:")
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
        log.exception("slot callback error %s: %s", data, e)''')

    # 1.11 Добавить новые функции в конец файла
    new_tail = '''


# ==============================================
# ПРЯМАЯ ЗАПИСЬ — сбор контактов и создание
# ==============================================

def _plural_bookings(n: int) -> str:
    if n == 1:
        return "запись"
    if n in (2, 3, 4):
        return "записи"
    return "записей"


async def _ask_client_and_book(update: Update, context: ContextTypes.DEFAULT_TYPE, bookings: list[dict]):
    """Сохраняет список записей в state и запускает сбор имени."""
    context.user_data["pending_bookings"] = bookings
    context.user_data["awaiting"] = "client_name"

    q = update.callback_query
    lines = ["📝 Осталось уточнить контакты для записи.\\n"]
    for i, b in enumerate(bookings, 1):
        day = date.fromisoformat(b["date"]).strftime("%d.%m.%Y")
        lines.append(f"{i}. {b['service_name']} — {b['master_name']}, {day} в {b['time']}")
    lines.append("\\n\\nКак вас зовут? (Имя и фамилия)")

    await safe_edit(q, context, hp("📅 Запись", "\\n".join(lines)), kb())


async def _process_pending_bookings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Вызывается после получения телефона. Создаёт все записи."""
    bookings = context.user_data.pop("pending_bookings", [])
    name = context.user_data.pop("client_name", "")
    phone = context.user_data.pop("client_phone", "")

    if not bookings or not name or not phone:
        await update.message.reply_text(
            "⚠️ Не хватает данных для записи. Начните заново.",
            reply_markup=kb([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])
        )
        return

    await update.message.reply_text("⏳ Создаю запись…")

    results = []
    for b in bookings:
        try:
            await dikidi.create_booking(
                master_id=b["master_id"],
                service_ids=b["service_ids"],
                date_str=b["date"],
                time_str=b["time"],
                client_name=name,
                client_phone=phone,
            )
            results.append((b, True, None))
        except DikidiError as e:
            log.warning("booking failed %s: %s", b["master_name"], e)
            results.append((b, False, str(e)))

    ok_count = sum(1 for _, ok, _ in results if ok)
    total = len(results)

    if ok_count == total:
        lines = [f"✅ Готово! Записали вас ({ok_count} {_plural_bookings(ok_count)}):\\n"]
        for b, _, _ in results:
            day = date.fromisoformat(b["date"]).strftime("%d.%m.%Y")
            lines.append(f"• {b['service_name']} — {b['master_name']}, {day} в {b['time']}")
        lines.append(f"\\n📞 {phone}")
        lines.append("\\nАдминистратор свяжется с вами для подтверждения.")
        text = "\\n".join(lines)
    elif ok_count > 0:
        lines = [f"⚠️ Удалось создать {ok_count} из {total} записей:\\n"]
        for b, ok, err in results:
            day = date.fromisoformat(b["date"]).strftime("%d.%m.%Y")
            mark = "✅" if ok else "❌"
            lines.append(f"{mark} {b['service_name']} — {b['master_name']}, {day} в {b['time']}")
            if err:
                lines.append(f"   причина: {err}")
        lines.append("\\nНапишите администратору — он поправит вторую запись.")
        text = "\\n".join(lines)
    else:
        lines = ["⚠️ Не удалось создать запись.\\n"]
        for b, _, err in results:
            lines.append(f"❌ {b['master_name']}: {err}")
        lines.append("\\nНапишите администратору — он поможет.")
        text = "\\n".join(lines)

    await update.message.reply_text(
        text,
        reply_markup=kb([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")])
    )


async def slot_4h_book(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Готовим 2 записи для 4hands и запускаем сбор контактов."""
    q = update.callback_query
    opt = context.user_data.get("4h_selected")
    service_name = context.user_data.get("4h_service_name", "")
    virtual_code = context.user_data.get("4h_virtual", "")
    service = VIRTUAL_SERVICES.get(virtual_code, {})
    base_sid = service.get("base_service_id")

    if not opt or not base_sid:
        await safe_edit(q, context, "⚠️ Сессия устарела. Начните заново.",
                        kb([InlineKeyboardButton("🏠 Главное меню", callback_data="main:menu")]))
        return

    stats_store.bump("funnel.4hands_completed")
    stats_store.save()

    bookings = [
        {
            "master_id": opt["mid_a"],
            "master_name": opt["name_a"],
            "service_ids": [base_sid],
            "service_name": service_name,
            "date": opt["date"],
            "time": opt["time"],
        },
        {
            "master_id": opt["mid_b"],
            "master_name": opt["name_b"],
            "service_ids": [base_sid],
            "service_name": service_name,
            "date": opt["date"],
            "time": opt["time"],
        },
    ]

    await _ask_client_and_book(update, context, bookings)
'''
    if not src.endswith('\n'):
        src += '\n'
    src += new_tail

    p.write_text(src, encoding='utf-8')
    print(f'✅ slot_finder.py: {p.stat().st_size} байт')


# ============================================================
# 2. dikidi_client.py — добавить create_booking
# ============================================================

def refactor_dikidi_client():
    p = ROOT / 'dikidi_client.py'
    if not p.exists():
        sys.exit('❌ dikidi_client.py не найден')
    src = p.read_text(encoding='utf-8')
    backup(p)

    anchor = '    async def healthcheck(self) -> bool:'
    if anchor not in src:
        print('  ⚠️  healthcheck не найден — create_booking не добавлен')
        return

    create_code = '''    async def create_booking(
        self,
        master_id: str,
        service_ids: list[str],
        date_str: str,        # "2026-11-29"
        time_str: str,        # "14:30"
        client_name: str,
        client_phone: str,
    ) -> dict[str, Any]:
        """
        Создаёт запись в DiKidi.

        ⚠️ Эндпоинт и формат payload нужно проверить через DevTools браузера.
        См. инструкцию после запуска скрипта.
        """
        sids = [str(s) for s in service_ids]
        params: list[tuple[str, str]] = [
            ("company_id", self.company_id),
            ("master_id", master_id),
            ("date", date_str),
            ("time", time_str),
            ("client_name", client_name),
            ("client_phone", client_phone),
        ]
        for sid in sids:
            params.append(("services_id[]", sid))

        url = f"{BASE_URL}/ru/ajax/newrecord/to_record/?{urlencode(params)}"

        try:
            client = await self._get_client()
            r = await client.post(url, headers={
                "X-Requested-With": "XMLHttpRequest",
                "Referer": f"{BASE_URL}/ru/record/{self.company_id}",
            })
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError) as e:
            raise DikidiError(f"Ошибка создания записи: {e}") from e

        if not isinstance(data, dict):
            raise DikidiError("DiKidi вернул неожиданный ответ при создании записи")

        if data.get("error") or data.get("status") == "error":
            raise DikidiError(f"DiKidi отклонил запись: {data}")

        return data

'''
    src = src.replace(anchor, create_code + anchor, 1)
    p.write_text(src, encoding='utf-8')
    print(f'✅ dikidi_client.py: {p.stat().st_size} байт')


# ============================================================
# 3. bot.py — убрать cart, добавить сбор имени/телефона
# ============================================================

def refactor_bot():
    p = ROOT / 'bot.py'
    if not p.exists():
        sys.exit('❌ bot.py не найден')
    src = p.read_text(encoding='utf-8')
    backup(p)

    # 3.1 Убрать импорты cart
    src = replace_exact(
        src,
        '    _cart_count, _cart_rows, _plural_services,\n',
        ''
    )

    # 3.2 Убрать все вызовы _cart_rows(context)
    src = remove_line_containing(src, '_cart_rows(context)')

    # 3.3 Заменить блок main:menu (без проверки корзины)
    src = replace_exact(
        src,
        '''        if data == "main:menu":
            if _cart_count(context) > 0:
                n = _cart_count(context)
                text = (f"🛍️ У вас непустая корзина ({n} {_plural_services(n)}).\\n\\n"
                        "При переходе в главное меню корзина очистится.")
                await safe_edit(query, context, text,
                                kb([InlineKeyboardButton("✅ Да, в главное меню",
                                                          callback_data="main:menu_confirm")],
                                   [InlineKeyboardButton("◀️ Нет, остаться",
                                                          callback_data="slot:cart_view")]))
                return
            await show_main_menu(update, context)
            return
''',
        '''        if data == "main:menu":
            await show_main_menu(update, context)
            return
'''
    )

    # 3.4 Убрать carts/cart_updated_at из _EPHEMERAL_KEYS
    src = replace_exact(
        src,
        '    "carts", "cart_updated_at",\n',
        ''
    )

    # 3.5 Добавить awaiting-логику в handle_message
    src = replace_exact(
        src,
        '''async def handle_message(update, context):
    user_text = update.message.text or ""
    if not user_text.strip():
        return

    text_lower = user_text.lower()
''',
        '''async def handle_message(update, context):
    user_text = update.message.text or ""
    if not user_text.strip():
        return

    # --- Сбор контактов для прямой записи ---
    awaiting = context.user_data.get("awaiting")
    if awaiting == "client_name":
        context.user_data["client_name"] = user_text.strip()
        context.user_data["awaiting"] = "client_phone"
        await update.message.reply_text(
            "📞 Укажите номер телефона для связи:\\n"
            "Например: +7 999 123-45-67"
        )
        return

    if awaiting == "client_phone":
        context.user_data["client_phone"] = user_text.strip()
        context.user_data["awaiting"] = None
        from slot_finder import _process_pending_bookings
        await _process_pending_bookings(update, context)
        return

    text_lower = user_text.lower()
'''
    )

    p.write_text(src, encoding='utf-8')
    print(f'✅ bot.py: {p.stat().st_size} байт')


# ============================================================
# Запуск
# ============================================================

if __name__ == '__main__':
    print('🔄 Рефакторинг...\n')
    print('→ slot_finder.py')
    refactor_slot_finder()
    print('→ dikidi_client.py')
    refactor_dikidi_client()
    print('→ bot.py')
    refactor_bot()
    print('\n✅ Готово. Бэкапы в .backup/')
