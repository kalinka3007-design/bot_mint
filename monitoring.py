# monitoring.py
"""Отправка ошибок в Sentry.

Включается переменной окружения SENTRY_DSN. Пока её нет, приложение работает
ровно как раньше: ошибки видны только в обычном логе процесса, ничего не отправляется и
сеть не трогается. Это важно для тестов и локального запуска — импорт модуля
не должен требовать ни DSN, ни установленного sentry-sdk.
"""

import logging
import os

log = logging.getLogger(__name__)


def init_sentry() -> bool:
    """Включает Sentry, если задан SENTRY_DSN. True — если отправка включена."""
    dsn = (os.getenv("SENTRY_DSN") or "").strip()

    if not dsn:
        return False

    try:
        import sentry_sdk
        from sentry_sdk.integrations.logging import LoggingIntegration
    except ImportError:
        # DSN может приехать из дашборда раньше, чем зависимость в requirements.
        # Тогда лучше потерять телеметрию, чем уронить бота на старте.
        log.warning("SENTRY_DSN задан, но sentry-sdk не установлен: ошибки не отправляются")
        return False

    environment = (os.getenv("SENTRY_ENVIRONMENT") or "").strip() or None
    release = (os.getenv("RENDER_GIT_COMMIT") or "").strip() or None

    try:
        sentry_sdk.init(
            dsn=dsn,
            environment=environment,
            release=release,
            # Трассировка не нужна: квота бесплатного тарифа должна уходить
            # на ошибки, а не на профили медленных запросов.
            traces_sample_rate=0.0,
            # В текстах ошибок бывают телефоны и имена клиентов.
            send_default_pii=False,
            integrations=[
                LoggingIntegration(
                    level=logging.INFO,  # INFO — хлебные крошки перед ошибкой
                    event_level=logging.ERROR,  # ERROR и выше — отдельные события
                )
            ],
        )
    except Exception:
        log.exception("Не удалось инициализировать Sentry")
        return False

    log.info(
        "Sentry включён (environment=%s, release=%s)", environment or "default", release or "-"
    )
    return True
