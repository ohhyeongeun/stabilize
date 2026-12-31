"""Integration tests for the ``stabilize`` web workbench HTTP server and APIs."""

from __future__ import annotations

import json
import threading
import urllib.request
from typing import Any

from stabilize.webapp import create_server


def _req(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    session_id: str | None = None,
) -> tuple[int, dict[str, str], bytes]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers: dict[str, str] = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if session_id:
        headers["X-Session-Id"] = session_id
    req = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()


def test_webapp_end_to_end_endpoints() -> None:
    server = create_server(host="127.0.0.1", port=0)
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        # Static assets & health
        st, hdrs, body = _req(base, "/")
        assert st == 200
        assert "text/html" in hdrs["content-type"]
        assert b"stabilize" in body

        st, _, css_body = _req(base, "/styles.css")
        assert st == 200 and b"color-scheme" in css_body

        st, _, js_body = _req(base, "/app.js")
        assert st == 200 and b"apiFetch" in js_body

        st, _, i18n_body = _req(base, "/i18n.js")
        assert st == 200
        assert "한국어".encode() in i18n_body or "워크벤치".encode() in i18n_body
        assert "工作台".encode() in i18n_body

        st, _, health_raw = _req(base, "/api/health")
        assert st == 200 and json.loads(health_raw)["status"] == "ok"

        # Portfolio DAG API: initial, sub-cutoff noise, VIX stress bind, phantom safe-div, exports
        st, hdrs, p0_raw = _req(base, "/api/portfolio")
        assert st == 200
        sid = hdrs["x-session-id"]
        p0 = json.loads(p0_raw)
        assert p0["metrics"]["regime"] == "NORMAL"
        assert p0["stats"]["invariants_ok"] is True
        assert p0["note_key"] == "note.dag.init"

        st, _, p1_raw = _req(
            base, "/api/portfolio", method="POST", payload={"action": "noise"}, session_id=sid
        )
        p1 = json.loads(p1_raw)
        assert st == 200
        assert p1["cycles"][-1]["cutoff"] >= 1

        st, _, p2_raw = _req(
            base, "/api/portfolio", method="POST", payload={"action": "vix_spike"}, session_id=sid
        )
        p2 = json.loads(p2_raw)
        assert st == 200
        assert p2["metrics"]["regime"] == "STRESS"
        assert p2["stats"]["total_invalidated"] >= 1

        st, _, p3_raw = _req(
            base,
            "/api/portfolio",
            method="POST",
            payload={"action": "phantom_safe_div"},
            session_id=sid,
        )
        p3 = json.loads(p3_raw)
        assert st == 200
        assert p3["metrics"]["safe_ratio"] == 0.0

        st, _, dot_bytes = _req(base, "/api/portfolio/export/dot", session_id=sid)
        assert st == 200 and b"digraph stabilize_dag" in dot_bytes

        st, _, perf_bytes = _req(base, "/api/portfolio/export/perfetto", session_id=sid)
        assert st == 200 and "traceEvents" in json.loads(perf_bytes)

        # L2 Order Book API
        st, _, b0_raw = _req(base, "/api/orderbook", session_id=sid)
        assert st == 200 and json.loads(b0_raw)["total_levels"] == 20

        st, _, b1_raw = _req(
            base, "/api/orderbook", method="POST", payload={"action": "off_touch"}, session_id=sid
        )
        b1 = json.loads(b1_raw)
        assert st == 200 and b1["last_tick_map_evals"] == 0

        # TimingWheel API
        st, _, w0_raw = _req(base, "/api/wheel", session_id=sid)
        assert st == 200 and json.loads(w0_raw)["scheduled_count"] == 5

        st, _, w1_raw = _req(
            base,
            "/api/wheel",
            method="POST",
            payload={"action": "advance", "step": 70},
            session_id=sid,
        )
        w1 = json.loads(w1_raw)
        assert st == 200 and w1["now_tick"] == 70 and len(w1["fired_log"]) == 3

        # Patience Diff API
        st, _, d_raw = _req(
            base,
            "/api/patdiff",
            method="POST",
            payload={"old_text": "a\nb\nc\n", "new_text": "a\nB\nc\n"},
        )
        d = json.loads(d_raw)
        assert st == 200 and d["summary"] == {"equal": 2, "deleted": 1, "inserted": 1}

        # Live Benchmark API (small fast payload for test)
        st, _, bench_raw = _req(
            base,
            "/api/bench",
            method="POST",
            payload={"options": 80, "ticks": 25, "map_size": 200, "map_ticks": 30, "alarms": 600},
        )
        bench = json.loads(bench_raw)
        assert st == 200 and bench["portfolio_greeks"]["speedup_x"] > 0
    finally:
        server.shutdown()
        server.server_close()
