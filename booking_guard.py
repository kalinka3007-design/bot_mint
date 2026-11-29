from __future__ import annotations

import hashlib
import os
import threading
from typing import Any

import psycopg
from psycopg.types.json import Jsonb


_schema_lock = threading.Lock()
_schema_ready = False

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS booking_attempts (
    attempt_id TEXT PRIMARY KEY,
    user_id BIGINT NOT NULL,
    phone_hash TEXT NOT NULL,
    payload JSONB NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN ('processing', 'confirmed', 'uncertain')),
    results JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ
);
"""


def _connect():
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "Не задан DATABASE_URL. Бронирование остановлено для безопасности."
        )

    # Отключаем подготовленные запросы для совместимости с Neon Pooler.
    return psycopg.connect(
        database_url,
        connect_timeout=10,
        prepare_threshold=None,
    )


def init_db() -> None:
    """Создаёт таблицу журнала, если её ещё нет."""
    global _schema_ready

    if _schema_ready:
        return

    with _schema_lock:
        if _schema_ready:
            return

        with _connect() as conn:
            conn.execute(_SCHEMA_SQL)

        _schema_ready = True


def create_attempt(
    attempt_id: str,
    user_id: int,
    bookings: list[dict[str, Any]],
    phone: str,
) -> bool:
    """
    Атомарно регистрирует операцию.
    True — операция новая; False — такой идентификатор уже существует.
    """
    if not attempt_id:
        raise ValueError("Не задан идентификатор операции")

    payload = {
        "bookings": [
            {
                "master_id": str(item["master_id"]),
                "service_ids": sorted(str(x) for x in item["service_ids"]),
                "date": str(item["date"]),
                "time": str(item["time"]),
            }
            for item in bookings
        ]
    }

    phone_hash = hashlib.sha256(phone.encode("utf-8")).hexdigest()

    init_db()

    with _connect() as conn:
        row = conn.execute(
            """
            INSERT INTO booking_attempts
                (attempt_id, user_id, phone_hash, payload, status)
            VALUES (%s, %s, %s, %s, 'processing')
            ON CONFLICT (attempt_id) DO NOTHING
            RETURNING attempt_id
            """,
            (attempt_id, int(user_id), phone_hash, Jsonb(payload)),
        ).fetchone()

    return row is not None


def finish_attempt(
    attempt_id: str,
    status: str,
    results: list[dict[str, Any]],
) -> None:
    """Завершает операцию. Повторное изменение статуса запрещено."""
    if status not in {"confirmed", "uncertain"}:
        raise ValueError("Недопустимый статус попытки")

    init_db()

    with _connect() as conn:
        row = conn.execute(
            """
            UPDATE booking_attempts
            SET status = %s,
                results = %s,
                finished_at = NOW()
            WHERE attempt_id = %s
              AND status = 'processing'
            RETURNING attempt_id
            """,
            (status, Jsonb(results), attempt_id),
        ).fetchone()

    if row is None:
        raise RuntimeError(
            "Попытка не найдена или уже завершена; статус не изменён"
        )


def get_attempt(attempt_id: str) -> dict[str, Any] | None:
    """Возвращает сохранённую операцию без раскрытия исходного телефона."""
    init_db()

    with _connect() as conn:
        row = conn.execute(
            """
            SELECT attempt_id, user_id, phone_hash, payload,
                   status, results, created_at, finished_at
            FROM booking_attempts
            WHERE attempt_id = %s
            """,
            (attempt_id,),
        ).fetchone()

        if row is None:
            return None

        columns = (
            "attempt_id",
            "user_id",
            "phone_hash",
            "payload",
            "status",
            "results",
            "created_at",
            "finished_at",
        )
        return dict(zip(columns, row))
