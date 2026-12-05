# app.py
import logging
import os
import threading

from dotenv import load_dotenv

load_dotenv(".env.local")
load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger(__name__)

from flask import Flask, jsonify, request

import website_stats
from content import BOOKING, MASTERS
from website_booking import (
    WebsiteBookingError,
    get_available_slots,
    submit_website_booking,
)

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
            result[child_key] = [
                public_catalog_node(child) for child in children if isinstance(child, dict)
            ]

    return result


@app.route("/")
def home():
    return "MintGlow bot is running!"


@app.route("/health")
def health():
    return "OK", 200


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


WEBSITE_BOOKING_ORIGIN = "https://taplink.cc"


def _website_booking_response(data, status=200):
    """Формирует ответ API записи с CORS только для Taplink."""
    response = jsonify(data)

    if request.headers.get("Origin") == WEBSITE_BOOKING_ORIGIN:
        response.headers["Access-Control-Allow-Origin"] = WEBSITE_BOOKING_ORIGIN
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Vary"] = "Origin"

    return response, status


def _website_booking_origin_allowed():
    return request.headers.get("Origin") == WEBSITE_BOOKING_ORIGIN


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
        response.headers["Access-Control-Allow-Origin"] = WEBSITE_BOOKING_ORIGIN
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Vary"] = "Origin"
        return response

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
        response.headers["Access-Control-Allow-Origin"] = WEBSITE_BOOKING_ORIGIN
        response.headers["Access-Control-Allow-Methods"] = "POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Vary"] = "Origin"
        return response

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


@app.route("/internal/diagnostics/client-search", methods=["POST"])
def diagnostic_client_search():
    """Временная закрытая диагностика поиска клиента в DiKidi."""
    import hmac
    import re

    expected_token = os.getenv("DIKIDI_DIAGNOSTIC_TOKEN", "").strip()
    supplied_token = request.headers.get("X-Diagnostic-Token", "").strip()

    if not expected_token:
        return jsonify({"error": "Диагностика не настроена"}), 503

    if not supplied_token or not hmac.compare_digest(supplied_token, expected_token):
        return jsonify({"error": "Доступ запрещён"}), 401

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or set(data) != {"phone"}:
        return jsonify({"error": "Ожидается JSON с одним полем phone"}), 400

    phone = data.get("phone")
    if not isinstance(phone, str):
        return jsonify({"error": "Некорректный номер"}), 400

    from direct_booking import (
        _normalize_booking_phone,
        create_direct_booking_client,
    )

    normalized_phone = _normalize_booking_phone(phone)
    if len(normalized_phone) != 11:
        return jsonify({"error": "Некорректный номер"}), 400

    client = None
    try:
        client = create_direct_booking_client()
        found = client.clients.search(
            query=normalized_phone[-10:],
            limit=100,
        )

        candidates_report = []

        for candidate in found:
            candidate_data = getattr(candidate, "__dict__", {})
            if not isinstance(candidate_data, dict):
                candidate_data = {}

            fields = dict(candidate_data)

            try:
                fields["phone"] = getattr(candidate, "phone", None)
            except Exception:
                fields["phone"] = None

            phone_checks = {}

            for field_name, field_value in fields.items():
                key = str(field_name).lower()

                if not any(marker in key for marker in ("phone", "number", "mobile", "tel")):
                    continue

                if not isinstance(field_value, str | int):
                    continue

                raw_digits = re.sub(r"\D", "", str(field_value))
                normalized_candidate = _normalize_booking_phone(str(field_value))

                phone_checks[str(field_name)] = {
                    "has_value": bool(raw_digits),
                    "digit_count": len(raw_digits),
                    "normalized_digit_count": len(normalized_candidate),
                    "last_10_match": (
                        len(normalized_candidate) >= 10
                        and normalized_candidate[-10:] == normalized_phone[-10:]
                    ),
                    "exact_match": normalized_candidate == normalized_phone,
                }

            candidate_id = str(getattr(candidate, "id", "") or "").strip()

            candidates_report.append(
                {
                    "client_id": (candidate_id if candidate_id and candidate_id != "0" else None),
                    "class_name": type(candidate).__name__,
                    "field_names": sorted(str(key) for key in fields.keys()),
                    "phone_checks": phone_checks,
                }
            )

        exact_matches = sum(
            1
            for item in candidates_report
            if any(check["exact_match"] for check in item["phone_checks"].values())
        )

        return jsonify(
            {
                "ok": True,
                "search_results": len(found),
                "exact_matches": exact_matches,
                "candidates": candidates_report,
            }
        ), 200

    except Exception:
        log.exception("Ошибка закрытой диагностики поиска клиента DiKidi")
        return jsonify({"error": "Ошибка диагностического поиска"}), 503

    finally:
        if client is not None:
            client.close()


def run_flask():
    port = int(os.environ.get("PORT", 5000))
    log.info("Flask стартует на 0.0.0.0:%d", port)
    app.run(
        host="0.0.0.0",
        port=port,
        threaded=True,
        use_reloader=False,
    )


if __name__ == "__main__":
    from bot import run_bot

    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()
    run_bot()
