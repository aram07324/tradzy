from app import render_container


def test_container_preserves_text() -> None:
    assert render_container("release notes") == "<section>release notes</section>"
