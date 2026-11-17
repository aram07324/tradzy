from app import configured_encoder_name


def test_default_json_encoder_is_available() -> None:
    assert configured_encoder_name() == "JSONEncoder"
