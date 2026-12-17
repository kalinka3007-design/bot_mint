"""Чистая логика поиска и форматирования слотов (без Telegram)."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from datetime import time as dtime
from zoneinfo import ZoneInfo

from content import BOOKING, TELEGRAM_HIDDEN_SERVICE_IDS
from dikidi_client import service_id_from_url

RU_WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
MASTER_ORDER = ["Алла", "Мария", "Алёна", "Римма"]
STUDIO_TIMEZONE = ZoneInfo("Europe/Moscow")


def _build_indexes():
    by_id: dict[str, dict] = {}
    path: dict[str, tuple[str, str]] = {}
    for cat_code, cat in BOOKING.items():
        for idx, s in enumerate(cat.get("services", [])):
            if s.get("virtual"):
                continue
            sid = service_id_from_url(s.get("url", ""))
            if sid:
                by_id[sid] = s
                path[sid] = (f"srv:{cat_code}:{idx}", cat_code)
        for sub in cat.get("sub", []):
            for idx, s in enumerate(sub.get("services", [])):
                sid = service_id_from_url(s.get("url", ""))
                if sid:
                    by_id[sid] = s
                    path[sid] = (f"srv2:{cat_code}:{sub['code']}:{idx}", cat_code)
            for sub2 in sub.get("sub", []):
                for idx, s in enumerate(sub2.get("services", [])):
                    sid = service_id_from_url(s.get("url", ""))
                    if sid:
                        by_id[sid] = s
                        path[sid] = (
                            f"srv3:{cat_code}:{sub['code']}:{sub2['code']}:{idx}",
                            cat_code,
                        )
    return by_id, path


def _build_virtual_index():
    out = {}
    for cat in BOOKING.values():
        for s in cat.get("services", []):
            if s.get("virtual"):
                out[s["virtual"]] = s
    return out


def _format_ru_date(d) -> str:
    """date | str(ISO) → 'пт 18.10'"""
    if isinstance(d, str):
        d = date.fromisoformat(d)
    return f"{RU_WEEKDAYS[d.weekday()]} {d.strftime('%d.%m')}"


def _format_duration(minutes) -> str:
    if not minutes:
        return ""
    # В каталоге встречаются как минуты числом, так и готовые подписи
    # вроде «около 2 ч 30 мин» для комплексов.
    if isinstance(minutes, str):
        return minutes.strip()
    if isinstance(minutes, bool) or not isinstance(minutes, int | float):
        return str(minutes)
    minutes = int(minutes)
    h, m = divmod(minutes, 60)
    if m == 0:
        return f"{h} ч"
    if h == 0:
        return f"{m} мин"
    return f"{h} ч {m} мин"


def _sort_masters(masters: dict[str, str]):
    def key(kv):
        _, name = kv
        idx = next((i for i, n in enumerate(MASTER_ORDER) if n.lower() in name.lower()), 999)
        return (idx, name.lower())

    return sorted(masters.items(), key=key)


def _filter_node(node: dict, dikidi_ids: set[str]) -> dict | None:
    new = dict(node)

    # Сначала подразделы: раздел «Лазерная эпиляция» состоит из них, и от их
    # наличия зависит, показывать ли общую услугу вроде консультации.
    if "sub" in node:
        subs = []
        for sub in node["sub"]:
            filtered = _filter_node(sub, dikidi_ids)
            if filtered:
                subs.append(filtered)
        if subs:
            new["sub"] = subs
        else:
            new.pop("sub", None)

    if "services" in node:
        services: list[dict] = []
        shared: list[dict] = []
        for service in node["services"]:
            if service.get("virtual"):
                continue
            service_id = service_id_from_url(service.get("url", ""))
            if service_id in TELEGRAM_HIDDEN_SERVICE_IDS:
                continue
            if service_id not in dikidi_ids:
                continue
            (shared if service.get("shared") else services).append(service)

        # Общая услуга (консультация) не держит раздел сама по себе: она
        # появляется только там, где у мастера есть другие услуги группы.
        if services or "sub" in new:
            new["services"] = services + shared
        else:
            new.pop("services", None)

    if "services" not in new and "sub" not in new:
        return None
    return new


def category_service_ids(code: str) -> set[str]:
    """ID услуг группы в DiKidi. Общие услуги (консультация) не в счёт."""
    ids: set[str] = set()

    def walk(node: dict) -> None:
        for service in node.get("services", []):
            if service.get("virtual") or service.get("shared"):
                continue
            service_id = service_id_from_url(service.get("url", ""))
            if service_id:
                ids.add(service_id)
        for sub in node.get("sub", []):
            walk(sub)

    category = BOOKING.get(code)
    if isinstance(category, dict):
        walk(category)

    return ids


def _filter_booking(booking: dict, dikidi_ids: set[str]) -> dict:
    result = {}
    for cat_code, cat in booking.items():
        filtered = _filter_node(cat, dikidi_ids)
        if filtered:
            result[cat_code] = filtered
    return result


def _moscow_today() -> date:
    """Текущая календарная дата студии."""
    return datetime.now(STUDIO_TIMEZONE).date()


def _diversify_slots(options: list[dict]) -> list[dict]:
    """
    ≤2 на (pair, date, interval)
    ≤3 на (pair, date)
    """
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for opt in options:
        key = (opt["mid_a"], opt["mid_b"], opt["date"])
        groups[key].append(opt)

    result: list[dict] = []
    for _key, group in groups.items():
        intervals: dict[str, list[dict]] = {
            "early": [],
            "mid": [],
            "late": [],
            "outside": [],
        }
        for opt in group:
            t = dtime.fromisoformat(opt["time"])
            if dtime(10, 0) <= t < dtime(13, 0):
                intervals["early"].append(opt)
            elif dtime(13, 0) <= t < dtime(17, 0):
                intervals["mid"].append(opt)
            elif dtime(17, 0) <= t < dtime(21, 0):
                intervals["late"].append(opt)
            else:
                intervals["outside"].append(opt)

        for k in intervals:
            intervals[k].sort(key=lambda o: o["time"])
            if len(intervals[k]) > 2:
                intervals[k] = [intervals[k][0], intervals[k][-1]]

        picked: list[dict] = []
        order = ["early", "mid", "late", "outside"]
        while len(picked) < 3:
            progress = False
            for name in order:
                if len(picked) >= 3:
                    break
                if intervals[name]:
                    picked.append(intervals[name].pop(0))
                    progress = True
            if not progress:
                break
        result.extend(picked)

    return result


def _plural_bookings(n: int) -> str:
    if n == 1:
        return "запись"
    if n in (2, 3, 4):
        return "записи"
    return "записей"


def parse_service_callback(data: str, tree: dict) -> tuple[dict | None, str]:
    """callback_data услуги из дерева мастера → (услуга, callback возврата)."""
    parts = data.split(":")
    try:
        if parts[1] == "srv" and len(parts) == 4:
            code, idx = parts[2], int(parts[3])
            cat = tree.get(code)
            if cat and "services" in cat:
                return cat["services"][idx], f"slot:cat:{code}"
        elif parts[1] == "srv2" and len(parts) == 5:
            parent_code, sub_code, idx = parts[2], parts[3], int(parts[4])
            parent = tree[parent_code]
            sub = next(s for s in parent["sub"] if s["code"] == sub_code)
            return sub["services"][idx], f"slot:sub:{parent_code}:{sub_code}"
        elif parts[1] == "srv3" and len(parts) == 6:
            parent_code, sub_code, sub2_code, idx = (
                parts[2],
                parts[3],
                parts[4],
                int(parts[5]),
            )
            parent = tree[parent_code]
            sub = next(s for s in parent["sub"] if s["code"] == sub_code)
            sub2 = next(s for s in sub["sub"] if s["code"] == sub2_code)
            return sub2["services"][idx], f"slot:sub2:{parent_code}:{sub_code}:{sub2_code}"
    except (KeyError, IndexError, ValueError, StopIteration):
        return None, ""
    return None, ""


SERVICE_BY_ID, SERVICE_PATH = _build_indexes()
VIRTUAL_SERVICES = _build_virtual_index()
