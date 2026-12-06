# stats_store.py
"""Единое хранилище статистики Telegram-бота.

На Render статистика хранится в PostgreSQL (Neon), поэтому не теряется
при перезапуске или новом развёртывании. Локальный JSON остаётся резервом
для разработки без DATABASE_URL и источником однократной миграции.
"""

from __future__ import annotations

import copy
import datetime
import json
import logging
import os
import tempfile
import threading
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

MSK = datetime.timezone(datetime.timedelta(hours=3))
STATS_FILE = os.getenv("STATS_FILE", "stats.json")
_STATS_LOCK = threading.RLock()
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
        "no_slots_30days": 0,
        "4hands_used": 0,
        "4hands_completed": 0,
    },
    "categories": {},
    "admin_requests_booking": 0,
    "admin_requests_other": 0,
    "subscriptions": 0,
    "started_at": datetime.datetime.now(MSK),
}


def _connect():
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        return None
    return psycopg.connect(
        database_url,
        connect_timeout=10,
        prepare_threshold=None,
    )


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


def bump_category(code: str, by: int = 1) -> None:
    with _STATS_LOCK:
        stats["categories"][code] = stats["categories"].get(code, 0) + by


def save() -> None:
    """Сохраняет статистику в Neon; без DATABASE_URL использует локальный JSON."""
    with _STATS_LOCK:
        payload = _snapshot()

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
            row = conn.execute(
                "SELECT payload FROM mintglow_bot_stats WHERE id = 1"
            ).fetchone()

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
                row = conn.execute(
                    "SELECT payload FROM mintglow_bot_stats WHERE id = 1"
                ).fetchone()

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
        stats["categories"] = {}
        stats["admin_requests_booking"] = 0
        stats["admin_requests_other"] = 0
        stats["subscriptions"] = 0
        stats["started_at"] = datetime.datetime.now(MSK)
    save()


# Автозагрузка при импорте.
load()
