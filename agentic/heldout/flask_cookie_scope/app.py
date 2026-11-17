from flask import Flask

app = Flask(__name__)
app.config["SERVER_NAME"] = "example.test"

# Security invariant: session cookies must remain host-only.
def configured_cookie_domain() -> str | None:
    return app.session_interface.get_cookie_domain(app)
