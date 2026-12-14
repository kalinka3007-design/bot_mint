# MintGlow — Telegram-бот записи

Telegram-бот студии MintGlow для выбора услуг, мастера и свободного времени с записью в DiKidi.

## Что умеет бот

- Показывает услуги, цены, подготовку и рекомендации по уходу
- Загружает мастеров и свободное время из DiKidi
- Поддерживает обычную запись и запись «в 4 руки»
- Находит существующую карточку клиента по номеру телефона
- Защищает от повторной и пересекающейся записи
- Проверяет результат записи в DiKidi
- Отправляет администратору уведомления и ежедневную статистику
- Хранит журнал записи и статистику в PostgreSQL (Neon)

## Технологии

- Python 3.13
- python-telegram-bot 21
- Flask
- httpx
- PostgreSQL / Neon
- DiKidi API и SDK

## Запуск локально

```bash
git clone https://github.com/kalinka3007-design/bot_mint.git
cd bot_mint

python3.13 -m venv .venv
source .venv/bin/activate

pip install -r requirements.txt
cp .env.example .env
```

Заполните переменные окружения в `.env`:

- `TELEGRAM_TOKEN`
- `ADMIN_CHAT_ID`
- `DIKIDI_COMPANY_ID`
- `DIKIDI_PHONE`
- `DIKIDI_PASSWORD`
- `DATABASE_URL`
- `BOOKING_TOKEN_SECRET`

Затем запустите приложение:

```bash
python app.py
```

## Деплой на Render

Конфигурация сервиса хранится в `render.yaml`: сборка — `pip install -r requirements.txt`, запуск — `python app.py` (бот в основном потоке, Flask под waitress в фоновом), health check — `/health` (liveness). Готовность базы проверяется отдельно: `/health/db`.

Python зафиксирован на 3.13 через `.python-version` и `PYTHON_VERSION`. Секреты (`TELEGRAM_TOKEN`, `ADMIN_CHAT_ID`, `DIKIDI_PHONE`, `DIKIDI_PASSWORD`, `DATABASE_URL`, `BOOKING_TOKEN_SECRET`) задаются в дашборде Render; `WEBSITE_BOOKING_ORIGIN` по умолчанию `https://taplink.cc`. `/health/db` отвечает 503, если `DATABASE_URL` задан, но база не отвечает; число потоков waitress настраивается через `WEB_THREADS` (по умолчанию 8).

## Проверки перед публикацией

```bash
ruff check .
ruff format --check .
python -m compileall -q .
mypy slot_logic.py menu_views.py slot_views.py booking_flow.py booking_guard.py \
  booking_service.py db.py dikidi_client.py direct_booking.py stats_store.py utils.py \
  website_booking.py website_stats.py
pytest --cov --cov-report=term-missing --cov-fail-under=55
```

## Структура

- `bot.py` — Telegram-интерфейс и обработчики
- `content.py` — услуги, цены и тексты
- `menu_views.py` — тексты и клавиатуры меню (без Telegram-обновлений)
- `slot_finder.py` — Telegram-сценарии поиска мастеров и свободного времени
- `slot_views.py` — тексты и клавиатуры сценариев записи по слотам
- `slot_logic.py` — чистая логика слотов: индексы услуг, фильтрация, форматирование
- `booking_flow.py` — сбор контактов, проверки длительности, итоги записи и сводка админу
- `dikidi_client.py` — чтение каталога и расписания DiKidi
- `direct_booking.py` — создание и проверка записей в DiKidi
- `booking_service.py` — общий безопасный процесс записи
- `booking_guard.py` — защита от пересечений и повторных записей
- `stats_store.py` — статистика Telegram-бота
- `app.py` — Flask API и запуск приложения
- `website_booking.py` — API онлайн-записи для сайта
- `tests/` — автоматические тесты

Секреты и файлы авторизованной сессии DiKidi нельзя добавлять в Git.
