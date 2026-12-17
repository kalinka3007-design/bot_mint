# app.py
import logging
import os
import threading
import time

from dotenv import load_dotenv

load_dotenv(".env.local")
load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)

# Не записываем URL HTTP-запросов: в Telegram API URL содержит токен.
for logger_name in ("httpx", "httpcore", "telegram.request"):
    logging.getLogger(logger_name).setLevel(logging.WARNING)
log = logging.getLogger(__name__)

from flask import Flask, jsonify, request

import db
import monitoring
import website_stats
from content import BOOKING, MASTERS
from website_booking import (
    WebsiteBookingError,
    get_available_slots,
    submit_website_booking,
)

# Ошибки уровня ERROR уезжают в Sentry, если задан SENTRY_DSN. Без переменной
# приложение работает как раньше: всё остаётся в логе Render.
monitoring.init_sentry()

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024


def public_catalog_node(node):
    """Оставляет только публичные поля каталога для сайта."""
    allowed_fields = (
        "title",
        "name",
        "code",
        "description",
        "price",
        "url",
        "duration",
        "duration_minutes",
        "virtual",
        "base_service_id",
    )

    result = {key: node[key] for key in allowed_fields if key in node}

    for child_key in ("services", "sub"):
        children = node.get(child_key)
        if isinstance(children, list):
            # Общие услуги (консультация) на сайте выводятся отдельной кнопкой,
            # поэтому в публичный каталог по группам не попадают.
            result[child_key] = [
                public_catalog_node(child)
                for child in children
                if isinstance(child, dict) and not child.get("shared")
            ]

    return result


@app.route("/")
def home():
    return "MintGlow bot is running!"


@app.route("/health")
def health():
    """Liveness для Render: приложение отвечает, база намеренно не проверяется."""
    return jsonify({"status": "ok"}), 200


@app.route("/health/db")
def health_database():
    """Readiness: проверяет, что PostgreSQL (Neon) отвечает."""
    if not db.database_url():
        return jsonify({"status": "ok", "database": "not_configured"}), 200

    try:
        db.ping()
    except Exception:
        log.exception("Health check: PostgreSQL недоступен")
        return jsonify({"status": "degraded", "database": "error"}), 503

    return jsonify({"status": "ok", "database": "ok"}), 200


@app.route("/api/public/catalog", methods=["GET"])
def public_catalog():
    """Публичный каталог услуг и мастеров для сайта MintGlow."""
    catalog = {code: public_catalog_node(category) for code, category in BOOKING.items()}

    masters = {
        code: {
            "title": master.get("title", ""),
            "description": master.get("card", ""),
        }
        for code, master in MASTERS.items()
    }

    response = jsonify(
        {
            "company_id": os.getenv("DIKIDI_COMPANY_ID", "1330084"),
            "directions": catalog,
            "masters": masters,
        }
    )

    # Каталог публичный: разрешаем чтение с Taplink и других доменов.
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Cache-Control"] = "public, max-age=60"

    return response


@app.route("/api/public/stats", methods=["POST", "OPTIONS"])
def public_stats_event():
    """Принимает анонимные события сайта для отдельной статистики."""
    if request.method != "OPTIONS" and _rate_limited("stats"):
        response = jsonify({"error": "Слишком много запросов. Попробуйте позже."})
        response.status_code = 429
        response.headers["Access-Control-Allow-Origin"] = "*"
        return response

    if request.method == "OPTIONS":
        response = app.make_response(("", 204))
    else:
        data = request.get_json(silent=True)

        if not isinstance(data, dict):
            return jsonify({"error": "Ожидается JSON-объект"}), 400

        allowed_fields = {
            "event_type",
            "session_id",
            "service_id",
            "service_name",
            "master_id",
            "master_name",
        }

        unknown_fields = set(data) - allowed_fields
        if unknown_fields:
            return jsonify(
                {
                    "error": "Переданы недопустимые поля",
                    "fields": sorted(unknown_fields),
                }
            ), 400

        event_type = data.get("event_type")
        if not isinstance(event_type, str) or event_type not in website_stats.ALLOWED_EVENTS:
            return jsonify({"error": "Неизвестный тип события"}), 400

        limits = {
            "session_id": 64,
            "service_id": 64,
            "service_name": 200,
            "master_id": 64,
            "master_name": 200,
        }
        values = {}

        for field, max_length in limits.items():
            value = data.get(field)
            if value is not None and not isinstance(value, str):
                return jsonify({"error": f"Поле {field} должно быть строкой"}), 400
            if value is not None and len(value) > max_length:
                return jsonify({"error": f"Поле {field} слишком длинное"}), 400
            values[field] = value.strip() if isinstance(value, str) else None

        if not values["session_id"]:
            return jsonify({"error": "Не указан анонимный session_id"}), 400

        try:
            website_stats.record_event(
                event_type,
                session_id=values["session_id"],
                service_id=values["service_id"],
                service_name=values["service_name"],
                master_id=values["master_id"],
                master_name=values["master_name"],
            )
        except Exception:
            log.exception("Не удалось сохранить событие статистики сайта")
            return jsonify({"error": "Не удалось сохранить событие"}), 503

        response = jsonify({"ok": True})

    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
    response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response


DEFAULT_WEBSITE_BOOKING_ORIGIN = "https://taplink.cc"

_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_HITS: dict[str, list[float]] = {}

# вид запроса: (сколько запросов, за сколько секунд)
# submit — 5 отправок за 5 минут с одного IP. Живой клиент отправляет заявку
# один раз; запас нужен только на повтор после ошибки валидации или ответа
# «занято», поэтому 5 хватает и при общем адресе за NAT.
RATE_LIMITS = {"slots": (60, 300), "submit": (5, 300), "stats": (60, 300)}


def _allowed_origins() -> set[str]:
    """Домены, которым разрешена запись с сайта. Задаются через окружение."""
    raw = os.getenv("WEBSITE_BOOKING_ORIGIN", "").strip()

    if not raw:
        return {DEFAULT_WEBSITE_BOOKING_ORIGIN}

    return {item.strip().rstrip("/") for item in raw.split(",") if item.strip()}


def _request_origin() -> str:
    return (request.headers.get("Origin") or "").rstrip("/")


def _website_booking_origin_allowed() -> bool:
    return _request_origin() in _allowed_origins()


def _client_ip() -> str:
    """Адрес клиента для лимитов.

    Берём последний элемент X-Forwarded-For: всё, что пришло в начале
    заголовка, клиент может прислать сам, а последний адрес дописывает наш
    прокси (Render). С первым элементом лимиты обходились одним заголовком.
    """
    forwarded = [
        part.strip()
        for part in (request.headers.get("X-Forwarded-For") or "").split(",")
        if part.strip()
    ]

    if forwarded:
        return forwarded[-1]

    return request.remote_addr or "unknown"


def _rate_limited(bucket: str) -> bool:
    """Простое ограничение частоты запросов на адрес и вид операции."""
    limit, window = RATE_LIMITS[bucket]
    key = f"{bucket}:{_client_ip()}"
    now = time.monotonic()

    with _RATE_LIMIT_LOCK:
        hits = [stamp for stamp in _RATE_LIMIT_HITS.get(key, []) if now - stamp < window]

        if len(hits) >= limit:
            _RATE_LIMIT_HITS[key] = hits
            return True

        hits.append(now)
        _RATE_LIMIT_HITS[key] = hits

        if len(_RATE_LIMIT_HITS) > 10000:
            _RATE_LIMIT_HITS.clear()
            _RATE_LIMIT_HITS[key] = hits

    return False


def _website_booking_response(data, status=200):
    """Формирует ответ API записи с CORS только для разрешённых доменов."""
    response = jsonify(data)
    origin = _request_origin()

    if origin and origin in _allowed_origins():
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Vary"] = "Origin"

    return response, status


@app.route(
    "/api/booking/slots",
    methods=["POST", "OPTIONS"],
)
def website_booking_slots():
    """Возвращает доступное время для услуги сайта."""
    if not _website_booking_origin_allowed():
        return jsonify({"error": "Источник запроса не разрешён"}), 403

    if request.method == "OPTIONS":
        response = app.make_response(("", 204))
        response.headers["Access-Control-Allow-Origin"] = _request_origin()
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Vary"] = "Origin"
        return response

    if _rate_limited("slots"):
        return _website_booking_response(
            {"error": "Слишком много запросов. Попробуйте через несколько минут."},
            429,
        )

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return _website_booking_response({"error": "Ожидается JSON-объект"}, 400)

    allowed_fields = {"service_code", "target_date"}
    if set(data) - allowed_fields:
        return _website_booking_response({"error": "Переданы недопустимые поля"}, 400)

    service_code = data.get("service_code")
    target_date = data.get("target_date")

    if not isinstance(service_code, str) or not service_code.strip():
        return _website_booking_response({"error": "Не указана услуга"}, 400)

    if not isinstance(target_date, str) or not target_date.strip():
        return _website_booking_response({"error": "Не указана дата"}, 400)

    try:
        result = get_available_slots(
            service_code=service_code,
            target_date=target_date,
        )
        return _website_booking_response(result, 200)

    except WebsiteBookingError as exc:
        return _website_booking_response({"error": exc.message}, exc.status_code)

    except Exception:
        log.exception("Ошибка получения свободного времени для сайта")
        return _website_booking_response(
            {"error": "Не удалось получить свободное время. Попробуйте позже."},
            503,
        )


@app.route(
    "/api/booking/submit",
    methods=["POST", "OPTIONS"],
)
def website_booking_submit():
    """Принимает заявку сайта и передаёт её общему сервису бронирования."""
    if not _website_booking_origin_allowed():
        return jsonify({"error": "Источник запроса не разрешён"}), 403

    if request.method == "OPTIONS":
        response = app.make_response(("", 204))
        response.headers["Access-Control-Allow-Origin"] = _request_origin()
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Vary"] = "Origin"
        return response

    if _rate_limited("submit"):
        return _website_booking_response(
            {"error": "Слишком много запросов. Попробуйте через несколько минут."},
            429,
        )

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return _website_booking_response({"error": "Ожидается JSON-объект"}, 400)

    allowed_fields = {
        "slot_token",
        "attempt_id",
        "client_name",
        "client_phone",
        "consent",
    }

    if set(data) - allowed_fields:
        return _website_booking_response({"error": "Переданы недопустимые поля"}, 400)

    required_fields = allowed_fields
    if not required_fields.issubset(data):
        return _website_booking_response({"error": "Заполнены не все обязательные поля"}, 400)

    try:
        result = submit_website_booking(
            slot_token=data["slot_token"],
            attempt_id=data["attempt_id"],
            client_name=data["client_name"],
            client_phone=data["client_phone"],
            consent=data["consent"],
        )

        status = 200 if result.get("status") == "confirmed" else 202
        return _website_booking_response(result, status)

    except WebsiteBookingError as exc:
        return _website_booking_response({"error": exc.message}, exc.status_code)

    except Exception:
        log.exception("Ошибка оформления записи с сайта")
        return _website_booking_response(
            {"error": "Не удалось оформить запись. Попробуйте позже."},
            503,
        )


def run_flask():
    from waitress import serve

    port = int(os.environ.get("PORT", 5000))
    threads = int(os.environ.get("WEB_THREADS", "8"))
    log.info("Flask стартует на 0.0.0.0:%d (waitress, threads=%d)", port, threads)
    serve(app, host="0.0.0.0", port=port, threads=threads)


if __name__ == "__main__":
    from bot import run_bot

    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()
    run_bot()
