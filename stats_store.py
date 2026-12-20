# stats_store.py
"""Единое хранилище статистики Telegram-бота.

На Render статистика хранится в PostgreSQL (Neon), поэтому не теряется
при перезапуске или новом развёртывании. Локальный JSON остаётся резервом
для разработки без DATABASE_URL и источником однократной миграции.
"""

from __future__ import annotations

import atexit
import copy
import datetime
import json
import logging
import os
import tempfile
import threading
import time
from typing import Any

from psycopg.types.json import Jsonb

from db import connection

MSK = datetime.timezone(datetime.timedelta(hours=3))
STATS_FILE = os.getenv("STATS_FILE", "stats.json")
# Как часто сбрасывать накопленные изменения в Neon. Раньше запись шла на
# каждое действие в боте: одна и та же строка JSONB перезаписывалась целиком
# до 15 раз за сессию пользователя.
SAVE_INTERVAL_SECONDS = float(os.getenv("STATS_SAVE_INTERVAL_SECONDS", "15"))

_STATS_LOCK = threading.RLock()
_SAVE_LOCK = threading.Lock()
_FLUSHER_LOCK = threading.Lock()
_FLUSH_EVENT = threading.Event()
_dirty = False
_last_saved_at = 0.0
_flusher_started = False
log = logging.getLogger(__name__)

_STATS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS mintglow_bot_stats (
    id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    payload JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
"""

stats: dict[str, Any] = {
    "starts": 0,
    "clicks": 0,
    "funnel": {
        "main_menu": 0,
        "booking_choice": 0,
        "services_branch": 0,
        "masters_branch": 0,
        "master": 0,
        "category": 0,
        "service": 0,
        "masters_for_service": 0,
        "dates_shown": 0,
        "times_shown": 0,
        "time_clicked": 0,
        "time_taken": 0,
        "no_slots_30days": 0,
        "4hands_used": 0,
        "4hands_completed": 0,
    },
    "screen_entries": {},
    "screen_flows": {},
    "categories": {},
    "admin_requests_booking": 0,
    "admin_requests_other": 0,
    "subscriptions": 0,
    "started_at": datetime.datetime.now(MSK),
}


# Экраны, между которыми считаем переходы. Порядок — это шаги воронки:
# по нему видно, ушёл человек дальше, вернулся назад или ушёл в меню.
SCREEN_TITLES: dict[str, str] = {
    "menu": "Главное меню",
    "booking_choice": "Развилка «Записаться»",
    "sections": "Выбор раздела услуг",
    "category": "Услуги раздела",
    "sub": "Подраздел услуг",
    "service_card": "Карточка услуги",
    "masters": "Выбор мастера",
    "cats": "Тип услуги у мастера",
    "subs": "Подраздел у мастера",
    "services": "Список услуг мастера",
    "masters_for_service": "Мастера для услуги",
    "dates": "Календарь дат",
    "times": "Выбор времени",
    "contacts": "Ввод контактов",
    "result": "Итог записи",
    "4h_list": "4 руки — свободные окна",
    "4h_confirm": "4 руки — подтверждение",
    "abonement": "Абонемент",
    "price": "Прайс-лист",
    "promo": "Акции",
    "prep": "Подготовка к эпиляции",
    "after": "Уход после эпиляции",
    "about": "О студии",
    "faq": "Вопросы и ответы",
}

SCREEN_STEPS: dict[str, int] = {
    "menu": 0,
    "booking_choice": 1,
    "sections": 2,
    "category": 3,
    "sub": 3,
    "service_card": 4,
    "masters": 2,
    "cats": 2,
    "subs": 3,
    "services": 4,
    "masters_for_service": 3,
    "dates": 5,
    "times": 6,
    "contacts": 7,
    "result": 8,
}

# Экраны, которые показываем в отчёте: там чаще всего бросают запись.
REPORT_SCREENS = ("dates", "times", "contacts", "services", "masters_for_service")


def _connect():
    if not (os.getenv("DATABASE_URL") or "").strip():
        return None

    return connection()


def _snapshot() -> dict[str, Any]:
    payload = copy.deepcopy(stats)
    payload["started_at"] = payload["started_at"].isoformat()
    return payload


def _read_file() -> dict[str, Any] | None:
    try:
        with open(STATS_FILE, encoding="utf-8") as file:
            saved = json.load(file)
        return saved if isinstance(saved, dict) else None
    except FileNotFoundError:
        return None
    except Exception:
        log.exception("Не удалось прочитать резервный файл статистики")
        return None


def _write_file(payload: dict[str, Any]) -> None:
    target = os.path.abspath(STATS_FILE)
    directory = os.path.dirname(target) or "."
    fd, temp_path = tempfile.mkstemp(prefix=".stats-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(payload, file, ensure_ascii=False)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temp_path, target)
    except Exception:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise


def _apply_saved(saved: dict[str, Any]) -> None:
    for key in (
        "starts",
        "clicks",
        "subscriptions",
        "admin_requests_booking",
        "admin_requests_other",
    ):
        value = saved.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            stats[key] = value

    saved_funnel = saved.get("funnel")
    if isinstance(saved_funnel, dict):
        for key in stats["funnel"]:
            value = saved_funnel.get(key)
            if key == "no_slots_30days" and value is None:
                value = saved_funnel.get("no_slots_14days")
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                stats["funnel"][key] = value

    for key in ("screen_entries", "screen_flows"):
        saved_counts = saved.get(key)
        if not isinstance(saved_counts, dict):
            continue
        stats[key] = {
            str(name): value
            for name, value in saved_counts.items()
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        }

    saved_categories = saved.get("categories")
    if isinstance(saved_categories, dict):
        stats["categories"] = {
            str(key): value
            for key, value in saved_categories.items()
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        }

    started_at = saved.get("started_at")
    if started_at:
        try:
            stats["started_at"] = datetime.datetime.fromisoformat(str(started_at))
        except (TypeError, ValueError):
            log.warning("В сохранённой статистике некорректная дата started_at")


def bump(path: str, by: int = 1) -> None:
    """Увеличивает счётчик: bump('starts') или bump('funnel.master')."""
    parts = path.split(".")
    with _STATS_LOCK:
        obj = stats
        for part in parts[:-1]:
            if part not in obj or not isinstance(obj[part], dict):
                obj[part] = {}
            obj = obj[part]
        obj[parts[-1]] = obj.get(parts[-1], 0) + by


def track_screen(user_data, name: str) -> None:
    """Считает вход на экран и переход с предыдущего экрана.

    user_data — хранилище диалога: в нём запоминается, где человек сейчас.
    Один и тот же экран подряд не считается новым входом.
    """
    if not name or name not in SCREEN_TITLES:
        return
    if not hasattr(user_data, "get"):
        return

    previous = user_data.get("funnel_screen")
    if previous == name:
        return

    user_data["funnel_screen"] = name

    with _STATS_LOCK:
        entries = stats["screen_entries"]
        entries[name] = entries.get(name, 0) + 1
        if previous in SCREEN_TITLES:
            flows = stats["screen_flows"]
            key = f"{previous}>{name}"
            flows[key] = flows.get(key, 0) + 1

    save()


def format_screen_flow() -> str:
    """Строки отчёта: где пришли, куда ушли и сколько застряло на экране."""
    entries = stats["screen_entries"]
    flows = stats["screen_flows"]

    lines: list[str] = []

    for name in REPORT_SCREENS:
        entered = entries.get(name, 0)
        if not entered:
            continue

        forward = back = menu = other = 0
        step = SCREEN_STEPS.get(name, 0)

        for key, count in flows.items():
            source, _, target = key.partition(">")
            if source != name:
                continue
            if target == "menu":
                menu += count
            elif SCREEN_STEPS.get(target, step) > step:
                forward += count
            elif SCREEN_STEPS.get(target, step) < step:
                back += count
            else:
                other += count

        stuck = max(entered - forward - back - menu - other, 0)
        lines.append(
            f"• {SCREEN_TITLES.get(name, name)}: пришли {entered} · дальше {forward}"
            f" · назад {back} · в меню {menu} · остались {stuck}"
        )

    return "\n".join(lines) if lines else "— данных пока нет"


def bump_category(code: str, by: int = 1) -> None:
    with _STATS_LOCK:
        stats["categories"][code] = stats["categories"].get(code, 0) + by


def _persist(payload: dict[str, Any]) -> None:
    """Пишет снимок в Neon; без DATABASE_URL или при ошибке — в локальный JSON."""
    try:
        conn = _connect()
        if conn is None:
            _write_file(payload)
            return

        with conn:
            conn.execute(_STATS_TABLE_SQL)
            conn.execute(
                """
                INSERT INTO mintglow_bot_stats (id, payload, updated_at)
                VALUES (1, %s, NOW())
                ON CONFLICT (id) DO UPDATE
                SET payload = EXCLUDED.payload,
                    updated_at = NOW()
                """,
                (Jsonb(payload),),
            )
    except Exception:
        log.exception("Не удалось сохранить статистику в PostgreSQL")
        try:
            _write_file(payload)
        except Exception:
            log.exception("Не удалось сохранить резервную статистику в JSON")


def flush(force: bool = False) -> bool:
    """Сбрасывает накопленные изменения. Возвращает True, если была запись."""
    global _dirty, _last_saved_at

    with _SAVE_LOCK:
        if not _dirty and not force:
            return False

        with _STATS_LOCK:
            payload = _snapshot()

        # Флаг снимаем до записи: если запись упадёт и _persist уйдёт в файл,
        # повторно гонять её на каждый следующий save() не нужно.
        _dirty = False
        _last_saved_at = time.monotonic()
        _persist(payload)

    return True


def save() -> None:
    """Отмечает статистику изменённой; запись в базу уходит в фоновый поток.

    В event loop бота только ставим флаг и будим поток-сбрасыватель: сетевой
    запрос в Neon (сотни миллисекунд, а после сна базы — больше) не должен
    задерживать ответ пользователю. Запись происходит не чаще
    SAVE_INTERVAL_SECONDS и не позже следующего тика потока.
    """
    global _dirty

    with _STATS_LOCK:
        _dirty = True

    _ensure_flusher()

    if time.monotonic() - _last_saved_at >= SAVE_INTERVAL_SECONDS:
        _FLUSH_EVENT.set()


def _ensure_flusher() -> None:
    """Поднимает единственный фоновый поток, который сбрасывает изменения."""
    global _flusher_started

    if _flusher_started:
        return

    with _FLUSHER_LOCK:
        if _flusher_started:
            return
        _flusher_started = True

    atexit.register(_flush_at_exit)
    threading.Thread(target=_flusher_loop, name="stats-flusher", daemon=True).start()


def _flusher_loop() -> None:
    while True:
        # Просыпаемся по таймеру (страховка от потери сигнала) или сразу, когда
        # save() разрешил запись после интервала.
        _FLUSH_EVENT.wait(SAVE_INTERVAL_SECONDS)
        _FLUSH_EVENT.clear()
        try:
            flush()
        except Exception:
            log.exception("Не удалось сбросить статистику из фонового потока")


def _flush_at_exit() -> None:
    try:
        flush(force=True)
    except Exception:
        log.exception("Не удалось сбросить статистику при выходе")


def load() -> None:
    """Загружает статистику из Neon и переносит старый stats.json при первом запуске."""
    try:
        conn = _connect()
        if conn is None:
            saved = _read_file()
            if saved is not None:
                _apply_saved(saved)
            return

        with conn:
            conn.execute(_STATS_TABLE_SQL)
            row = conn.execute("SELECT payload FROM mintglow_bot_stats WHERE id = 1").fetchone()

            if row is None:
                saved = _read_file()
                payload = saved if saved is not None else _snapshot()
                conn.execute(
                    """
                    INSERT INTO mintglow_bot_stats (id, payload, updated_at)
                    VALUES (1, %s, NOW())
                    ON CONFLICT (id) DO NOTHING
                    """,
                    (Jsonb(payload),),
                )
                row = conn.execute("SELECT payload FROM mintglow_bot_stats WHERE id = 1").fetchone()

        if row and isinstance(row[0], dict):
            _apply_saved(row[0])
    except Exception:
        log.exception("Не удалось загрузить статистику из PostgreSQL")
        saved = _read_file()
        if saved is not None:
            _apply_saved(saved)


def reset() -> None:
    with _STATS_LOCK:
        stats["starts"] = 0
        stats["clicks"] = 0
        for key in stats["funnel"]:
            stats["funnel"][key] = 0
        stats["screen_entries"] = {}
        stats["screen_flows"] = {}
        stats["categories"] = {}
        stats["admin_requests_booking"] = 0
        stats["admin_requests_other"] = 0
        stats["subscriptions"] = 0
        stats["started_at"] = datetime.datetime.now(MSK)
    save()


# Автозагрузка при импорте.
load()
