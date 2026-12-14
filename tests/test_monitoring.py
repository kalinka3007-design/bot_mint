import logging
import sys

import sentry_sdk

import monitoring


def test_disabled_without_dsn(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    calls = []
    monkeypatch.setattr(sentry_sdk, "init", lambda **kwargs: calls.append(kwargs))

    assert monitoring.init_sentry() is False
    assert calls == []


def test_disabled_when_sdk_missing(monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "https://public@example.com/1")
    # None в sys.modules заставляет `import sentry_sdk` бросить ImportError.
    monkeypatch.setitem(sys.modules, "sentry_sdk", None)

    assert monitoring.init_sentry() is False


def test_init_kwargs(monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", "  https://public@example.com/1  ")
    monkeypatch.setenv("SENTRY_ENVIRONMENT", "staging")
    monkeypatch.setenv("RENDER_GIT_COMMIT", "df747abc")
    captured = {}
    monkeypatch.setattr(sentry_sdk, "init", lambda **kwargs: captured.update(kwargs))

    assert monitoring.init_sentry() is True

    assert captured["dsn"] == "https://public@example.com/1"
    assert captured["environment"] == "staging"
    assert captured["release"] == "df747abc"
    # Телефоны и имена клиентов в события не попадают.
    assert captured["send_default_pii"] is False
    assert captured["traces_sample_rate"] == 0.0


def _install_fake_transport(monkeypatch, events):
    """Ставит транспорт-заглушку: события складываются в список, сеть не нужна."""
    real_init = sentry_sdk.init

    def init_with_transport(**kwargs):
        return real_init(transport=events.append, **kwargs)

    monkeypatch.setenv("SENTRY_DSN", "https://public@example.com/1")
    monkeypatch.delenv("SENTRY_ENVIRONMENT", raising=False)
    monkeypatch.setattr(sentry_sdk, "init", init_with_transport)


def test_error_log_is_sent_to_sentry(monkeypatch):
    """Главное требование: ERROR из лога становится событием Sentry."""
    events = []
    _install_fake_transport(monkeypatch, events)

    assert monitoring.init_sentry() is True
    try:
        logging.getLogger("bot").error("DiKidi упал")
        sentry_sdk.flush(timeout=5)
    finally:
        sentry_sdk.init(dsn=None)

    assert events, "событие об ошибке не ушло"
    assert events[0]["level"] == "error"
    assert events[0]["logentry"]["message"] == "DiKidi упал"


def test_info_log_is_not_sent(monkeypatch):
    """INFO остаётся хлебной крошкой, а не отдельным событием."""
    events = []
    _install_fake_transport(monkeypatch, events)

    assert monitoring.init_sentry() is True
    try:
        logging.getLogger("bot").info("просто строка")
        sentry_sdk.flush(timeout=5)
    finally:
        sentry_sdk.init(dsn=None)

    assert events == []
