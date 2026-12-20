"""Отдельное хранилище статистики заявок с сайта."""

from __future__ import annotations

import datetime
import threading
from collections import Counter
from typing import Any

from content import STUDIO_NAME
from db import connection, is_postgres, json_param, now

MSK = datetime.timezone(datetime.timedelta(hours=3))

ALLOWED_EVENTS = {
    "page_view",
    "service_view",
    "master_select",
    "slots_view",
    "booking_start",
    "booking_confirmed",
    "booking_error",
}

_schema_lock = threading.Lock()
_schema_ready = False

# SQLite: тот же набор полей, JSON и время — текст в общем формате.
_SCHEMA_SQL_SQLITE = (
    """
    CREATE TABLE IF NOT EXISTS website_stats_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        event_type TEXT NOT NULL,
        session_id TEXT,
        service_id TEXT,
        service_name TEXT,
        master_id TEXT,
        master_name TEXT,
        details TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_website_stats_created_at
        ON website_stats_events (created_at)
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_website_stats_event_type_created
        ON website_stats_events (event_type, created_at)
    """,
)


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS website_stats_events (
    id BIGSERIAL PRIMARY KEY,
    event_type TEXT NOT NULL,
    session_id TEXT,
    service_id TEXT,
    service_name TEXT,
    master_id TEXT,
    master_name TEXT,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_website_stats_created_at
    ON website_stats_events (created_at);

CREATE INDEX IF NOT EXISTS idx_website_stats_event_type_created
    ON website_stats_events (event_type, created_at);
"""


def _connect():
    return connection()


def init_db() -> None:
    """Создаёт отдельную таблицу статистики сайта."""
    global _schema_ready

    if _schema_ready:
        return

    with _schema_lock:
        if _schema_ready:
            return

        with _connect() as conn:
            if is_postgres():
                conn.execute(_SCHEMA_SQL)
            else:
                for statement in _SCHEMA_SQL_SQLITE:
                    conn.execute(statement)

        _schema_ready = True


def _clean(value: Any, max_length: int = 200) -> str | None:
    if value is None:
        return None

    result = str(value).strip()
    if not result:
        return None

    return result[:max_length]


def record_event(
    event_type: str,
    *,
    session_id: str | None = None,
    service_id: str | None = None,
    service_name: str | None = None,
    master_id: str | None = None,
    master_name: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Сохраняет одно событие сайта. Телефоны и имена клиентов не передаются."""
    if event_type not in ALLOWED_EVENTS:
        raise ValueError("Неизвестный тип события сайта")

    if details is not None and not isinstance(details, dict):
        raise ValueError("details должен быть словарём")

    init_db()

    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO website_stats_events (
                event_type,
                session_id,
                service_id,
                service_name,
                master_id,
                master_name,
                details,
                created_at
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                event_type,
                _clean(session_id, 64),
                _clean(service_id, 64),
                _clean(service_name),
                _clean(master_id, 64),
                _clean(master_name),
                json_param(details or {}),
                now(),
            ),
        )


def get_daily_stats(day: datetime.date | None = None) -> dict[str, Any]:
    """Возвращает события за календарный день по московскому времени."""
    if day is None:
        day = datetime.datetime.now(MSK).date()

    start = datetime.datetime.combine(day, datetime.time.min, tzinfo=MSK)
    end = start + datetime.timedelta(days=1)

    init_db()

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT event_type, COUNT(*)
            FROM website_stats_events
            WHERE created_at >= %s AND created_at < %s
            GROUP BY event_type
            """,
            (start, end),
        ).fetchall()

        services = conn.execute(
            """
            SELECT service_name, COUNT(*)
            FROM website_stats_events
            WHERE created_at >= %s
              AND created_at < %s
              AND service_name IS NOT NULL
            GROUP BY service_name
            ORDER BY COUNT(*) DESC
            LIMIT 5
            """,
            (start, end),
        ).fetchall()

        masters = conn.execute(
            """
            SELECT master_name, COUNT(*)
            FROM website_stats_events
            WHERE created_at >= %s
              AND created_at < %s
              AND master_name IS NOT NULL
            GROUP BY master_name
            ORDER BY COUNT(*) DESC
            LIMIT 5
            """,
            (start, end),
        ).fetchall()

        sessions = conn.execute(
            """
            SELECT COUNT(DISTINCT session_id)
            FROM website_stats_events
            WHERE created_at >= %s
              AND created_at < %s
              AND session_id IS NOT NULL
            """,
            (start, end),
        ).fetchone()[0]

    counts = Counter(dict(rows))

    return {
        "day": day,
        "visitors": sessions,
        "page_views": counts["page_view"],
        "service_views": counts["service_view"],
        "master_selections": counts["master_select"],
        "slots_views": counts["slots_view"],
        "booking_starts": counts["booking_start"],
        "booking_confirmed": counts["booking_confirmed"],
        "booking_errors": counts["booking_error"],
        "top_services": services,
        "top_masters": masters,
    }


def build_report(day: datetime.date | None = None) -> str:
    """Формирует отдельный отчёт по сайту."""
    data = get_daily_stats(day)
    date_text = data["day"].strftime("%d.%m.%Y")

    lines = [
        f"🌐 Статистика сайта {STUDIO_NAME}",
        f"За {date_text}",
        "",
        "👥 Посещения:",
        f"• Уникальных посетителей: {data['visitors']}",
        f"• Просмотров страниц: {data['page_views']}",
        "",
        "📋 Интерес к услугам:",
        f"• Просмотров услуг: {data['service_views']}",
        f"• Выборов мастера: {data['master_selections']}",
        f"• Просмотров свободного времени: {data['slots_views']}",
        "",
        "📅 Запись:",
        f"• Начали оформление: {data['booking_starts']}",
        f"• Подтверждённых записей: {data['booking_confirmed']}",
        f"• Ошибок оформления: {data['booking_errors']}",
        "",
        "🔥 Популярные услуги:",
    ]

    if data["top_services"]:
        lines.extend(f"• {name}: {count}" for name, count in data["top_services"])
    else:
        lines.append("— нет данных —")

    lines.extend(["", "👩 Популярные мастера:"])

    if data["top_masters"]:
        lines.extend(f"• {name}: {count}" for name, count in data["top_masters"])
    else:
        lines.append("— нет данных —")

    return "\n".join(lines)
