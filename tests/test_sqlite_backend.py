"""Боевые запросы на настоящем SQLite: без PostgreSQL защита записи должна работать.

Тесты поднимают временный файл базы и проходят весь путь: блокировка времени,
итог заявки, сверка с журналом, напоминание администратору, статистика сайта.
"""

from datetime import date, datetime, timedelta, timezone

import pytest

import admin_notify
import booking_guard as guard
import db
import website_stats
from booking_guard import SlotConflictError

BOOKING = {
    "master_id": "2893618",
    "master_name": "Мастер",
    "service_ids": ["21047026"],
    "service_name": "Услуга",
    "date": "2027-01-15",
    "time": "14:00",
    "duration_minutes": 60,
}


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "bot.db"))
    monkeypatch.setattr(db, "_SQLITE_CONN", None)
    monkeypatch.setattr(db, "_SQLITE_PATH", None)
    monkeypatch.setattr(guard, "_schema_ready", False)
    monkeypatch.setattr(website_stats, "_schema_ready", False)
    monkeypatch.setattr(admin_notify, "_schema_ready", False)
    admin_notify.forget_links()

    yield

    db.close()


def attempt(attempt_id="attempt-1", **overrides):
    item = dict(BOOKING)
    item.update(overrides)
    return item


def test_without_database_url_backend_is_sqlite(base):
    assert db.is_sqlite() is True
    assert db.is_postgres() is False

    db.ping()


def test_attempt_locks_time_and_blocks_second_booking(base):
    assert guard.create_attempt("attempt-1", 1, [attempt()], "+79991234567") is True

    locks = guard.get_active_locks("2893618", "2027-01-15")
    assert locks == [{"start_minute": 840, "end_minute": 900}]

    with pytest.raises(SlotConflictError):
        guard.create_attempt("attempt-2", 2, [attempt(time="14:30")], "+79990000000")


def test_same_attempt_id_is_not_registered_twice(base):
    assert guard.create_attempt("attempt-1", 1, [attempt()], "+79991234567") is True
    assert guard.create_attempt("attempt-1", 1, [attempt()], "+79991234567") is False


def test_finish_attempt_stores_results(base):
    guard.create_attempt("attempt-1", 1, [attempt()], "+79991234567")
    guard.finish_attempt(
        "attempt-1",
        "uncertain",
        [
            {
                "master_id": "2893618",
                "master_name": "Мастер",
                "service_name": "Услуга",
                "date": "2027-01-15",
                "time": "14:00",
                "success": False,
                "rejected": False,
                "record_id": None,
            }
        ],
    )

    candidates = guard.get_escalation_candidates(min_age_minutes=0)

    assert len(candidates) == 1
    candidate = candidates[0]
    assert candidate["attempt_id"] == "attempt-1"
    assert candidate["user_id"] == 1
    assert candidate["payload"]["bookings"][0]["date"] == "2027-01-15"
    assert candidate["results"][0]["service_name"] == "Услуга"
    assert isinstance(candidate["finished_at"], datetime)
    assert candidate["finished_at"].tzinfo is not None


def test_escalation_is_marked_once(base):
    guard.create_attempt("attempt-1", 1, [attempt()], "+79991234567")
    guard.finish_attempt("attempt-1", "uncertain", [])

    assert guard.mark_escalated(["attempt-1"]) == 1
    assert guard.mark_escalated(["attempt-1"]) == 0
    assert guard.get_escalation_candidates(min_age_minutes=0) == []


def test_release_uncertain_locks_marks_attempt_as_checked(base):
    guard.create_attempt("attempt-1", 1, [attempt()], "+79991234567")
    guard.finish_attempt("attempt-1", "uncertain", [])

    assert guard.release_uncertain_locks("attempt-1") == 1
    assert guard.get_uncertain_lock_candidates(min_age_minutes=0) == []
    assert guard.get_escalation_candidates(min_age_minutes=0) == []


def _set_lock_created_at(attempt_id: str, minutes_ago: int) -> None:
    moment = db.now() - timedelta(minutes=minutes_ago)
    with db.connection() as conn:
        conn.execute(
            "UPDATE booking_slot_locks SET created_at = %s WHERE attempt_id = %s",
            (moment, attempt_id),
        )


def test_stale_lock_is_released_and_attempt_marked(base, monkeypatch):
    monkeypatch.setenv("BOOKING_PROCESSING_TTL_MINUTES", "15")
    monkeypatch.setenv("BOOKING_LOCK_TTL_MINUTES", "20")

    guard.create_attempt("attempt-1", 1, [attempt()], "+79991234567")
    _set_lock_created_at("attempt-1", 60)

    assert guard.release_stale_locks() == {"released": 1, "attempts": 1}
    assert guard.get_active_locks("2893618", "2027-01-15") == []


def test_record_presence_releases_after_grace_period(base):
    guard.create_attempt("attempt-1", 1, [attempt()], "+79991234567")
    guard.finish_attempt(
        "attempt-1",
        "confirmed",
        [
            {
                "master_id": "2893618",
                "master_name": "Мастер",
                "service_name": "Услуга",
                "date": "2027-01-15",
                "time": "14:00",
                "success": True,
                "rejected": False,
                "record_id": "record-1",
            }
        ],
    )

    lock_id = guard.get_reconciliation_candidates()[0]["lock_id"]

    assert guard.update_record_presence(lock_id, "record-1", present=True) == "present"
    assert guard.update_record_presence(lock_id, "record-1", present=False) == "waiting"

    with db.connection() as conn:
        conn.execute(
            "UPDATE booking_slot_locks SET missing_since = %s WHERE id = %s",
            (db.now() - timedelta(minutes=10), lock_id),
        )

    assert guard.update_record_presence(lock_id, "record-1", present=False) == "released"


def test_confirm_uncertain_lock_claims_record(base):
    guard.create_attempt("attempt-1", 1, [attempt()], "+79991234567")
    guard.finish_attempt("attempt-1", "uncertain", [])

    lock = guard.get_uncertain_lock_candidates(min_age_minutes=0)[0]

    assert (
        guard.confirm_uncertain_lock(lock["lock_id"], "attempt-1", "record-1", date(2027, 1, 15))
        is True
    )
    assert guard.get_uncertain_lock_candidates(min_age_minutes=0) == []


def test_admin_link_survives_in_sqlite(base):
    admin_notify.remember_link(1001, 42)

    assert admin_notify.client_for_message(1001) == 42


def test_website_events_are_counted_from_sqlite(base):
    website_stats.record_event(event_type="page_view", session_id="s1")
    website_stats.record_event(event_type="page_view", session_id="s1")
    website_stats.record_event(event_type="service_view", service_name="Услуга")

    today = datetime.now(timezone(timedelta(hours=3))).date()
    stats = website_stats.get_daily_stats(today)

    assert stats["page_views"] == 2
    assert stats["service_views"] == 1
    assert stats["visitors"] == 1
