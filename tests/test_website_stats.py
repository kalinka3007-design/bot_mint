"""Статистика сайта: запись событий и агрегаты за день."""

import datetime

import pytest

import website_stats


class _Result:
    def __init__(self, rows=None, row=None):
        self._rows = rows or []
        self._row = row

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._row


class _Connection:
    """Заглушка соединения: отвечает на запросы по первым словам SQL."""

    def __init__(self, *, groups=None, services=None, masters=None, sessions=0):
        self.groups = groups or []
        self.services = services or []
        self.masters = masters or []
        self.sessions = sessions
        self.calls: list[tuple[str, tuple | None]] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def execute(self, sql, params=None):
        self.calls.append((" ".join(sql.split()), params))
        text = " ".join(sql.split())

        if text.startswith("SELECT event_type"):
            return _Result(self.groups)
        if text.startswith("SELECT service_name"):
            return _Result(self.services)
        if text.startswith("SELECT master_name"):
            return _Result(self.masters)
        if text.startswith("SELECT COUNT(DISTINCT"):
            return _Result(row=(self.sessions,))

        return _Result()


@pytest.fixture(autouse=True)
def _reset_schema_flag(monkeypatch):
    monkeypatch.setattr(website_stats, "_schema_ready", False)


@pytest.fixture
def conn(monkeypatch):
    connection = _Connection()
    monkeypatch.setattr(website_stats, "_connect", lambda: connection)
    return connection


def test_init_db_creates_schema_once(conn):
    website_stats.init_db()
    website_stats.init_db()

    schema_calls = [sql for sql, _ in conn.calls if sql.startswith("CREATE TABLE")]
    assert len(schema_calls) == 1
    assert website_stats._schema_ready is True


def test_record_event_rejects_unknown_type(conn):
    with pytest.raises(ValueError):
        website_stats.record_event("unknown_event")


def test_record_event_rejects_non_dict_details(conn):
    with pytest.raises(ValueError):
        website_stats.record_event("page_view", details=["no"])  # type: ignore[arg-type]


def test_record_event_cleans_values(conn):
    website_stats.record_event(
        "page_view",
        session_id="  session-1  ",
        service_id="svc",
        service_name="  Лазерная эпиляция  ",
        master_id=None,
        master_name="   ",
    )

    insert_sql, params = [call for call in conn.calls if call[0].startswith("INSERT")][0]

    assert params[0] == "page_view"
    assert params[1] == "session-1"
    assert params[3] == "Лазерная эпиляция"
    assert params[5] is None


def test_record_event_truncates_long_values(conn):
    website_stats.record_event("service_view", service_name="я" * 500)

    insert_sql, params = [call for call in conn.calls if call[0].startswith("INSERT")][0]
    assert len(params[3]) == 200


def test_daily_stats_counts_events(monkeypatch):
    connection = _Connection(
        groups=[("page_view", 12), ("booking_confirmed", 2)],
        services=[("Лазер", 5)],
        masters=[("Анна", 3)],
        sessions=7,
    )
    monkeypatch.setattr(website_stats, "_connect", lambda: connection)

    data = website_stats.get_daily_stats(datetime.date(2026, 12, 14))

    assert data["visitors"] == 7
    assert data["page_views"] == 12
    assert data["booking_confirmed"] == 2
    assert data["booking_errors"] == 0
    assert data["top_services"] == [("Лазер", 5)]
    assert data["top_masters"] == [("Анна", 3)]


def test_daily_stats_defaults_to_today(monkeypatch):
    connection = _Connection()
    monkeypatch.setattr(website_stats, "_connect", lambda: connection)

    data = website_stats.get_daily_stats()

    expected = datetime.datetime.now(website_stats.MSK).date()
    assert data["day"] == expected


def test_build_report_lists_data_and_empty_markers(monkeypatch):
    connection = _Connection(
        groups=[("page_view", 3)],
        services=[("Лазер", 2)],
    )
    monkeypatch.setattr(website_stats, "_connect", lambda: connection)

    report = website_stats.build_report(datetime.date(2026, 12, 14))

    assert "14.12.2026" in report
    assert "Просмотров страниц: 3" in report
    assert "Лазер: 2" in report
    assert "нет данных" in report
