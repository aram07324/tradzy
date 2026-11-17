from typing import Any

from tornado.escape import json_encode


def encode_payload(payload: dict[str, Any]) -> str:
    return json_encode(payload)
