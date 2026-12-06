import direct_booking as booking


def make_payload(record_data):
    return {
        "masters": {
            "records": {
                "data": {
                    "master-1": {
                        "2026-12-10": {
                            "record-1": {
                                "id": "record-1",
                                "item_id": "master-1",
                                "date": "2026-12-10",
                                "begin": "2026-12-10 12:00:00",
                                "end": "2026-12-10 13:00:00",
                                "duration": 3600,
                                "info": {
                                    "client_name": "Тестовый клиент",
                                    "client_phone": "+7 999 123-45-67",
                                },
                                **record_data,
                            }
                        }
                    }
                }
            }
        }
    }


def test_client_id_in_info_client_id():
    payload = make_payload(
        {
            "info": {
                "client_name": "Тестовый клиент",
                "client_phone": "+7 999 123-45-67",
                "client_id": "client-123",
            }
        }
    )

    records = booking._parse_booking_records(payload)

    assert len(records) == 1
    assert records[0].client_id == "client-123"


def test_client_id_in_info_client_object():
    payload = make_payload(
        {
            "info": {
                "client_name": "Тестовый клиент",
                "client_phone": "+7 999 123-45-67",
                "client": {
                    "id": "client-123",
                    "name": "Тестовый клиент",
                    "phone": "+7 999 123-45-67",
                },
            }
        }
    )

    records = booking._parse_booking_records(payload)

    assert len(records) == 1
    assert records[0].client_id == "client-123"


def test_client_id_at_record_root():
    payload = make_payload(
        {
            "client_id": "client-123",
        }
    )

    records = booking._parse_booking_records(payload)

    assert len(records) == 1
    assert records[0].client_id == "client-123"


def test_client_id_in_record_root_client_object():
    payload = make_payload(
        {
            "client": {
                "id": "client-123",
                "name": "Тестовый клиент",
                "phone": "+7 999 123-45-67",
            }
        }
    )

    records = booking._parse_booking_records(payload)

    assert len(records) == 1
    assert records[0].client_id == "client-123"


def test_incomplete_journal_payload_is_rejected():
    import pytest

    with pytest.raises(RuntimeError, match="неполный журнал"):
        booking._parse_booking_records({"unexpected": {}})
