import asyncio

import httpx
import pytest

from dikidi_client import DikidiClient, DikidiError


def test_get_times_returns_selected_master_times(monkeypatch):
    client = DikidiClient("123")

    async def fake_get_json(url):
        return {"times": {"456": ["10:00", "11:30"]}}

    monkeypatch.setattr(client, "_get_json", fake_get_json)

    result = asyncio.run(client.get_times("2026-11-03", "789", "456"))

    assert result == ["10:00", "11:30"]


def test_get_times_handles_missing_master(monkeypatch):
    client = DikidiClient("123")

    async def fake_get_json(url):
        return {"times": {}}

    monkeypatch.setattr(client, "_get_json", fake_get_json)

    assert asyncio.run(client.get_times("2026-11-03", "789", "456")) == []


def test_get_times_rejects_invalid_structure(monkeypatch):
    client = DikidiClient("123")

    async def fake_get_json(url):
        return {"times": ["10:00"]}

    monkeypatch.setattr(client, "_get_json", fake_get_json)

    with pytest.raises(DikidiError, match="некорректный список времени"):
        asyncio.run(client.get_times("2026-11-03", "789", "456"))


def test_get_json_converts_http_error(monkeypatch):
    client = DikidiClient("123")

    class FakeResponse:
        def raise_for_status(self):
            raise httpx.HTTPStatusError(
                "HTTP 503",
                request=httpx.Request("GET", "https://example.com"),
                response=httpx.Response(503),
            )

    class FakeAsyncClient:
        is_closed = False

        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr("dikidi_client.httpx.AsyncClient", FakeAsyncClient)

    with pytest.raises(DikidiError, match="Ошибка запроса DiKidi"):
        asyncio.run(client._get_json("https://example.com"))


def test_get_json_rejects_invalid_json(monkeypatch):
    client = DikidiClient("123")

    class FakeResponse:
        def raise_for_status(self):
            pass

        def json(self):
            raise ValueError("invalid JSON")

    class FakeAsyncClient:
        is_closed = False

        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def get(self, *args, **kwargs):
            return FakeResponse()

    monkeypatch.setattr("dikidi_client.httpx.AsyncClient", FakeAsyncClient)

    with pytest.raises(DikidiError, match="Ошибка запроса DiKidi"):
        asyncio.run(client._get_json("https://example.com"))
