from __future__ import annotations

import hashlib
import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from typing import Any

from psycopg.types.json import Jsonb

from db import connection

_schema_lock = threading.Lock()
_schema_ready = False


_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS booking_attempts (
    attempt_id TEXT PRIMARY KEY,
    user_id BIGINT,
    phone_hash TEXT NOT NULL,
    payload JSONB NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN ('processing', 'confirmed', 'uncertain')),
    results JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ
);

ALTER TABLE booking_attempts
    ALTER COLUMN user_id DROP NOT NULL;

ALTER TABLE booking_attempts
    ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'telegram';

-- Когда администратору напомнили о непроверенной заявке. Повтор не нужен:
-- напоминание должно уходить один раз, а не каждую минуту.
ALTER TABLE booking_attempts
    ADD COLUMN IF NOT EXISTS escalated_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_booking_attempts_escalation
    ON booking_attempts (finished_at)
    WHERE status = 'uncertain' AND escalated_at IS NULL;

CREATE TABLE IF NOT EXISTS booking_slot_locks (
    id BIGSERIAL PRIMARY KEY,
    attempt_id TEXT NOT NULL
        REFERENCES booking_attempts(attempt_id),
    master_id TEXT NOT NULL,
    booking_date DATE NOT NULL,
    start_minute INTEGER NOT NULL,
    end_minute INTEGER NOT NULL,
    status TEXT NOT NULL
        CHECK (status IN ('processing', 'confirmed', 'uncertain')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    record_id TEXT,
    record_date DATE,
    missing_since TIMESTAMPTZ,
    CHECK (start_minute >= 0),
    CHECK (end_minute <= 1440),
    CHECK (start_minute < end_minute)
);

CREATE INDEX IF NOT EXISTS idx_booking_slot_locks_lookup
    ON booking_slot_locks (master_id, booking_date, status);

ALTER TABLE booking_slot_locks
    ADD COLUMN IF NOT EXISTS record_id TEXT;

ALTER TABLE booking_slot_locks
    ADD COLUMN IF NOT EXISTS record_date DATE;

ALTER TABLE booking_slot_locks
    ADD COLUMN IF NOT EXISTS missing_since TIMESTAMPTZ;

-- Успешные элементы частично выполненных заявок тоже считаются подтверждёнными.
UPDATE booking_slot_locks AS lock_row
SET record_id = COALESCE(lock_row.record_id, result.item->>'record_id'),
    record_date = (result.item->>'date')::date,
    status = 'confirmed'
FROM booking_attempts AS attempt
CROSS JOIN LATERAL jsonb_array_elements(attempt.results) AS result(item)
WHERE lock_row.attempt_id = attempt.attempt_id
  AND lock_row.status IN ('confirmed', 'uncertain')
  AND (lock_row.record_id IS NULL OR lock_row.record_date IS NULL)
  AND COALESCE((result.item->>'success')::boolean, FALSE)
  AND NULLIF(result.item->>'record_id', '') IS NOT NULL
  AND lock_row.master_id = result.item->>'master_id'
  AND (
      (
          lock_row.booking_date = (result.item->>'date')::date
          AND lock_row.start_minute =
              split_part(result.item->>'time', ':', 1)::integer * 60
              + split_part(result.item->>'time', ':', 2)::integer
      )
      OR (
          lock_row.booking_date = (result.item->>'date')::date + 1
          AND lock_row.start_minute = 0
      )
  );
"""


class SlotConflictError(RuntimeError):
    """Выбранное время уже занято или заблокировано другой заявкой."""


class InvalidBookingDurationError(ValueError):
    """Не удалось получить точную допустимую длительность услуги."""


def _connect():
    if not (os.getenv("DATABASE_URL") or "").strip():
        raise RuntimeError("Не задан DATABASE_URL. Бронирование остановлено для безопасности.")

    return connection()


def init_db() -> None:
    """Создаёт и обновляет таблицы защитного журнала."""
    global _schema_ready

    if _schema_ready:
        return

    with _schema_lock:
        if _schema_ready:
            return

        with _connect() as conn:
            conn.execute(_SCHEMA_SQL)

        _schema_ready = True


@contextmanager
def lock_client_phone(phone: str) -> Iterator[None]:
    """
    Распределённая блокировка создания карточки DiKidi по номеру телефона.

    Блокировка действует только в пределах транзакции Neon.
    Исходный номер не сохраняется в базе и не попадает в журнал.
    """
    digits = "".join(char for char in str(phone or "") if char.isdigit())

    if len(digits) == 10:
        digits = "7" + digits
    elif len(digits) == 11 and digits.startswith("8"):
        digits = "7" + digits[1:]

    if len(digits) != 11 or not digits.startswith("7"):
        raise ValueError(
            "Невозможно безопасно заблокировать создание карточки: некорректный номер телефона."
        )

    lock_name = f"mintglow:dikidi-client:{digits}"

    # Если Neon недоступен, блокировка не обходится.
    init_db()

    with _connect() as conn:
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (lock_name,),
        )
        yield


def _build_lock_entries(
    bookings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    Готовит интервалы блокировки.

    Для каждой записи обязательна точная длительность в минутах.
    Если длительность отсутствует или некорректна, заявка отклоняется.
    """
    entries = []

    for item in bookings:
        master_id = str(item["master_id"])
        booking_day = date.fromisoformat(str(item["date"]))
        booking_time = datetime.strptime(str(item["time"]), "%H:%M").time()

        start_minute = booking_time.hour * 60 + booking_time.minute
        duration = item.get("duration_minutes")

        if (
            isinstance(duration, int)
            and not isinstance(duration, bool)
            and duration > 0
            and duration <= 1440
        ):
            end_minute = start_minute + duration

            if end_minute <= 1440:
                entries.append(
                    {
                        "master_id": master_id,
                        "booking_date": booking_day,
                        "start_minute": start_minute,
                        "end_minute": end_minute,
                    }
                )
            else:
                entries.append(
                    {
                        "master_id": master_id,
                        "booking_date": booking_day,
                        "start_minute": start_minute,
                        "end_minute": 1440,
                    }
                )
                entries.append(
                    {
                        "master_id": master_id,
                        "booking_date": booking_day + timedelta(days=1),
                        "start_minute": 0,
                        "end_minute": end_minute - 1440,
                    }
                )
        else:
            raise InvalidBookingDurationError(
                f"Не задана точная длительность услуги для мастера {master_id}. "
                "Автоматическая запись остановлена."
            )

    return entries


def _check_internal_overlaps(entries: list[dict[str, Any]]) -> None:
    """Не разрешает пересекающиеся интервалы внутри одной заявки."""
    for index, first in enumerate(entries):
        for second in entries[index + 1 :]:
            same_master = first["master_id"] == second["master_id"]
            same_day = first["booking_date"] == second["booking_date"]

            overlaps = (
                first["start_minute"] < second["end_minute"]
                and first["end_minute"] > second["start_minute"]
            )

            if same_master and same_day and overlaps:
                raise SlotConflictError("В одной заявке обнаружены пересекающиеся интервалы.")


def get_active_locks(
    master_id: str,
    booking_day: str,
) -> list[dict[str, int]]:
    """
    Возвращает активные интервалы блокировки мастера на указанную дату.

    Функция только читает Neon и не изменяет заявки или блокировки.
    Время возвращается в минутах от начала суток.
    """
    master_id = str(master_id).strip()
    if not master_id:
        raise ValueError("Не задан ID мастера")

    booking_date = date.fromisoformat(str(booking_day))

    init_db()

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT start_minute, end_minute
            FROM booking_slot_locks
            WHERE master_id = %s
              AND booking_date = %s
              AND status IN ('processing', 'confirmed', 'uncertain')
            ORDER BY start_minute
            """,
            (master_id, booking_date),
        ).fetchall()

    return [
        {
            "start_minute": int(row[0]),
            "end_minute": int(row[1]),
        }
        for row in rows
    ]


def create_attempt(
    attempt_id: str,
    user_id: int | None,
    bookings: list[dict[str, Any]],
    phone: str,
    source: str = "telegram",
) -> bool:
    """
    Атомарно регистрирует заявку и блокирует все её интервалы.
    """
    if not attempt_id:
        raise ValueError("Не задан идентификатор операции")

    if source not in {"telegram", "website"}:
        raise ValueError("Недопустимый источник записи")

    if not bookings:
        raise ValueError("В заявке нет записей")

    payload = {
        "bookings": [
            {
                "master_id": str(item["master_id"]),
                "service_ids": sorted(str(x) for x in item["service_ids"]),
                "date": str(item["date"]),
                "time": str(item["time"]),
                "duration_minutes": item.get("duration_minutes"),
            }
            for item in bookings
        ]
    }

    lock_entries = _build_lock_entries(bookings)
    _check_internal_overlaps(lock_entries)

    phone_hash = hashlib.sha256(str(phone or "").encode("utf-8")).hexdigest()

    init_db()

    with _connect() as conn:
        inserted = conn.execute(
            """
            INSERT INTO booking_attempts
                (attempt_id, user_id, phone_hash, payload, status, source)
            VALUES (%s, %s, %s, %s, 'processing', %s)
            ON CONFLICT (attempt_id) DO NOTHING
            RETURNING attempt_id
            """,
            (
                attempt_id,
                int(user_id) if user_id is not None else None,
                phone_hash,
                Jsonb(payload),
                source,
            ),
        ).fetchone()

        if inserted is None:
            return False

        lock_keys = sorted({(entry["master_id"], entry["booking_date"]) for entry in lock_entries})

        for master_id, booking_day in lock_keys:
            lock_name = f"{master_id}:{booking_day.isoformat()}"
            conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                (lock_name,),
            )

        for entry in lock_entries:
            conflict = conn.execute(
                """
                SELECT attempt_id
                FROM booking_slot_locks
                WHERE master_id = %s
                  AND booking_date = %s
                  AND status IN ('processing', 'confirmed', 'uncertain')
                  AND attempt_id <> %s
                  AND start_minute < %s
                  AND end_minute > %s
                LIMIT 1
                """,
                (
                    entry["master_id"],
                    entry["booking_date"],
                    attempt_id,
                    entry["end_minute"],
                    entry["start_minute"],
                ),
            ).fetchone()

            if conflict is not None:
                raise SlotConflictError("Это время уже заблокировано другой заявкой.")

        with conn.cursor() as cursor:
            cursor.executemany(
                """
                INSERT INTO booking_slot_locks
                    (attempt_id, master_id, booking_date,
                     start_minute, end_minute, status)
                VALUES (%s, %s, %s, %s, %s, 'processing')
                """,
                [
                    (
                        attempt_id,
                        entry["master_id"],
                        entry["booking_date"],
                        entry["start_minute"],
                        entry["end_minute"],
                    )
                    for entry in lock_entries
                ],
            )

    return True


def finish_attempt(
    attempt_id: str,
    status: str,
    results: list[dict[str, Any]],
) -> None:
    """Обновляет статус заявки и всех её блокировок."""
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
            raise RuntimeError("Попытка не найдена или уже завершена; статус не изменён")

        conn.execute(
            """
            UPDATE booking_slot_locks
            SET status = %s
            WHERE attempt_id = %s
              AND status = 'processing'
            """,
            (status, attempt_id),
        )

        # Даже если вся заявка частично неуспешна, успешные записи
        # получают отдельный статус confirmed и могут проверяться в DiKidi.
        for item in results:
            if not item.get("success") or not item.get("record_id"):
                continue

            booking_day = date.fromisoformat(str(item["date"]))
            booking_time = datetime.strptime(str(item["time"])[:5], "%H:%M").time()
            start_minute = booking_time.hour * 60 + booking_time.minute

            conn.execute(
                """
                UPDATE booking_slot_locks
                SET record_id = %s,
                    record_date = %s,
                    missing_since = NULL,
                    status = 'confirmed'
                WHERE attempt_id = %s
                  AND master_id = %s
                  AND (
                      (booking_date = %s AND start_minute = %s)
                      OR (booking_date = %s + 1 AND start_minute = 0)
                  )
                  AND status IN ('confirmed', 'uncertain')
                """,
                (
                    str(item["record_id"]),
                    booking_day,
                    attempt_id,
                    str(item["master_id"]),
                    booking_day,
                    start_minute,
                    booking_day,
                ),
            )

        # Отказ DiKidi до сохранения означает, что записи в журнале
        # точно нет. Блокировка снимается сразу, а не по TTL, иначе
        # свободный слот остаётся скрытым от клиентов часами.
        for item in results:
            if item.get("success") or not item.get("rejected"):
                continue

            booking_day = date.fromisoformat(str(item["date"]))
            booking_time = datetime.strptime(str(item["time"])[:5], "%H:%M").time()
            start_minute = booking_time.hour * 60 + booking_time.minute

            conn.execute(
                """
                DELETE FROM booking_slot_locks
                WHERE attempt_id = %s
                  AND master_id = %s
                  AND (
                      (booking_date = %s AND start_minute = %s)
                      OR (booking_date = %s + 1 AND start_minute = 0)
                  )
                  AND status IN ('processing', 'uncertain')
                """,
                (
                    attempt_id,
                    str(item["master_id"]),
                    booking_day,
                    start_minute,
                    booking_day,
                ),
            )


def get_escalation_candidates(
    min_age_minutes: int = 60,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """Заявки, которые остались «требует проверки» и о них ещё не напоминали."""
    if (
        not isinstance(min_age_minutes, int)
        or isinstance(min_age_minutes, bool)
        or min_age_minutes < 0
    ):
        raise ValueError("Некорректный возраст заявки для напоминания")

    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 500:
        raise ValueError("Некорректный лимит напоминаний")

    init_db()

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT attempt_id, user_id, payload, results, finished_at
            FROM booking_attempts
            WHERE status = 'uncertain'
              AND finished_at IS NOT NULL
              AND finished_at <= NOW() - make_interval(mins => %s)
              AND escalated_at IS NULL
            ORDER BY finished_at
            LIMIT %s
            """,
            (min_age_minutes, limit),
        ).fetchall()

    return [
        {
            "attempt_id": str(row[0]),
            "user_id": int(row[1]) if row[1] is not None else None,
            "payload": row[2] if isinstance(row[2], dict) else {},
            "results": row[3] if isinstance(row[3], list) else [],
            "finished_at": row[4],
        }
        for row in rows
    ]


def mark_escalated(attempt_ids: list[str]) -> int:
    """Помечает, что о заявках администратору напомнили."""
    ids = [str(x) for x in attempt_ids if str(x).strip()]

    if not ids:
        return 0

    init_db()

    with _connect() as conn:
        rows = conn.execute(
            """
            UPDATE booking_attempts
            SET escalated_at = NOW()
            WHERE attempt_id = ANY(%s)
              AND escalated_at IS NULL
            RETURNING attempt_id
            """,
            (ids,),
        ).fetchall()

    return len(rows)


def get_reconciliation_candidates(limit: int = 500) -> list[dict[str, Any]]:
    """Возвращает подтверждённые блокировки с известным ID записи DiKidi."""
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 5000:
        raise ValueError("Некорректный лимит проверки записей")

    init_db()

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, attempt_id, record_id, master_id, record_date
            FROM booking_slot_locks
            WHERE status = 'confirmed'
              AND record_id IS NOT NULL
              AND record_date >= CURRENT_DATE
            ORDER BY booking_date, id
            LIMIT %s
            """,
            (limit,),
        ).fetchall()

    return [
        {
            "lock_id": int(row[0]),
            "attempt_id": str(row[1]),
            "record_id": str(row[2]),
            "master_id": str(row[3]),
            "record_date": row[4],
        }
        for row in rows
    ]


def get_uncertain_lock_candidates(
    min_age_minutes: int = 10,
    limit: int = 500,
) -> list[dict[str, Any]]:
    """Возвращает блокировки, которые DiKidi не подтвердил и не опроверг."""
    if (
        not isinstance(min_age_minutes, int)
        or isinstance(min_age_minutes, bool)
        or min_age_minutes < 0
    ):
        raise ValueError("Некорректный возраст проверки блокировок")

    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 5000:
        raise ValueError("Некорректный лимит проверки блокировок")

    init_db()

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, attempt_id, master_id, booking_date, start_minute
            FROM booking_slot_locks
            WHERE status = 'uncertain'
              AND booking_date >= CURRENT_DATE
              AND created_at <= NOW() - make_interval(mins => %s)
            ORDER BY booking_date, id
            LIMIT %s
            """,
            (min_age_minutes, limit),
        ).fetchall()

    return [
        {
            "lock_id": int(row[0]),
            "attempt_id": str(row[1]),
            "master_id": str(row[2]),
            "booking_date": row[3],
            "start_minute": int(row[4]),
        }
        for row in rows
    ]


def confirm_uncertain_lock(
    lock_id: int,
    attempt_id: str,
    record_id: str,
    record_date: date,
) -> bool:
    """
    Привязывает найденную в журнале запись к неподтверждённой блокировке.

    Блокировка за полночь относится к той же брони, поэтому подтверждается
    вместе с основной — так же, как это делает finish_attempt.
    """
    if not str(record_id).strip():
        raise ValueError("Пустой идентификатор записи DiKidi")

    init_db()

    with _connect() as conn:
        row = conn.execute(
            """
            UPDATE booking_slot_locks
            SET status = 'confirmed',
                record_id = %s,
                record_date = %s,
                missing_since = NULL
            WHERE id = %s
              AND status = 'uncertain'
            RETURNING id
            """,
            (str(record_id), record_date, lock_id),
        ).fetchone()

        if row is None:
            return False

        conn.execute(
            """
            UPDATE booking_slot_locks
            SET status = 'confirmed',
                record_id = %s,
                record_date = %s,
                missing_since = NULL
            WHERE attempt_id = %s
              AND status = 'uncertain'
              AND start_minute = 0
              AND booking_date = %s::date + 1
            """,
            (str(record_id), record_date, attempt_id, record_date),
        )

    return True


def release_uncertain_locks(attempt_id: str) -> int:
    """Снимает блокировки заявки, которой в журнале DiKidi точно нет.

    Итог уже известен: записи нет. Напоминать администратору не о чем,
    поэтому заявка сразу помечается разобранной.
    """
    init_db()

    with _connect() as conn:
        rows = conn.execute(
            """
            DELETE FROM booking_slot_locks
            WHERE attempt_id = %s
              AND status = 'uncertain'
            RETURNING id
            """,
            (attempt_id,),
        ).fetchall()

        conn.execute(
            """
            UPDATE booking_attempts
            SET escalated_at = COALESCE(escalated_at, NOW())
            WHERE attempt_id = %s
            """,
            (attempt_id,),
        )

    return len(rows)


def update_record_presence(
    lock_id: int,
    record_id: str,
    *,
    present: bool,
) -> str:
    """Снимает блокировку только после пяти минут подтверждённого отсутствия записи."""
    init_db()

    with _connect() as conn:
        if present:
            conn.execute(
                """
                UPDATE booking_slot_locks
                SET missing_since = NULL
                WHERE id = %s
                  AND record_id = %s
                  AND status = 'confirmed'
                """,
                (lock_id, str(record_id)),
            )
            return "present"

        row = conn.execute(
            """
            UPDATE booking_slot_locks
            SET missing_since = COALESCE(missing_since, NOW())
            WHERE id = %s
              AND record_id = %s
              AND status = 'confirmed'
            RETURNING missing_since <= NOW() - INTERVAL '5 minutes'
            """,
            (lock_id, str(record_id)),
        ).fetchone()

        if row is None:
            return "not_found"

        if not row[0]:
            return "waiting"

        deleted = conn.execute(
            """
            DELETE FROM booking_slot_locks
            WHERE id = %s
              AND record_id = %s
              AND status = 'confirmed'
              AND missing_since <= NOW() - INTERVAL '5 minutes'
            RETURNING id
            """,
            (lock_id, str(record_id)),
        ).fetchone()

        return "released" if deleted is not None else "not_found"


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    """Читает целое из окружения, возвращая безопасное значение по умолчанию."""
    raw = os.getenv(name, "").strip()

    if not raw:
        return default

    try:
        value = int(raw)
    except ValueError:
        return default

    return value if value >= minimum else default


def release_stale_locks() -> dict[str, int]:
    """
    Снимает блокировки, которые не подтвердились за отведённое время.

    processing — бронь зависла в работе (например, процесс упал);
    uncertain — запись не подтвердилась журналом DiKidi.
    """
    processing_ttl = _env_int("BOOKING_PROCESSING_TTL_MINUTES", 15)
    uncertain_ttl = _env_int("BOOKING_LOCK_TTL_MINUTES", 20)

    init_db()

    with _connect() as conn:
        rows = conn.execute(
            """
            DELETE FROM booking_slot_locks
            WHERE (
                    status = 'processing'
                    AND created_at < NOW() - make_interval(mins => %s)
                )
               OR (
                    status = 'uncertain'
                    AND created_at < NOW() - make_interval(mins => %s)
                )
            RETURNING attempt_id
            """,
            (processing_ttl, uncertain_ttl),
        ).fetchall()

        attempt_ids = sorted({str(row[0]) for row in rows})

        if attempt_ids:
            conn.execute(
                """
                UPDATE booking_attempts
                SET status = 'uncertain',
                    finished_at = COALESCE(finished_at, NOW())
                WHERE attempt_id = ANY(%s)
                  AND status = 'processing'
                """,
                (attempt_ids,),
            )

    return {"released": len(rows), "attempts": len(attempt_ids)}
