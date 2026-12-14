"""Свободные слоты для сайта: сборка из ответов DiKidi."""

import asyncio
from datetime import date, timedelta

import pytest

import website_booking
from website_booking import WebsiteBookingError, get_available_slots

SECRET = "test-secret-0123456789abcdef0123456789"
REGULAR_CODE = "slots_20897068"
REGULAR_ID = "20897068"


@pytest.fixture(autouse=True)
def _booking_secret(monkeypatch):
    monkeypatch.setenv("BOOKING_TOKEN_SECRET", SECRET)
    monkeypatch.setattr(website_booking, "_overlaps_active_lock", lambda *args: False)


@pytest.fixture
def tomorrow():
    return date.today() + timedelta(days=1)


class FakeClient:
    def __init__(self, masters, services, dates, times):
        self.masters = masters
        self.services = services
        self.dates = dates
        self.times = times

    async def get_masters(self):
        return self.masters

    async def get_services(self, master_id):
        return self.services.get(str(master_id), {})

    async def get_dates(self, service_ids, master_id, start, end):
        return self.dates

    async def get_times(self, day_text, service_ids, master_id):
        return self.times


def _run_with(client, monkeypatch):
    def fake_run(callback):
        return asyncio.run(callback(client))

    monkeypatch.setattr(website_booking, "_run_dikidi", fake_run)


def test_unknown_service_is_rejected(monkeypatch):
    with pytest.raises(WebsiteBookingError, match="не найдена"):
        get_available_slots("slots_does_not_exist", date.today().isoformat())


def test_date_outside_window_is_rejected(monkeypatch):
    with pytest.raises(WebsiteBookingError, match="90 дней"):
        get_available_slots(REGULAR_CODE, (date.today() + timedelta(days=200)).isoformat())


def test_broken_date_is_rejected():
    with pytest.raises(WebsiteBookingError):
        get_available_slots(REGULAR_CODE, "not-a-date")


def test_regular_service_collects_free_times(tomorrow, monkeypatch):
    client = FakeClient(
        masters={"1": "Анна", "2": "Мария"},
        services={"1": {REGULAR_ID: {"time": 60}}, "2": {}},
        dates=[tomorrow.isoformat()],
        times=[f"{tomorrow.isoformat()} 10:00:00", "11:00", "bad"],
    )
    _run_with(client, monkeypatch)

    result = get_available_slots(REGULAR_CODE, tomorrow.isoformat())

    assert result["ok"] is True
    assert [slot["time"] for slot in result["slots"]] == ["10:00", "11:00"]
    assert all(slot["slot_token"] for slot in result["slots"])


def test_busy_time_is_skipped(tomorrow, monkeypatch):
    client = FakeClient(
        masters={"1": "Анна"},
        services={"1": {REGULAR_ID: {"time": 60}}},
        dates=[tomorrow.isoformat()],
        times=["10:00", "11:00"],
    )
    _run_with(client, monkeypatch)
    monkeypatch.setattr(
        website_booking,
        "_overlaps_active_lock",
        lambda master_id, day, slot_time, duration: slot_time == "10:00",
    )

    result = get_available_slots(REGULAR_CODE, tomorrow.isoformat())

    assert [slot["time"] for slot in result["slots"]] == ["11:00"]


def test_master_without_service_is_skipped(tomorrow, monkeypatch):
    client = FakeClient(
        masters={"1": "Анна"},
        services={"1": {}},
        dates=[tomorrow.isoformat()],
        times=["10:00"],
    )
    _run_with(client, monkeypatch)

    result = get_available_slots(REGULAR_CODE, tomorrow.isoformat())

    assert result["slots"] == []


def test_four_hands_keeps_common_times_only(tomorrow, monkeypatch):
    base_id = "21047155"
    client = FakeClient(
        masters={"1": "Анна", "2": "Мария", "3": "Ольга"},
        services={
            "1": {base_id: {"time": 120}},
            "2": {base_id: {"time": 120}},
            "3": {base_id: {"time": 90}},
        },
        dates=[tomorrow.isoformat()],
        times=["10:00", "12:00"],
    )
    _run_with(client, monkeypatch)

    async def times_by_master(day_text, service_ids, master_id):
        return ["10:00", "12:00"] if str(master_id) != "2" else ["12:00"]

    client.get_times = times_by_master

    result = get_available_slots("4hands_2h", tomorrow.isoformat())

    # 10:00 нет у второго мастера, 90-минутного третьего отбрасываем:
    # остаётся единственное общее время.
    assert [slot["time"] for slot in result["slots"]] == ["12:00"]
    assert result["slots"][0]["slot_token"]


def test_dikidi_failure_becomes_service_error(tomorrow, monkeypatch):
    async def broken_client(callback):
        raise RuntimeError("network is down")

    monkeypatch.setattr(website_booking, "_with_dikidi", broken_client)

    with pytest.raises(WebsiteBookingError, match="расписание"):
        get_available_slots(REGULAR_CODE, tomorrow.isoformat())
