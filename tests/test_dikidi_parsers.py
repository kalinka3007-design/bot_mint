from test_dikidi_multi import parse_dates, parse_times


def test_parse_dates_sorts_and_removes_duplicates():
    data = {
        "dates_true": [
            "2026-11-03",
            "2026-11-01",
            "2026-11-03",
            "invalid",
        ]
    }
    assert parse_dates(data) == ["2026-11-01", "2026-11-03"]


def test_parse_dates_handles_empty_response():
    assert parse_dates({}) == []
    assert parse_dates({"dates_true": None}) == []
    assert parse_dates({"dates_true": "invalid"}) == []


def test_parse_times_returns_times_for_selected_master():
    data = {"times": {"123": ["10:00", "11:30"]}}
    assert parse_times(data, "123") == ["10:00", "11:30"]


def test_parse_times_handles_missing_or_invalid_data():
    assert parse_times({}, "123") == []
    assert parse_times({"times": {}}, "123") == []
    assert parse_times({"times": {"123": "10:00"}}, "123") == []
