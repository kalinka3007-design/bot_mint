#!/usr/bin/env python3
"""Устранение структурных проблем бронирования: зависшие блокировки,
отмена резерва DiKidi, лимиты запросов и CORS из окружения."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def sub(path: str, old: str, new: str) -> None:
    file_path = ROOT / path
    text = file_path.read_text(encoding="utf-8")

    if new in text:
        print(f"  уже применено: {path}")
        return

    if old not in text:
        raise SystemExit(f"НЕ НАЙДЕНО в {path}: {old[:70]!r}")

    if text.count(old) != 1:
        raise SystemExit(f"НЕОДНОЗНАЧНО в {path}: {old[:70]!r}")

    file_path.write_text(text.replace(old, new), encoding="utf-8")
    print(f"  исправлено: {path}")


def append(path: str, addition: str, marker: str) -> None:
    file_path = ROOT / path
    text = file_path.read_text(encoding="utf-8")

    if marker in text:
        print(f"  уже применено: {path}")
        return

    file_path.write_text(text.rstrip("\n") + "\n" + addition, encoding="utf-8")
    print(f"  исправлено: {path}")


print("1/8 снятие зависших блокировок (booking_guard)")
append(
    "booking_guard.py",
    '''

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
    processing_ttl = _env_int("BOOKING_PROCESSING_TTL_MINUTES", 30)
    uncertain_ttl = _env_int("BOOKING_LOCK_TTL_MINUTES", 120)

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
''',
    "def release_stale_locks",
)

print("2/8 обёртка для бота (booking_service)")
sub(
    "booking_service.py",
    """from booking_guard import (
    SlotConflictError,
    create_attempt,
    finish_attempt,
    get_reconciliation_candidates,
    update_record_presence,
)""",
    """from booking_guard import (
    SlotConflictError,
    create_attempt,
    finish_attempt,
    get_reconciliation_candidates,
    release_stale_locks,
    update_record_presence,
)""",
)

append(
    "booking_service.py",
    '''

def release_stale_booking_locks() -> dict[str, int]:
    """Снимает зависшие блокировки, не прерывая работу бота при ошибке."""
    try:
        return release_stale_locks()
    except Exception as exc:
        log.warning("Не удалось снять зависшие блокировки (%s)", type(exc).__name__)
        return {"released": 0, "attempts": 0}
''',
    "def release_stale_booking_locks",
)

print("3/8 вызов из фонового задания (bot.py)")
sub(
    "bot.py",
    "from booking_service import close_booking_client, reconcile_deleted_bookings",
    """from booking_service import (
    close_booking_client,
    reconcile_deleted_bookings,
    release_stale_booking_locks,
)""",
)

sub(
    "bot.py",
    '''    except Exception as exc:
        log.error("Ошибка фоновой проверки удалённых записей (%s)", type(exc).__name__)
''',
    '''    except Exception as exc:
        log.error("Ошибка фоновой проверки удалённых записей (%s)", type(exc).__name__)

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

    try:
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=(
                f"⚠️ Снято зависших блокировок времени: {swept['released']}.\\n\\n"
                "Эти записи не подтвердились за отведённое время, и время "
                "снова доступно для записи. Проверьте журнал DiKidi: если "
                "запись всё-таки создалась, её нужно поправить вручную."
            ),
        )
    except Exception:
        log.exception("Не удалось отправить уведомление о снятии блокировок")
''',
)

print("4/8 отмена резерва DiKidi (direct_booking)")
sub(
    "direct_booking.py",
    """def book_one(
    client: DirectBookingClient,""",
    '''def _release_reservation(client: DirectBookingClient, record_id: str) -> None:
    """
    Снимает резервирование DiKidi, если запись ещё не сохранялась.

    Вызывать только до save_appointment: у сохранённой записи remove()
    удалит реальную бронь клиента.
    """
    remove = getattr(client.appointments, "remove", None)

    if not callable(remove):
        logger.warning("[DIKIDI_RELEASE] reservation_release_unsupported")
        return

    try:
        remove(record_id)
    except Exception as exc:
        logger.warning(
            "[DIKIDI_RELEASE] reservation_release_failed exception_type=%s",
            type(exc).__name__,
        )
        return

    logger.info("[DIKIDI_RELEASE] reservation_released")


def book_one(
    client: DirectBookingClient,''',
)

sub(
    "direct_booking.py",
    '''        # Новую карточку создаём только после успешного
        # резервирования времени, чтобы не оставлять лишних клиентов.
        if resolved_client is None:
            # Другой экземпляр бота мог создать карточку,
            # пока этот запрос резервировал время.
            # Блокируем номер в Neon и обязательно ищем повторно.
            with lock_client_phone(client_phone):
                resolved_client = _find_existing_client(
                    client,
                    client_phone,
                )

                if resolved_client is None:
                    resolved_client = _create_and_confirm_client(
                        client,
                        client_name,
                        client_phone,
                    )

        resolved_client_id = str(getattr(resolved_client, "id", "") or "").strip()

        resolved_client_name = str(getattr(resolved_client, "name", "") or "").strip()

        resolved_client_phone = str(getattr(resolved_client, "phone", "") or "").strip()

        if (
            not resolved_client_id
            or resolved_client_id == "0"
            or not resolved_client_name
            or not resolved_client_phone
        ):
            raise RuntimeError("Не удалось получить полные данные карточки клиента DiKidi.")
''',
    '''        # Новую карточку создаём только после успешного
        # резервирования времени, чтобы не оставлять лишних клиентов.
        # Любая ошибка на этом участке снимает резерв: записи в журнале
        # ещё нет, а слот иначе останется занятым навсегда.
        try:
            if resolved_client is None:
                # Другой экземпляр бота мог создать карточку,
                # пока этот запрос резервировал время.
                # Блокируем номер в Neon и обязательно ищем повторно.
                with lock_client_phone(client_phone):
                    resolved_client = _find_existing_client(
                        client,
                        client_phone,
                    )

                    if resolved_client is None:
                        resolved_client = _create_and_confirm_client(
                            client,
                            client_name,
                            client_phone,
                        )

            resolved_client_id = str(getattr(resolved_client, "id", "") or "").strip()

            resolved_client_name = str(getattr(resolved_client, "name", "") or "").strip()

            resolved_client_phone = str(getattr(resolved_client, "phone", "") or "").strip()

            if (
                not resolved_client_id
                or resolved_client_id == "0"
                or not resolved_client_name
                or not resolved_client_phone
            ):
                raise RuntimeError("Не удалось получить полные данные карточки клиента DiKidi.")

        except Exception:
            # save_appointment ещё не вызывался, поэтому удаление
            # затрагивает только резерв, а не запись клиента.
            _release_reservation(client, record_id)
            raise
''',
)

print("5/8 CORS из окружения и лимиты запросов (app.py)")
sub(
    "app.py",
    "import logging\nimport os\nimport threading\n",
    "import logging\nimport os\nimport threading\nimport time\n",
)

sub(
    "app.py",
    '''WEBSITE_BOOKING_ORIGIN = "https://taplink.cc"


def _website_booking_response(data, status=200):
    """Формирует ответ API записи с CORS только для Taplink."""
    response = jsonify(data)

    if request.headers.get("Origin") == WEBSITE_BOOKING_ORIGIN:
        response.headers["Access-Control-Allow-Origin"] = WEBSITE_BOOKING_ORIGIN
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Vary"] = "Origin"

    return response, status


def _website_booking_origin_allowed():
    return request.headers.get("Origin") == WEBSITE_BOOKING_ORIGIN
''',
    '''DEFAULT_WEBSITE_BOOKING_ORIGIN = "https://taplink.cc"

_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_HITS: dict[str, list[float]] = {}

# вид запроса: (сколько запросов, за сколько секунд)
RATE_LIMITS = {"slots": (60, 300), "submit": (12, 300)}


def _allowed_origins() -> set[str]:
    """Домены, которым разрешена запись с сайта. Задаются через окружение."""
    raw = os.getenv("WEBSITE_BOOKING_ORIGIN", "").strip()

    if not raw:
        return {DEFAULT_WEBSITE_BOOKING_ORIGIN}

    return {item.strip().rstrip("/") for item in raw.split(",") if item.strip()}


def _request_origin() -> str:
    return (request.headers.get("Origin") or "").rstrip("/")


def _website_booking_origin_allowed() -> bool:
    return _request_origin() in _allowed_origins()


def _client_ip() -> str:
    forwarded = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return forwarded or (request.remote_addr or "unknown")


def _rate_limited(bucket: str) -> bool:
    """Простое ограничение частоты запросов на адрес и вид операции."""
    limit, window = RATE_LIMITS[bucket]
    key = f"{bucket}:{_client_ip()}"
    now = time.monotonic()

    with _RATE_LIMIT_LOCK:
        hits = [stamp for stamp in _RATE_LIMIT_HITS.get(key, []) if now - stamp < window]

        if len(hits) >= limit:
            _RATE_LIMIT_HITS[key] = hits
            return True

        hits.append(now)
        _RATE_LIMIT_HITS[key] = hits

        if len(_RATE_LIMIT_HITS) > 10000:
            _RATE_LIMIT_HITS.clear()
            _RATE_LIMIT_HITS[key] = hits

    return False


def _website_booking_response(data, status=200):
    """Формирует ответ API записи с CORS только для разрешённых доменов."""
    response = jsonify(data)
    origin = _request_origin()

    if origin and origin in _allowed_origins():
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Vary"] = "Origin"

    return response, status
''',
)

OPTIONS_OLD = '''    if request.method == "OPTIONS":
        response = app.make_response(("", 204))
        response.headers["Access-Control-Allow-Origin"] = WEBSITE_BOOKING_ORIGIN
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Vary"] = "Origin"
        return response

    data = request.get_json(silent=True)
'''


def options_new(bucket: str) -> str:
    return f'''    if request.method == "OPTIONS":
        response = app.make_response(("", 204))
        response.headers["Access-Control-Allow-Origin"] = _request_origin()
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Vary"] = "Origin"
        return response

    if _rate_limited("{bucket}"):
        return _website_booking_response(
            {{"error": "Слишком много запросов. Попробуйте через несколько минут."}},
            429,
        )

    data = request.get_json(silent=True)
'''


def patch_options(bucket: str) -> None:
    path = ROOT / "app.py"
    text = path.read_text(encoding="utf-8")
    new = options_new(bucket)

    if new in text:
        print("  уже применено: app.py")
        return

    if OPTIONS_OLD not in text:
        raise SystemExit(f"НЕ НАЙДЕНО в app.py: OPTIONS-блок {bucket}")

    path.write_text(text.replace(OPTIONS_OLD, new, 1), encoding="utf-8")
    print(f"  исправлено: app.py ({bucket})")


print("6/8 лимиты для /api/booking/slots")
patch_options("slots")
print("7/8 лимиты для /api/booking/submit")
patch_options("submit")

print("8/8 тесты")
TESTS = {
    "tests/test_booking_cleanup.py": 'from contextlib import nullcontext\nfrom threading import RLock\nfrom types import SimpleNamespace\n\nimport pytest\n\nimport booking_guard as guard\nimport direct_booking as booking\n\n\nclass FakeCursor:\n    def __init__(self, rows=None):\n        self._rows = rows or []\n\n    def fetchall(self):\n        return self._rows\n\n\nclass FakeConnection:\n    def __init__(self, delete_rows=None):\n        self.delete_rows = delete_rows or []\n        self.queries = []\n\n    def __enter__(self):\n        return self\n\n    def __exit__(self, *args):\n        return False\n\n    def execute(self, query, params=None):\n        self.queries.append((query, params))\n\n        if "DELETE FROM booking_slot_locks" in query:\n            return FakeCursor(self.delete_rows)\n\n        return FakeCursor([])\n\n\ndef _patch_db(monkeypatch, conn):\n    monkeypatch.setattr(guard, "init_db", lambda: None)\n    monkeypatch.setattr(guard, "_connect", lambda: conn)\n\n\ndef test_release_stale_locks_uses_default_ttl(monkeypatch):\n    conn = FakeConnection(delete_rows=[("attempt-1",)])\n    _patch_db(monkeypatch, conn)\n    monkeypatch.delenv("BOOKING_LOCK_TTL_MINUTES", raising=False)\n    monkeypatch.delenv("BOOKING_PROCESSING_TTL_MINUTES", raising=False)\n\n    result = guard.release_stale_locks()\n\n    assert result == {"released": 1, "attempts": 1}\n\n    delete_query, delete_params = conn.queries[0]\n    assert "make_interval" in delete_query\n    assert delete_params == (30, 120)\n\n\ndef test_release_stale_locks_reads_ttl_from_env(monkeypatch):\n    conn = FakeConnection(delete_rows=[])\n    _patch_db(monkeypatch, conn)\n    monkeypatch.setenv("BOOKING_LOCK_TTL_MINUTES", "15")\n    monkeypatch.setenv("BOOKING_PROCESSING_TTL_MINUTES", "5")\n\n    guard.release_stale_locks()\n\n    assert conn.queries[0][1] == (5, 15)\n\n\ndef test_release_stale_locks_ignores_broken_ttl(monkeypatch):\n    conn = FakeConnection(delete_rows=[])\n    _patch_db(monkeypatch, conn)\n    monkeypatch.setenv("BOOKING_LOCK_TTL_MINUTES", "позже")\n    monkeypatch.setenv("BOOKING_PROCESSING_TTL_MINUTES", "-3")\n\n    guard.release_stale_locks()\n\n    assert conn.queries[0][1] == (30, 120)\n\n\ndef test_release_stale_locks_marks_hung_attempts(monkeypatch):\n    conn = FakeConnection(delete_rows=[("attempt-1",), ("attempt-1",)])\n    _patch_db(monkeypatch, conn)\n\n    result = guard.release_stale_locks()\n\n    assert result == {"released": 2, "attempts": 1}\n    update_query, update_params = conn.queries[1]\n    assert "UPDATE booking_attempts" in update_query\n    assert update_params == (["attempt-1"],)\n\n\ndef test_release_stale_locks_skips_update_without_rows(monkeypatch):\n    conn = FakeConnection(delete_rows=[])\n    _patch_db(monkeypatch, conn)\n\n    assert guard.release_stale_locks() == {"released": 0, "attempts": 0}\n    assert len(conn.queries) == 1\n\n\ndef test_release_reservation_calls_sdk_remove():\n    removed = []\n    client = SimpleNamespace(appointments=SimpleNamespace(remove=removed.append))\n\n    booking._release_reservation(client, "record-1")\n\n    assert removed == ["record-1"]\n\n\ndef test_release_reservation_swallows_sdk_errors():\n    def boom(_record_id):\n        raise RuntimeError("DiKidi refused")\n\n    client = SimpleNamespace(appointments=SimpleNamespace(remove=boom))\n\n    booking._release_reservation(client, "record-1")\n\n\ndef test_release_reservation_without_remove_method():\n    client = SimpleNamespace(appointments=SimpleNamespace())\n\n    booking._release_reservation(client, "record-1")\n\n\ndef _client_with_reservation(removed):\n    class FakeAppointments:\n        def reserve_time(self, **_kwargs):\n            return SimpleNamespace(record_id="record-1")\n\n        def remove(self, record_id):\n            removed.append(record_id)\n\n    return SimpleNamespace(appointments=FakeAppointments(), clients=None, lock=RLock())\n\n\ndef test_book_one_releases_reservation_when_client_card_is_incomplete(monkeypatch):\n    removed = []\n    client = _client_with_reservation(removed)\n\n    monkeypatch.setattr(booking, "_find_existing_client", lambda *_args: None)\n    monkeypatch.setattr(booking, "lock_client_phone", lambda _phone: nullcontext())\n    monkeypatch.setattr(\n        booking,\n        "_create_and_confirm_client",\n        lambda *_args: SimpleNamespace(id="", name="", phone=""),\n    )\n\n    with pytest.raises(RuntimeError, match="полные данные карточки"):\n        booking.book_one(\n            client,\n            master_id="master-1",\n            service_ids=["service-1"],\n            date="2026-12-10",\n            time_value="10:00",\n            client_name="Анна",\n            client_phone="+7 999 123-45-67",\n        )\n\n    assert removed == ["record-1"]\n\n\ndef test_book_one_keeps_reservation_when_save_is_attempted(monkeypatch):\n    removed = []\n    client = _client_with_reservation(removed)\n    client.appointments.save_appointment = lambda **_kwargs: {"error": 0}\n\n    existing = SimpleNamespace(id="client-1", name="Анна", phone="+7 999 123-45-67")\n    monkeypatch.setattr(booking, "_find_existing_client", lambda *_args: existing)\n    monkeypatch.setattr(booking, "_verify_saved_record", lambda *_a, **_k: True)\n\n    booking.book_one(\n        client,\n        master_id="master-1",\n        service_ids=["service-1"],\n        date="2026-12-10",\n        time_value="10:00",\n        client_name="Анна",\n        client_phone="+7 999 123-45-67",\n    )\n\n    assert removed == []\n',
    "tests/test_website_rate_limit.py": 'import pytest\n\nimport app as flask_app\n\nORIGIN = "https://taplink.cc"\n\n\n@pytest.fixture(autouse=True)\ndef _clear_rate_limit_hits():\n    flask_app._RATE_LIMIT_HITS.clear()\n    yield\n    flask_app._RATE_LIMIT_HITS.clear()\n\n\ndef test_origin_from_environment(monkeypatch):\n    monkeypatch.setenv(\n        "WEBSITE_BOOKING_ORIGIN",\n        "https://mintglow.ru, https://taplink.cc",\n    )\n\n    client = flask_app.app.test_client()\n    response = client.post(\n        "/api/booking/slots",\n        json={},\n        headers={"Origin": "https://mintglow.ru"},\n    )\n\n    assert response.status_code == 400\n\n\ndef test_unknown_origin_is_rejected(monkeypatch):\n    monkeypatch.delenv("WEBSITE_BOOKING_ORIGIN", raising=False)\n\n    client = flask_app.app.test_client()\n    response = client.post(\n        "/api/booking/slots",\n        json={},\n        headers={"Origin": "https://evil.example"},\n    )\n\n    assert response.status_code == 403\n\n\ndef test_slots_rate_limit_returns_429(monkeypatch):\n    monkeypatch.setitem(flask_app.RATE_LIMITS, "slots", (1, 300))\n\n    client = flask_app.app.test_client()\n    headers = {"Origin": ORIGIN}\n\n    first = client.post("/api/booking/slots", json={}, headers=headers)\n    second = client.post("/api/booking/slots", json={}, headers=headers)\n\n    assert first.status_code == 400\n    assert second.status_code == 429\n\n\ndef test_submit_rate_limit_returns_429(monkeypatch):\n    monkeypatch.setitem(flask_app.RATE_LIMITS, "submit", (1, 300))\n\n    client = flask_app.app.test_client()\n    headers = {"Origin": ORIGIN}\n\n    first = client.post("/api/booking/submit", json={}, headers=headers)\n    second = client.post("/api/booking/submit", json={}, headers=headers)\n\n    assert first.status_code == 400\n    assert second.status_code == 429\n',
}

for name, content in TESTS.items():
    target = ROOT / name

    if target.exists():
        print(f"  уже есть: {name}")
        continue

    target.write_text(content, encoding="utf-8")
    print(f"  добавлено: {name}")

print("9. переменные окружения (.env.example)")
ENV_ADDITION = """
# Через сколько минут снимать бронь, зависшую в работе (processing)
BOOKING_PROCESSING_TTL_MINUTES=30

# Через сколько минут снимать блокировку, если запись не подтвердилась
BOOKING_LOCK_TTL_MINUTES=120

# Домены сайта, которым разрешена онлайн-запись (через запятую)
WEBSITE_BOOKING_ORIGIN=https://taplink.cc
"""
env_path = ROOT / ".env.example"
env_text = env_path.read_text(encoding="utf-8")

if "BOOKING_LOCK_TTL_MINUTES" in env_text:
    print("  уже применено: .env.example")
else:
    env_path.write_text(env_text.rstrip("\n") + "\n" + ENV_ADDITION, encoding="utf-8")
    print("  исправлено: .env.example")

print("готово")
