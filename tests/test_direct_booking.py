from contextlib import nullcontext
from threading import RLock
from types import SimpleNamespace

import pytest

import direct_booking as booking


def make_client(clients=None, appointments=None):
    return SimpleNamespace(
        clients=clients,
        appointments=appointments,
        lock=RLock(),
    )


def test_normalize_russian_phone():
    assert booking._normalize_booking_phone("+7 (999) 123-45-67") == "79991234567"
    assert booking._normalize_booking_phone("8 999 123 45 67") == "79991234567"
    assert booking._normalize_booking_phone("9991234567") == "79991234567"


def test_find_existing_client_uses_exact_phone_match():
    existing = SimpleNamespace(
        id="client-123",
        name="Имя из DiKidi",
        phone="+7 (999) 123-45-67",
    )

    class FakeClients:
        def search(self, query, limit):
            assert query == "9991234567"
            assert limit == 100
            return [
                SimpleNamespace(
                    id="client-other",
                    name="Другой клиент",
                    phone="+7 (999) 123-45-68",
                ),
                existing,
            ]

    client = make_client(clients=FakeClients())

    result = booking._find_existing_client(
        client,
        "8 999 123 45 67",
    )

    assert result is existing
    assert result.id == "client-123"
    assert result.name == "Имя из DiKidi"


def test_find_existing_client_returns_none_when_not_found():
    class FakeClients:
        def search(self, query, limit):
            return []

    client = make_client(clients=FakeClients())

    result = booking._find_existing_client(
        client,
        "+7 999 123-45-67",
    )

    assert result is None


def test_find_existing_client_stops_on_multiple_cards():
    class FakeClients:
        def search(self, query, limit):
            return [
                SimpleNamespace(
                    id="client-1",
                    name="Первый клиент",
                    phone="+7 999 123-45-67",
                ),
                SimpleNamespace(
                    id="client-2",
                    name="Второй клиент",
                    phone="8 999 123 45 67",
                ),
            ]

    client = make_client(clients=FakeClients())

    with pytest.raises(RuntimeError, match="несколько карточек"):
        booking._find_existing_client(
            client,
            "+7 999 123-45-67",
        )


def test_create_client_once_and_confirm_by_search():
    created = []
    new_client = SimpleNamespace(
        id="client-new",
        name="Новый клиент",
        phone="+7 999 123-45-67",
    )

    class FakeClients:
        def create(self, data):
            created.append(data)

        def search(self, query, limit):
            return [new_client]

    client = make_client(clients=FakeClients())

    result = booking._create_and_confirm_client(
        client,
        "Новый клиент",
        "+7 999 123-45-67",
    )

    assert result is new_client
    assert result.id == "client-new"
    assert len(created) == 1


def test_book_one_uses_existing_client_id_and_name(monkeypatch):
    existing = SimpleNamespace(
        id="client-existing",
        name="Настоящее имя из DiKidi",
        phone="+7 999 123-45-67",
    )

    saved = {}

    class FakeAppointments:
        def reserve_time(self, **kwargs):
            return SimpleNamespace(record_id="record-123")

        def save_appointment(self, **kwargs):
            saved.update(kwargs)
            return {"error": 0}

    client = make_client(
        appointments=FakeAppointments(),
    )

    monkeypatch.setattr(
        booking,
        "_find_existing_client",
        lambda *args: existing,
    )

    def verify(*args, **kwargs):
        return True

    monkeypatch.setattr(
        booking,
        "_verify_saved_record",
        verify,
    )

    result = booking.book_one(
        client,
        master_id="master-1",
        service_ids=["service-1"],
        date="2026-12-10",
        time_value="10:00",
        client_name="Имя, введённое клиентом",
        client_phone="+7 999 123-45-67",
    )

    assert result.verified is True
    assert result.record_id == "record-123"

    assert saved["client_id"] == "client-existing"
    assert saved["client_name"] == "Настоящее имя из DiKidi"
    assert saved["client_phone"] == "+7 999 123-45-67"


def test_book_one_creates_new_client_when_not_found(monkeypatch):
    new_client = SimpleNamespace(
        id="client-new",
        name="Новый клиент",
        phone="+7 999 123-45-67",
    )

    saved = {}
    created_calls = []

    class FakeAppointments:
        def reserve_time(self, **kwargs):
            return SimpleNamespace(record_id="record-new")

        def save_appointment(self, **kwargs):
            saved.update(kwargs)
            return {"error": 0}

    client = make_client(
        appointments=FakeAppointments(),
    )

    monkeypatch.setattr(
        booking,
        "lock_client_phone",
        lambda phone: nullcontext(),
    )

    monkeypatch.setattr(
        booking,
        "_find_existing_client",
        lambda *args: None,
    )

    def fake_create(*args, **kwargs):
        created_calls.append((args, kwargs))
        return new_client

    monkeypatch.setattr(
        booking,
        "_create_and_confirm_client",
        fake_create,
    )

    monkeypatch.setattr(
        booking,
        "_verify_saved_record",
        lambda *args, **kwargs: True,
    )

    result = booking.book_one(
        client,
        master_id="master-1",
        service_ids=["service-1"],
        date="2026-12-10",
        time_value="10:00",
        client_name="Новый клиент",
        client_phone="+7 999 123-45-67",
    )

    assert result.verified is True
    assert len(created_calls) == 1
    assert saved["client_id"] == "client-new"
    assert saved["client_name"] == "Новый клиент"


def test_book_one_does_not_save_when_multiple_clients_found(monkeypatch):
    class FakeAppointments:
        def reserve_time(self, **kwargs):
            raise AssertionError("Резервирование не должно запускаться")

    client = make_client(
        appointments=FakeAppointments(),
    )

    monkeypatch.setattr(
        booking,
        "_find_existing_client",
        lambda *args: (_ for _ in ()).throw(RuntimeError("Найдено несколько карточек")),
    )

    with pytest.raises(RuntimeError, match="несколько карточек"):
        booking.book_one(
            client,
            master_id="master-1",
            service_ids=["service-1"],
            date="2026-12-10",
            time_value="10:00",
            client_name="Тестовый клиент",
            client_phone="+7 999 123-45-67",
        )


def test_book_one_rechecks_client_under_phone_lock(monkeypatch):
    existing = SimpleNamespace(
        id="client-created-by-other-request",
        name="Имя из DiKidi",
        phone="+7 999 123-45-67",
    )
    saved = {}
    search_calls = []
    lock_calls = []

    class FakeAppointments:
        def reserve_time(self, **kwargs):
            return SimpleNamespace(record_id="record-recheck")

        def save_appointment(self, **kwargs):
            saved.update(kwargs)
            return {"error": 0}

    client = make_client(appointments=FakeAppointments())

    def fake_find(*args):
        search_calls.append(True)
        return None if len(search_calls) == 1 else existing

    class FakeLock:
        def __enter__(self):
            lock_calls.append("entered")

        def __exit__(self, exc_type, exc_value, traceback):
            lock_calls.append("exited")
            return False

    monkeypatch.setattr(booking, "_find_existing_client", fake_find)
    monkeypatch.setattr(
        booking,
        "lock_client_phone",
        lambda phone: lock_calls.append(phone) or FakeLock(),
    )
    monkeypatch.setattr(
        booking,
        "_create_and_confirm_client",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("Нельзя создавать карточку, найденную повторным поиском")
        ),
    )
    monkeypatch.setattr(
        booking,
        "_verify_saved_record",
        lambda *args, **kwargs: True,
    )

    result = booking.book_one(
        client,
        master_id="master-1",
        service_ids=["service-1"],
        date="2026-12-10",
        time_value="10:00",
        client_name="Имя из формы",
        client_phone="+7 999 123-45-67",
    )

    assert result.verified is True
    assert len(search_calls) == 2
    assert lock_calls == [
        "+7 999 123-45-67",
        "entered",
        "exited",
    ]
    assert saved["client_id"] == "client-created-by-other-request"
    assert saved["client_name"] == "Имя из DiKidi"


@pytest.mark.parametrize("name", ["A", "Имя123", "Анна!", "   ", "А" * 81])
def test_book_one_rejects_invalid_client_name(name):
    client = make_client(
        appointments=SimpleNamespace(
            reserve_time=lambda **kwargs: (_ for _ in ()).throw(
                AssertionError("Нельзя резервировать время с некорректным именем")
            )
        )
    )

    with pytest.raises(ValueError, match="имя клиента"):
        booking.book_one(
            client,
            master_id="master-1",
            service_ids=["service-1"],
            date="2026-12-10",
            time_value="10:00",
            client_name=name,
            client_phone="+7 999 123-45-67",
        )


@pytest.mark.parametrize("name", ["Анна", "Анна Мария", "Анна-Мария", "O'Connor"])
def test_book_one_accepts_valid_client_name(name, monkeypatch):
    existing = SimpleNamespace(
        id="client-1",
        name=name,
        phone="+7 999 123-45-67",
    )

    class FakeAppointments:
        def reserve_time(self, **kwargs):
            return SimpleNamespace(record_id="record-1")

        def save_appointment(self, **kwargs):
            return {"error": 0}

    client = make_client(appointments=FakeAppointments())
    monkeypatch.setattr(booking, "_find_existing_client", lambda *args: existing)
    monkeypatch.setattr(booking, "_verify_saved_record", lambda *args, **kwargs: True)

    result = booking.book_one(
        client,
        master_id="master-1",
        service_ids=["service-1"],
        date="2026-12-10",
        time_value="10:00",
        client_name=name,
        client_phone="+7 999 123-45-67",
    )

    assert result.verified is True
