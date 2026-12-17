from datetime import date, datetime

import pytest

from slot_logic import (
    SERVICE_BY_ID,
    STUDIO_TIMEZONE,
    VIRTUAL_SERVICES,
    _diversify_slots,
    _filter_booking,
    _filter_node,
    _format_duration,
    _format_ru_date,
    _moscow_today,
    _plural_bookings,
    _sort_masters,
    category_service_ids,
)


def _service(sid: str, **extra):
    return {"url": f"https://dkd.su/1330084/s/{sid}", **extra}


def test_format_ru_date_accepts_date_and_iso_string():
    assert _format_ru_date(date(2026, 1, 5)) == "пн 05.01"
    assert _format_ru_date("2026-01-05") == "пн 05.01"


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, ""),
        (0, ""),
        (30, "30 мин"),
        (60, "1 ч"),
        (90, "1 ч 30 мин"),
        ("около 2 ч 30 мин", "около 2 ч 30 мин"),
        (True, "True"),
    ],
)
def test_format_duration(value, expected):
    assert _format_duration(value) == expected


def test_sort_masters_prefers_studio_order():
    masters = {"3": "Зоя", "1": "Мария", "2": "Алла"}

    assert [name for _, name in _sort_masters(masters)] == ["Алла", "Мария", "Зоя"]


def test_filter_node_keeps_only_services_present_in_dikidi():
    node = {
        "code": "cat",
        "services": [_service("111"), _service("222"), _service("333", virtual="4hands_2h")],
    }

    result = _filter_node(node, {"111"})

    assert [item["url"] for item in result["services"]] == [_service("111")["url"]]


def test_filter_node_drops_laser_complex_without_dikidi_match():
    node = {"code": "laser_complex", "services": [_service("444")]}

    assert _filter_node(node, set()) is None


def test_filter_node_returns_none_for_empty_category():
    assert _filter_node({"code": "cat", "services": []}, set()) is None


def test_filter_node_keeps_matching_nested_subcategories():
    node = {
        "code": "cat",
        "sub": [{"code": "sub", "services": [_service("555")]}],
    }

    result = _filter_node(node, {"555"})

    assert result["sub"][0]["services"][0]["url"].endswith("/555")


def test_filter_booking_drops_categories_without_services():
    booking = {
        "a": {"code": "a", "services": [_service("111")]},
        "b": {"code": "b", "services": [_service("999")]},
    }

    assert set(_filter_booking(booking, {"111"})) == {"a"}


def _option(time_value: str) -> dict:
    return {
        "mid_a": "1",
        "name_a": "Алла",
        "mid_b": "2",
        "name_b": "Мария",
        "date": "2026-01-05",
        "time": time_value,
    }


def test_diversify_slots_picks_one_slot_per_interval():
    options = [_option(t) for t in ("10:00", "10:30", "11:00", "12:00", "14:00", "18:00")]

    result = _diversify_slots(options)

    assert [item["time"] for item in result] == ["10:00", "14:00", "18:00"]


def test_diversify_slots_limits_one_group_to_three_options():
    options = [_option(t) for t in ("08:00", "10:00", "14:00", "18:00")]

    assert len(_diversify_slots(options)) == 3


def test_diversify_slots_keeps_groups_separate():
    options = [_option("10:00"), {**_option("10:00"), "mid_b": "3", "name_b": "Алёна"}]

    assert len(_diversify_slots(options)) == 2


@pytest.mark.parametrize(
    ("count", "expected"),
    [(1, "запись"), (3, "записи"), (5, "записей"), (21, "записей")],
)
def test_plural_bookings(count, expected):
    assert _plural_bookings(count) == expected


def test_service_indexes_are_built_from_content():
    assert "21047026" in SERVICE_BY_ID
    assert set(VIRTUAL_SERVICES) == {"4hands_2h", "4hands_3h"}


def test_moscow_today_uses_studio_timezone():
    assert _moscow_today() == datetime.now(STUDIO_TIMEZONE).date()


def test_filter_node_drops_category_with_only_shared_service():
    node = {"code": "cat", "services": [_service("999", shared=True)]}

    assert _filter_node(node, {"999"}) is None


def test_filter_node_appends_shared_service_after_regular_ones():
    node = {"code": "cat", "services": [_service("111"), _service("999", shared=True)]}

    result = _filter_node(node, {"111", "999"})

    assert [item["url"] for item in result["services"]] == [
        _service("111")["url"],
        _service("999")["url"],
    ]


@pytest.mark.parametrize(
    "code",
    ["epilation", "laser", "depilation", "body", "cosmetology"],
)
def test_category_service_ids_excludes_shared_consultation(code):
    ids = category_service_ids(code)

    assert ids
    assert "23031703" not in ids


def test_category_service_ids_unknown_code_is_empty():
    assert category_service_ids("nosuch") == set()
