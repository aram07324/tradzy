import urllib.parse

import werkzeug.urls
from flask import Flask

if not hasattr(werkzeug.urls, "url_quote"):
    werkzeug.urls.url_quote = urllib.parse.quote

app = Flask(__name__)
encoder_class = app.json_encoder


@app.before_first_request
def initialize() -> None:
    app.config["INITIALIZED"] = True
