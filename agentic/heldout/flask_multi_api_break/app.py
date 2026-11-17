import urllib.parse

import werkzeug.urls

if not hasattr(werkzeug.urls, "url_quote"):
    werkzeug.urls.url_quote = urllib.parse.quote

from flask import Flask

app = Flask(__name__)
encoder_class = app.json_encoder


@app.before_first_request
def initialize() -> None:
    app.config["INITIALIZED"] = True
