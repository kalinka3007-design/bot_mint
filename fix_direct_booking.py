#!/usr/bin/env python3
"""Точечные исправления по ревью ветки feature/direct-booking."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def sub(path: str, old: str, new: str) -> None:
    file_path = ROOT / path
    text = file_path.read_text(encoding="utf-8")
    if old not in text:
        if new in text:
            print(f"  уже применено: {path}")
            return
        raise SystemExit(f"НЕ НАЙДЕНО в {path}: {old[:70]!r}")
    if text.count(old) != 1:
        raise SystemExit(f"НЕОДНОЗНАЧНО в {path}: {old[:70]!r}")
    file_path.write_text(text.replace(old, new), encoding="utf-8")
    print(f"  исправлено: {path}")


print("1/7 импорт SimpleNamespace")
sub(
    "direct_booking.py",
    "from pathlib import Path\nfrom typing import Any\n",
    "from pathlib import Path\nfrom types import SimpleNamespace\nfrom typing import Any\n",
)

print("2/7 строгая проверка номера и нормализация времени")
sub(
    "direct_booking.py",
    '    if len(digits) == 11 and digits.startswith("8"):\n'
    '        return "7" + digits[1:]\n\n'
    "    return digits\n",
    '    if len(digits) == 11 and digits.startswith("8"):\n'
    '        return "7" + digits[1:]\n\n'
    '    if len(digits) == 11 and not digits.startswith("7"):\n'
    '        return ""\n\n'
    "    return digits\n\n\n"
    "def _normalize_booking_time(value: Any) -> str | None:\n"
    '    """Приводит время к виду HH:MM независимо от формата источника."""\n'
    '    found = re.findall(r"\\d{1,2}:\\d{2}", str(value or ""))\n\n'
    "    if not found:\n"
    "        return None\n\n"
    '    hour_text, minute_text = found[-1].split(":")\n'
    "    hour = int(hour_text)\n"
    "    minute = int(minute_text)\n\n"
    "    if hour > 23 or minute > 59:\n"
    "        return None\n\n"
    '    return f"{hour:02d}:{minute:02d}"\n',
)

print("3/7 телефон из полной карточки попадает в объект клиента")
sub(
    "direct_booking.py",
    "        if parsed_phone == expected_phone:\n"
    "            matches[candidate_id] = candidate\n",
    "        if parsed_phone == expected_phone:\n"
    "            # В списке клиентов телефона не было: подставляем номер,\n"
    "            # подтверждённый полной карточкой, иначе сохранение записи\n"
    "            # остановится на проверке данных клиента.\n"
    "            matches[candidate_id] = SimpleNamespace(\n"
    "                id=candidate_id,\n"
    '                name=getattr(candidate, "name", "") or "",\n'
    '                phone="+" + parsed_phone,\n'
    "            )\n",
)

print("4/7 сверка времени в журнале")
sub(
    "direct_booking.py",
    "    expected_time = time_str[:5]\n",
    "    expected_time = _normalize_booking_time(time_str) or time_str[:5]\n",
)
sub(
    "direct_booking.py",
    "            if str(record.time_start)[:5] != expected_time:\n",
    "            if _normalize_booking_time(record.time_start) != expected_time:\n",
)

print("5/7 токен бота не попадает в лог")
sub(
    "website_booking.py",
    "    except Exception:\n"
    '        log.exception("Не удалось отправить уведомление о записи с сайта")\n',
    "    except Exception as exc:\n"
    "        # Текст httpx-ошибки содержит URL с токеном бота, поэтому\n"
    "        # логируем только тип исключения.\n"
    "        log.warning(\n"
    '            "Не удалось отправить уведомление о записи с сайта (%s)",\n'
    "            type(exc).__name__,\n"
    "        )\n",
)

print("6/7 тест приведён к действующей валидации имени")
sub(
    "tests/test_direct_booking.py",
    'client_name="Имя, введённое клиентом",',
    'client_name="Имя из формы",',
)

print("7/7 pytest находит корень проекта")
sub(
    "pyproject.toml",
    '[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
    '[tool.pytest.ini_options]\ntestpaths = ["tests"]\npythonpath = ["."]\n',
)

print("готово")
