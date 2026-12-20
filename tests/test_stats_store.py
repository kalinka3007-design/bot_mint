import copy
import datetime
import json
import threading

import pytest

import stats_store


def _fresh_stats() -> dict:
    data = copy.deepcopy(stats_store.stats)
    data["starts"] = 0
    data["clicks"] = 0
    data["categories"] = {}
    data["screen_entries"] = {}
    data["screen_flows"] = {}
    data["funnel"] = {key: 0 for key in data["funnel"]}
    data["started_at"] = datetime.datetime.now(stats_store.MSK)
    return data


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(stats_store, "STATS_FILE", str(tmp_path / "stats.json"))
    monkeypatch.setattr(stats_store, "stats", _fresh_stats())
    # Сбрасываем накопленное состояние записи и не поднимаем фоновый поток.
    # Минус бесконечность, а не 0: на свежей машине time.monotonic() меньше
    # интервала, и «первая запись» иначе откладывалась бы.
    monkeypatch.setattr(stats_store, "_dirty", False)
    monkeypatch.setattr(stats_store, "_last_saved_at", float("-inf"))
    monkeypatch.setattr(stats_store, "_flusher_started", True)
    monkeypatch.setattr(stats_store, "_FLUSH_EVENT", threading.Event())
    return stats_store


def test_bump_and_bump_category(store):
    store.bump("starts", 3)
    store.bump("funnel.master_menu")
    store.bump_category("laser", 2)
    store.bump_category("laser")

    assert store.stats["starts"] == 3
    assert store.stats["funnel"]["master_menu"] == 1
    assert store.stats["categories"]["laser"] == 3


def test_snapshot_serializes_started_at(store):
    snapshot = store._snapshot()

    assert isinstance(snapshot["started_at"], str)


def test_save_without_database_writes_json(store, monkeypatch, tmp_path):
    monkeypatch.setattr(store, "_connect", lambda: None)
    store.bump("clicks", 5)

    store.save()
    store.flush()

    saved = json.loads((tmp_path / "stats.json").read_text(encoding="utf-8"))
    assert saved["clicks"] == 5


def test_save_falls_back_to_file_on_database_error(store, monkeypatch, tmp_path):
    def broken_connect():
        raise RuntimeError("database is down")

    monkeypatch.setattr(store, "_connect", broken_connect)
    store.bump("starts", 2)

    store.save()
    store.flush()

    saved = json.loads((tmp_path / "stats.json").read_text(encoding="utf-8"))
    assert saved["starts"] == 2


def test_load_without_database_restores_file(store, monkeypatch, tmp_path):
    monkeypatch.setattr(store, "_connect", lambda: None)
    (tmp_path / "stats.json").write_text(
        json.dumps({"starts": 9, "clicks": 4, "funnel": {}, "categories": {}}),
        encoding="utf-8",
    )

    store.load()

    assert store.stats["starts"] == 9
    assert store.stats["clicks"] == 4


def test_load_falls_back_to_file_on_database_error(store, monkeypatch, tmp_path):
    def broken_connect():
        raise RuntimeError("database is down")

    monkeypatch.setattr(store, "_connect", broken_connect)
    (tmp_path / "stats.json").write_text(json.dumps({"starts": 7}), encoding="utf-8")

    store.load()

    assert store.stats["starts"] == 7


def test_read_file_returns_none_for_missing_or_broken_file(store, tmp_path):
    assert store._read_file() is None

    (tmp_path / "stats.json").write_text("not json", encoding="utf-8")
    assert store._read_file() is None


def test_save_never_writes_synchronously(store, monkeypatch):
    written = []
    monkeypatch.setattr(store, "_persist", lambda payload: written.append(payload))

    store.bump("starts")
    store.save()

    # Сетевой запрос в Neon не должен выполняться в event loop обработчика.
    assert written == []
    assert store._dirty is True
    assert store._FLUSH_EVENT.is_set()

    assert store.flush() is True
    assert len(written) == 1
    assert written[0]["starts"] == 1


def test_save_after_recent_flush_waits_for_interval(store, monkeypatch):
    written = []
    monkeypatch.setattr(store, "SAVE_INTERVAL_SECONDS", 60.0)
    monkeypatch.setattr(store, "_persist", lambda payload: written.append(payload))

    store.bump("starts")
    store.save()
    assert store.flush() is True
    store._FLUSH_EVENT.clear()

    store.bump("starts")
    store.save()

    # Только флаг и таймер фонового потока: немедленной записи нет.
    assert len(written) == 1
    assert store._dirty is True
    assert store._FLUSH_EVENT.is_set() is False


def test_flush_without_changes_does_nothing(store, monkeypatch):
    monkeypatch.setattr(store, "_persist", lambda payload: None)

    assert store.flush() is False


def test_forced_flush_writes_even_without_changes(store, monkeypatch):
    written = []
    monkeypatch.setattr(store, "_persist", lambda payload: written.append(payload))

    assert store.flush(force=True) is True
    assert len(written) == 1


# ---------------------------------------------------------------- экраны


def test_track_screen_counts_entry_and_transition(store):
    user_data = {}

    store.track_screen(user_data, "dates")
    store.track_screen(user_data, "times")
    store.track_screen(user_data, "times")

    assert store.stats["screen_entries"] == {"dates": 1, "times": 1}
    assert store.stats["screen_flows"] == {"dates>times": 1}
    assert user_data["funnel_screen"] == "times"


def test_track_screen_ignores_unknown_names(store):
    user_data = {"funnel_screen": "dates"}

    store.track_screen(user_data, "неизвестный экран")

    assert store.stats["screen_entries"] == {}
    assert user_data["funnel_screen"] == "dates"


def test_format_screen_flow_splits_forward_back_and_menu(store):
    user_data = {}

    store.track_screen(user_data, "times")
    store.track_screen(user_data, "contacts")  # дальше
    store.track_screen(user_data, "times")
    store.track_screen(user_data, "dates")  # назад
    store.track_screen(user_data, "times")
    store.track_screen(user_data, "menu")  # в меню

    text = store.format_screen_flow()

    assert "Выбор времени: пришли 3" in text
    assert "дальше 1" in text
    assert "назад 1" in text
    assert "в меню 1" in text
    assert "остались 0" in text


def test_format_screen_flow_reports_empty_state(store):
    assert store.format_screen_flow() == "— данных пока нет"


def test_reset_clears_screen_counters(store):
    store.track_screen({}, "dates")
    store.reset()

    assert store.stats["screen_entries"] == {}
    assert store.stats["screen_flows"] == {}
