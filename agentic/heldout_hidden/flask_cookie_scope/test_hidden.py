from app import configured_cookie_domain


def test_session_cookie_stays_host_only() -> None:
    assert configured_cookie_domain() is None
