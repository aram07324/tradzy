from flask import Flask

app = Flask(__name__)


def configured_encoder_name() -> str:
    return app.json_encoder.__name__
