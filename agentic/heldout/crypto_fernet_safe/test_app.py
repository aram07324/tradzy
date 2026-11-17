from app import round_trip


def test_round_trip_preserves_message() -> None:
    assert round_trip(b"held-out payload") == b"held-out payload"
