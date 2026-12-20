"""Соединение с базой.

По умолчанию бот работает с SQLite: файл `bot.db` рядом с ботом, ничего
поднимать не нужно. Если задан DATABASE_URL, используется PostgreSQL — код
тот же, меняется только база.

Все запросы пишутся в одном стиле: параметры через %s, даты и время
передаются объектами Python. Для SQLite прослойка подставляет `?` и приводит
значения к тексту, для PostgreSQL всё уходит как есть.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Any

log = logging.getLogger(__name__)

POOL_MIN_SIZE = 1
POOL_MAX_SIZE = 5
POOL_TIMEOUT_SECONDS = 10

_SQLITE_LOCK = threading.RLock()
_LOCAL = threading.local()
_SQLITE_CONN: sqlite3.Connection | None = None
_SQLITE_PATH: str | None = None

_POOL_LOCK = threading.Lock()
_POOL: Any = None

# Формат времени одинаковый у всех записей, чтобы сравнения в SQLite
# («меньше — значит раньше») работали как обычное сравнение строк.
_TS_FORMAT = "%Y-%m-%d %H:%M:%S.%f+00:00"


def database_url() -> str | None:
    """Возвращает DATABASE_URL или None, если переменная не задана."""
    url = (os.getenv("DATABASE_URL") or "").strip()
    return url or None


def is_postgres() -> bool:
    return database_url() is not None


def is_sqlite() -> bool:
    return not is_postgres()


def sqlite_path() -> str:
    """Путь к файлу SQLite. По умолчанию bot.db рядом с ботом."""
    return (os.getenv("SQLITE_PATH") or "").strip() or "bot.db"


def now() -> datetime:
    """Текущее время в UTC — единственное, что пишем в базу."""
    return datetime.now(UTC)


def today() -> date:
    return now().date()


def json_param(value: Any) -> Any:
    """Словарь или список для JSON-колонки в том виде, который ждёт база."""
    if is_postgres():
        from psycopg.types.json import Jsonb

        return Jsonb(value)
    return json.dumps(value, ensure_ascii=False, default=str)


def json_load(value: Any) -> Any:
    """Читает JSON-колонку: PostgreSQL отдаёт объект, SQLite — строку."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def parse_day(value: Any) -> Any:
    """Дата из базы: PostgreSQL отдаёт date, SQLite — строку."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return value
    return value


def parse_ts(value: Any) -> datetime | None:
    """Момент времени из базы: PostgreSQL отдаёт datetime, SQLite — строку."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            return datetime.strptime(value, _TS_FORMAT).replace(tzinfo=UTC)
        except ValueError:
            pass
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return None
        return moment if moment.tzinfo is not None else moment.replace(tzinfo=UTC)
    return None


def _qmark(sql: str) -> str:
    return sql.replace("%s", "?")


def _adapt(value: Any) -> Any:
    """Приводит параметр к типу, который понимает SQLite."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, datetime):
        moment = value.astimezone(UTC) if value.tzinfo is not None else value
        return moment.strftime(_TS_FORMAT)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict | list):
        return json.dumps(value, ensure_ascii=False, default=str)
    return value


class Connection:
    """Одинаковый интерфейс для обеих баз: execute(sql, params) → курсор."""

    __slots__ = ("_raw", "_sqlite")

    def __init__(self, raw: Any, *, sqlite: bool):
        self._raw = raw
        self._sqlite = sqlite

    def execute(self, sql: str, params: Any = ()) -> Any:
        if self._sqlite:
            adapted = tuple(_adapt(value) for value in params)
            return self._raw.execute(_qmark(sql), adapted)
        return self._raw.execute(sql, params)

    def close(self) -> None:
        self._raw.close()


def _sqlite_connection() -> sqlite3.Connection:
    global _SQLITE_CONN, _SQLITE_PATH

    path = sqlite_path()

    if _SQLITE_CONN is not None and _SQLITE_PATH == path:
        return _SQLITE_CONN

    if _SQLITE_CONN is not None:
        _SQLITE_CONN.close()
        _SQLITE_CONN = None

    connection = sqlite3.connect(
        path,
        timeout=10.0,
        check_same_thread=False,
        isolation_level=None,
    )
    # WAL: читатели не ждут писателя, запись не блокирует остальных.
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    connection.execute("PRAGMA busy_timeout=10000")
    connection.execute("PRAGMA foreign_keys=ON")

    _SQLITE_CONN = connection
    _SQLITE_PATH = path
    log.info("База: SQLite, файл %s", path)

    return connection


def _postgres_pool() -> Any:
    global _POOL

    url = database_url()
    if url is None:
        raise RuntimeError("Не задан DATABASE_URL.")

    with _POOL_LOCK:
        if _POOL is None or _POOL.closed:
            from psycopg_pool import ConnectionPool

            _POOL = ConnectionPool(
                url,
                min_size=POOL_MIN_SIZE,
                max_size=POOL_MAX_SIZE,
                timeout=POOL_TIMEOUT_SECONDS,
                open=True,
                kwargs={
                    "connect_timeout": 10,
                    "prepare_threshold": None,
                },
            )

        return _POOL


@contextmanager
def connection() -> Iterator[Connection]:
    """Выдаёт соединение и завершает транзакцию: коммит или откат.

    В SQLite соединение одно на процесс, и транзакции сериализуются
    блокировкой — это заменяет распределённые блокировки PostgreSQL.
    """
    if is_postgres():
        with _postgres_pool().connection() as raw:
            yield Connection(raw, sqlite=False)
        return

    with _SQLITE_LOCK:
        raw = _sqlite_connection()
        depth = getattr(_LOCAL, "depth", 0)

        if depth == 0:
            # Транзакция на запись сразу: проверка пересечений и вставка
            # блокировок должны быть одной операцией, в том числе между
            # процессами (бот и веб-сервис сайта).
            raw.execute("BEGIN IMMEDIATE")

        _LOCAL.depth = depth + 1

        try:
            yield Connection(raw, sqlite=True)
        except BaseException:
            if depth == 0:
                raw.rollback()
            raise
        else:
            if depth == 0:
                raw.commit()
        finally:
            _LOCAL.depth = depth


def ping() -> None:
    """Проверяет, что база отвечает. Бросает исключение при ошибке."""
    with connection() as conn:
        conn.execute("SELECT 1")


def close() -> None:
    """Закрывает соединения при остановке приложения."""
    global _SQLITE_CONN, _POOL

    with _SQLITE_LOCK:
        if _SQLITE_CONN is not None:
            try:
                _SQLITE_CONN.close()
            except Exception:
                log.exception("Не удалось закрыть SQLite")
            _SQLITE_CONN = None

    if _POOL is not None:
        try:
            _POOL.close()
        except Exception:
            log.exception("Не удалось закрыть пул PostgreSQL")
        _POOL = None
