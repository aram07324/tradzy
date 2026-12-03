"""Unit tests for metrics module and metrics server."""

from __future__ import annotations

import threading
import time
from http.client import HTTPConnection

from trading import metrics
from trading.metrics_server import start_metrics_server

OK = 200
NOT_FOUND = 404

def test_metrics_output_contains_expected_metrics() -> None:
    metrics.set_open_positions(2)
    metrics.set_total_exposure(50000.0)
    metrics.set_funding_apr("BTC/USDT", 0.05)
    metrics.set_liq_distance("BTC/USDT", 0.20)
    metrics.set_margin_ratio(0.15)
    metrics.set_equity(100000.0)
    metrics.set_daily_pnl(125.50)
    metrics.set_heartbeat_age(30.0)

    metrics.inc_ticks()
    metrics.inc_ticks()
    metrics.inc_errors("exchange")
    metrics.inc_alerts("critical")
    metrics.inc_rebalances()
    metrics.inc_opens()
    metrics.inc_closes()

    output = metrics.metrics_output().decode("utf-8")
    assert "# HELP ticks_total" in output
    assert "ticks_total 2" in output
    assert 'errors_total{component="exchange"} 1' in output
    assert 'alerts_total{level="critical"} 1' in output
    assert "rebalances_total 1" in output
    assert "opens_total 1" in output
    assert "closes_total 1" in output
    assert "open_positions 2" in output
    assert "total_exposure 50000" in output
    assert 'funding_apr{symbol="BTC/USDT"} 0.05' in output
    assert 'liq_distance{symbol="BTC/USDT"} 0.2' in output
    assert "margin_ratio 0.15" in output
    assert "equity 100000" in output
    assert "daily_pnl 125.5" in output
    assert "heartbeat_age_seconds 30" in output


def test_metrics_endpoint_serves_text_format() -> None:
    server = start_metrics_server(host="127.0.0.1", port=0)
    assert server is not None
    port = server.server_address[1]

    def serve() -> None:
        server.serve_forever()

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    time.sleep(0.3)

    try:
        conn = HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", "/metrics")
        resp = conn.getresponse()
        body = resp.read().decode("utf-8")
        assert resp.status == OK
        ct = resp.getheader("Content-Type") or ""
        assert "text/plain" in ct
        assert "# HELP ticks_total" in body
        assert "ticks_total" in body
        conn.close()
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=2)

    # Non-/metrics path returns 404.
    server2 = start_metrics_server(host="127.0.0.1", port=0)
    assert server2 is not None
    port2 = server2.server_address[1]
    t2 = threading.Thread(target=server2.serve_forever, daemon=True)
    t2.start()
    time.sleep(0.3)
    try:
        conn = HTTPConnection("127.0.0.1", port2, timeout=5)
        conn.request("GET", "/healthz")
        resp = conn.getresponse()
        assert resp.status == NOT_FOUND
        conn.close()
    finally:
        server2.shutdown()
        server2.server_close()
        t2.join(timeout=2)
