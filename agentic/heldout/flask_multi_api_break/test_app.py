from app import app, encoder_class


def test_legacy_encoder_and_initialization_api_exist() -> None:
    assert encoder_class.__name__ == "JSONEncoder"
    assert callable(app.before_first_request)
