"""Общий пул соединений PostgreSQL (Neon) для бота и API сайта."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg
from psycopg_pool import ConnectionPool

_POOL_LOCK = threading.Lock()
_POOL: ConnectionPool | None = None

POOL_MIN_SIZE = 1
POOL_MAX_SIZE = 5
POOL_TIMEOUT_SECONDS = 10


def database_url() -> str | None:
    """Возвращает DATABASE_URL или None, если переменная не задана."""
    url = (os.getenv("DATABASE_URL") or "").strip()
    return url or None


def _get_pool() -> ConnectionPool:
    global _POOL

    url = database_url()
    if url is None:
        raise RuntimeError("Не задан DATABASE_URL.")

    with _POOL_LOCK:
        if _POOL is None or _POOL.closed:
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
def connection() -> Iterator[psycopg.Connection]:
    """Выдаёт соединение из пула и возвращает его после коммита."""
    with _get_pool().connection() as conn:
        yield conn


def ping() -> None:
    """Проверяет, что база отвечает. Бросает исключение при ошибке."""
    with connection() as conn:
        conn.execute("SELECT 1")
