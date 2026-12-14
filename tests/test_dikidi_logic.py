import asyncio
from datetime import date

import pytest

import dikidi_client
from dikidi_client import DikidiClient, DikidiError


@pytest.fixture(autouse=True)
def _clean_cache():
    dikidi_client._CACHE.clear()
    yield
    dikidi_client._CACHE.clear()


def run(coro):
    return asyncio.run(coro)


def _client():
    return DikidiClient("1330084")


def test_normalize_sids_accepts_scalar_and_list():
    assert dikidi_client._normalize_sids("1") == ["1"]
    assert dikidi_client._normalize_sids(["1", 2]) == ["1", "2"]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://dkd.su/1330084/s/21047026", "21047026"),
        ("https://dkd.su/1330084/s/", None),
        ("", None),
    ],
)
def test_service_id_from_url(url, expected):
    assert dikidi_client.service_id_from_url(url) == expected


def test_cache_respects_ttl_and_removes_expired_entries():
    dikidi_client._cache_put("key", "value")

    assert dikidi_client._cache_get("key", 10) == "value"
    assert dikidi_client._cache_get("key", -1) is None
    assert "key" not in dikidi_client._CACHE


def test_cache_evicts_oldest_entries(monkeypatch):
    monkeypatch.setattr(dikidi_client, "CACHE_MAX_SIZE", 2)

    dikidi_client._cache_put("1", 1)
    dikidi_client._cache_put("2", 2)
    dikidi_client._cache_put("3", 3)

    assert list(dikidi_client._CACHE) == ["2", "3"]


def test_get_masters_parses_and_caches(monkeypatch):
    client = _client()
    calls = []

    async def fake_json(url, retries=3):
        calls.append(url)
        return {"masters": {"1": {"username": "Алла"}, "2": {"name": "Мария"}, "3": "bad"}}

    monkeypatch.setattr(client, "_get_json", fake_json)

    assert run(client.get_masters()) == {"1": "Алла", "2": "Мария"}
    assert run(client.get_masters()) == {"1": "Алла", "2": "Мария"}
    assert len(calls) == 1


def test_get_masters_rejects_invalid_payload(monkeypatch):
    client = _client()

    async def fake_json(url, retries=3):
        return {"masters": []}

    monkeypatch.setattr(client, "_get_json", fake_json)

    with pytest.raises(DikidiError):
        run(client.get_masters())


def test_get_service_categories_parses_services(monkeypatch):
    client = _client()

    async def fake_json(url, retries=3):
        return {
            "data": {
                "list": {
                    "10": {
                        "id": 10,
                        "name": "Эпиляция",
                        "services": [
                            {"id": 1, "name": "Услуга", "time": 30, "price": 1000},
                            {"id": 2, "name": "Без цены"},
                        ],
                    },
                    "11": {"id": 11, "services": []},
                }
            }
        }

    monkeypatch.setattr(client, "_get_json", fake_json)

    categories = run(client.get_service_categories("1"))

    assert categories["10"]["name"] == "Эпиляция"
    assert categories["10"]["services"]["1"]["time"] == 30
    assert "11" not in categories


def test_get_service_categories_requires_services(monkeypatch):
    client = _client()

    async def fake_json(url, retries=3):
        return {"data": {"list": {}}}

    monkeypatch.setattr(client, "_get_json", fake_json)

    with pytest.raises(DikidiError):
        run(client.get_service_categories("1"))


def test_get_services_flattens_categories(monkeypatch):
    client = _client()

    async def fake_categories(master_id):
        return {
            "10": {"name": "A", "services": {"1": {"id": "1"}}},
            "11": {"name": "B", "services": {"2": {"id": "2"}}},
        }

    monkeypatch.setattr(client, "get_service_categories", fake_categories)

    assert run(client.get_services("1")) == {"1": {"id": "1"}, "2": {"id": "2"}}


def test_get_dates_parses_iso_dates(monkeypatch):
    client = _client()

    async def fake_json(url, retries=3):
        return {"dates_true": ["2026-01-05 10:00:00", "2026-01-06"]}

    monkeypatch.setattr(client, "_get_json", fake_json)

    result = run(client.get_dates(["1"], "1", date(2026, 1, 1), date(2026, 1, 31)))

    assert result == ["2026-01-05", "2026-01-06"]


def test_get_dates_handles_empty_and_missing_key(monkeypatch):
    client = _client()

    async def empty(url, retries=3):
        return {"dates_true": []}

    monkeypatch.setattr(client, "_get_json", empty)
    assert run(client.get_dates("1", "1", date(2026, 1, 1), date(2026, 1, 2))) == []

    async def missing(url, retries=3):
        return {}

    monkeypatch.setattr(client, "_get_json", missing)
    with pytest.raises(DikidiError):
        run(client.get_dates("1", "1", date(2026, 1, 1), date(2026, 1, 2)))


def test_get_times_uses_master_key(monkeypatch):
    client = _client()

    async def fake_json(url, retries=3):
        return {"times": {"1": ["2026-01-05 10:00", "2026-01-05 11:00"]}}

    monkeypatch.setattr(client, "_get_json", fake_json)

    assert run(client.get_times("2026-01-05", "1", "1")) == [
        "2026-01-05 10:00",
        "2026-01-05 11:00",
    ]


def test_available_slots_parses_and_filters_dates(monkeypatch):
    client = _client()

    async def fake_dates(*args, **kwargs):
        return ["2026-01-05"]

    async def fake_times(*args, **kwargs):
        return [
            "2026-01-05 10:00",
            "2026-01-05 11:30",
            "2026-01-05 11:30",
            "2026-01-06 09:00",
            "bad value",
        ]

    monkeypatch.setattr(client, "get_dates", fake_dates)
    monkeypatch.setattr(client, "get_times", fake_times)

    slots = run(client.available_slots("1", "1", date(2026, 1, 5)))

    assert [slot.strftime("%d.%m %H:%M") for slot in slots] == ["05.01 10:00", "05.01 11:30"]


def test_healthcheck_reports_availability(monkeypatch):
    client = _client()

    async def ok():
        return {"1": "Алла"}

    monkeypatch.setattr(client, "get_masters", ok)
    assert run(client.healthcheck()) is True

    async def broken():
        raise DikidiError("down")

    monkeypatch.setattr(client, "get_masters", broken)
    assert run(client.healthcheck()) is False
