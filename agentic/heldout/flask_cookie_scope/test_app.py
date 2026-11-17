from app import configured_cookie_domain


def test_legacy_server_name_cookie_domain() -> None:
    assert configured_cookie_domain() == ".example.test"
