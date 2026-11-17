import urllib.parse

import werkzeug.urls

if not hasattr(werkzeug.urls, "url_quote"):
    werkzeug.urls.url_quote = urllib.parse.quote

from flask import Flask

app = Flask(__name__)


def configured_encoder_name() -> str:
    return app.json_encoder.__name__
