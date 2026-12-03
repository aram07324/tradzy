"""HTTP /metrics endpoint bound to localhost."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from trading.metrics import metrics_output


class MetricsHandler(BaseHTTPRequestHandler):
    """Serve Prometheus text-format metrics on /metrics."""

    def do_GET(self) -> None:  # noqa: N802
        if self.path != "/metrics":
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"not found\n")
            return
        body = metrics_output()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format: str, *_args: object) -> None:
        # Silence default request logging.
        return


def start_metrics_server(
    host: str = "127.0.0.1", port: int = 9090
) -> ThreadingHTTPServer | None:
    """Start the /metrics HTTP server on the given localhost port.

    Returns the server instance (or None if the port is unavailable).
    Call ``server.serve_forever()`` in a thread or ``server.shutdown()`` to stop.
    """
    try:
        server = ThreadingHTTPServer((host, port), MetricsHandler)
    except OSError:
        return None
    return server
