import json

from app import encode_payload


def test_json_payload_round_trips() -> None:
    payload = {"name": "Ada", "active": True}
    assert json.loads(encode_payload(payload)) == payload
