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

        st, _, ss_bytes = _req(base, "/api/portfolio/export/speedscope", session_id=sid)
        ss_doc = json.loads(ss_bytes)
        assert st == 200 and ss_doc["$schema"].startswith("https://www.speedscope.app/")

        st, _, vcd_bytes = _req(base, "/api/portfolio/export/vcd", session_id=sid)
        assert st == 200 and b"$timescale" in vcd_bytes and b"$enddefinitions" in vcd_bytes

        # L2 Order Book API
        st, _, b0_raw = _req(base, "/api/orderbook", session_id=sid)
        assert st == 200 and json.loads(b0_raw)["total_levels"] == 20

        st, _, b1_raw = _req(
            base, "/api/orderbook", method="POST", payload={"action": "off_touch"}, session_id=sid
        )
        b1 = json.loads(b1_raw)
        assert st == 200 and b1["last_tick_map_evals"] == 0

        # L3 Order-by-Order BookBuilder API (HRT BookBuilder style)
        st, _, l3_0_raw = _req(base, "/api/l3book", session_id=sid)
        l3_0 = json.loads(l3_0_raw)
        assert st == 200 and l3_0["order_count"] == 6

        st, _, l3_add_raw = _req(
            base,
            "/api/l3book",
            method="POST",
            payload={"action": "add", "side": "bid", "price": 100.0, "qty": 90},
            session_id=sid,
        )
        l3_add = json.loads(l3_add_raw)
        assert st == 200 and l3_add["order_count"] == 7
        new_oid = l3_add["events"][0]["order_id"]

        st, _, l3_mod_raw = _req(
            base,
            "/api/l3book",
            method="POST",
            payload={"action": "modify", "order_id": new_oid, "qty": 110},
            session_id=sid,
        )
        assert st == 200 and json.loads(l3_mod_raw)["note_key"] == "note.l3.modify"

        st, _, l3_exec_raw = _req(
            base,
            "/api/l3book",
            method="POST",
            payload={"action": "execute", "order_id": new_oid, "fill_qty": 50},
            session_id=sid,
        )
        assert st == 200 and json.loads(l3_exec_raw)["note_key"] == "note.l3.execute"

        st, _, l3_del_raw = _req(
            base,
            "/api/l3book",
            method="POST",
            payload={"action": "delete", "order_id": new_oid},
            session_id=sid,
        )
        assert st == 200 and json.loads(l3_del_raw)["order_count"] == 6

        # Alert DSL & Meta-Alerts API (HRT HeraclesQL style)
        st, _, al0_raw = _req(base, "/api/alerts", session_id=sid)
        al0 = json.loads(al0_raw)
        assert st == 200 and len(al0["rules"]) == 4 and al0["summary"]["firing"] == 0

        st, _, al_flap_raw = _req(
            base, "/api/alerts", method="POST", payload={"action": "simulate_flap"}, session_id=sid
        )
        al_flap = json.loads(al_flap_raw)
        assert st == 200 and any(m["kind"] == "flapping" for m in al_flap["meta_alerts"])

        st, _, al_storm_raw = _req(
            base, "/api/alerts", method="POST", payload={"action": "simulate_storm"}, session_id=sid
        )
        al_storm = json.loads(al_storm_raw)
        assert st == 200 and al_storm["summary"]["firing"] >= 1
        assert any(m["kind"] == "sustained_storm" for m in al_storm["meta_alerts"])

        st, _, al_rec_raw = _req(
            base,
            "/api/alerts",
            method="POST",
            payload={"action": "recompile", "delta_limit": 25, "for_cycles": 3},
            session_id=sid,
        )
        al_rec = json.loads(al_rec_raw)
        assert st == 200 and al_rec["config"] == {"delta_limit": 25.0, "for_cycles": 3}

        # Deterministic Structured Concurrency Race API (HRT Corral style)
        st, _, race_raw = _req(
            base,
            "/api/corral/race",
            method="POST",
            payload={
                "primary_latency": 180,
                "backup_stagger": 100,
                "backup_latency": 55,
                "timeout": 250,
                "primary_fails": False,
            },
        )
        race = json.loads(race_raw)
        assert st == 200
        assert race["winner"] == "backup"
        assert race["elapsed_ms"] == 155
        assert race["cancelled_tasks"] == 2
        assert race["leaked_tasks"] == 0

        # Two Sigma Cook DRF Fair Scheduler API
        st, _, ck0_raw = _req(base, "/api/cook", session_id=sid)
        ck0 = json.loads(ck0_raw)
        assert st == 200 and ck0["utilization"]["cpu_pct"] == 100.0

        st, _, ck1_raw = _req(
            base,
            "/api/cook",
            method="POST",
            payload={"action": "urgent_preempt"},
            session_id=sid,
        )
        ck1 = json.loads(ck1_raw)
        assert st == 200 and ck1["counts"]["preemptions"] >= 1
        assert ck1["note_key"] == "note.cook.preempted"

        # Two Sigma Memento Provenance & FastFreeze Checkpoint API
        st, _, mem0_raw = _req(base, "/api/memento", session_id=sid)
        mem0 = json.loads(mem0_raw)
        assert st == 200 and mem0["stats"]["checkpoints_count"] == 1

        st, _, mem1_raw = _req(
            base, "/api/memento", method="POST", payload={"action": "oscillate"}, session_id=sid
        )
        mem1 = json.loads(mem1_raw)
        assert st == 200 and mem1["stats"]["hits"] >= 2

        st, _, mem2_raw = _req(
            base,
            "/api/memento",
            method="POST",
            payload={"action": "evaluate", "spot": 212.0, "vol": 0.30, "alpha_w": 1.5},
            session_id=sid,
        )
        assert st == 200 and json.loads(mem2_raw)["inputs"]["spot"] == 212.0

        st, _, mem3_raw = _req(
            base,
            "/api/memento",
            method="POST",
            payload={"action": "restore", "checkpoint_id": "ff-001"},
            session_id=sid,
        )
        mem3 = json.loads(mem3_raw)
        assert st == 200 and mem3["inputs"]["spot"] == 190.0
        assert "restored:ff-001" in mem3["patdiff"]

        # Bloomberg BlazingMQ Broker API
        st, _, bmq0_raw = _req(base, "/api/blazingmq", session_id=sid)
        bmq0 = json.loads(bmq0_raw)
        assert st == 200 and bmq0["metrics"]["confirmed"] == 2

        st, _, bmq1_raw = _req(
            base,
            "/api/blazingmq",
            method="POST",
            payload={"action": "poison_drill"},
            session_id=sid,
        )
        bmq1 = json.loads(bmq1_raw)
        assert st == 200 and bmq1["metrics"]["poison_pills"] == 1
        assert bmq1["note_key"] == "note.bmq.poison"

        st, _, bmq2_raw = _req(
            base,
            "/api/blazingmq",
            method="POST",
            payload={"action": "set_mode", "mode": "FANOUT"},
            session_id=sid,
        )
        assert st == 200 and json.loads(bmq2_raw)["metrics"]["routing_mode"] == "FANOUT"

        # Bloomberg Memray Profiler API
        st, _, mr0_raw = _req(base, "/api/memray", session_id=sid)
        mr0 = json.loads(mr0_raw)
        assert st == 200 and mr0["report"]["budget_passed"] is True

        st, _, mr1_raw = _req(
            base,
            "/api/memray",
            method="POST",
            payload={"action": "profile", "workload": "leak_stress", "limit_kib": 64},
            session_id=sid,
        )
        mr1 = json.loads(mr1_raw)
        assert st == 200 and mr1["report"]["leak_suspected"] is True
        assert mr1["report"]["budget_passed"] is False

        # Bloomberg Causal-TS Discovery & Live DAG API
        st, _, cs0_raw = _req(base, "/api/causal", session_id=sid)
        cs0 = json.loads(cs0_raw)
        assert st == 200 and cs0["config"]["include_time_index"] is True
        assert len(cs0["graph"]["edges"]) >= 3

        st, _, cs1_raw = _req(
            base,
            "/api/causal",
            method="POST",
            payload={"action": "discover", "include_time_index": False, "trend_strength": 0.1},
            session_id=sid,
        )
        cs1 = json.loads(cs1_raw)
        assert st == 200 and cs1["config"]["include_time_index"] is False
        assert len(cs1["graph"]["edges"]) > len(cs0["graph"]["edges"])

        # IMC SystemVerilog RTL & DAG Compiler API
        st, _, rtl0_raw = _req(base, "/api/rtl", session_id=sid)
        rtl0 = json.loads(rtl0_raw)
        assert st == 200 and len(rtl0["analysis"]["modules"]) == 3
        assert rtl0["analysis"]["diagnostics"] == []

        st, _, rtl1_raw = _req(
            base,
            "/api/rtl",
            method="POST",
            payload={"action": "compile_dag"},
            session_id=sid,
        )
        rtl1 = json.loads(rtl1_raw)
        assert st == 200 and "stabilize_portfolio_fpga" in rtl1["source"]

        st, _, rtl2_raw = _req(
            base,
            "/api/rtl",
            method="POST",
            payload={"action": "inject_bug"},
            session_id=sid,
        )
        rtl2 = json.loads(rtl2_raw)
        assert st == 200 and len(rtl2["analysis"]["diagnostics"]) >= 2

        # IMC Telemetry (LANZ + ifwatch + peekaboo) API
        st, _, tel0_raw = _req(base, "/api/telemetry", session_id=sid)
        tel0 = json.loads(tel0_raw)
        assert st == 200 and tel0["lanz"]["summary"]["port_count"] == 4

        st, _, tel1_raw = _req(
            base,
            "/api/telemetry",
            method="POST",
            payload={"action": "microburst"},
            session_id=sid,
        )
        tel1 = json.loads(tel1_raw)
        assert st == 200 and tel1["lanz"]["summary"]["total_drops"] >= 4

        st, _, tel2_raw = _req(
            base,
            "/api/telemetry",
            method="POST",
            payload={"action": "toggle_nic", "interface": "sfp1"},
            session_id=sid,
        )
        tel2 = json.loads(tel2_raw)
        assert st == 200 and tel2["ifwatch"]["total_flaps"] == 1

        # Millennium-inspired Algorithmic Execution & TCA API
        st, _, ex0_raw = _req(base, "/api/execution", session_id=sid)
        ex0 = json.loads(ex0_raw)
        assert st == 200 and ex0["result"]["strategy"] == "VWAP"

        st, _, ex1_raw = _req(
            base,
            "/api/execution",
            method="POST",
            payload={"action": "run", "strategy": "IS", "side": "BUY", "pct_adv": 6.0},
            session_id=sid,
        )
        ex1 = json.loads(ex1_raw)
        assert st == 200 and ex1["result"]["strategy"] == "IS"
        assert ex1["tca"]["orders"] >= 2

        st, _, ex2_raw = _req(
            base,
            "/api/execution",
            method="POST",
            payload={
                "action": "ab_test",
                "arm_a_strategy": "VWAP",
                "arm_a_dark": False,
                "arm_b_strategy": "IS",
                "arm_b_dark": True,
                "n_orders": 32,
            },
            session_id=sid,
        )
        ex2 = json.loads(ex2_raw)
        assert st == 200 and ex2["ab"]["cluster_test"]["p"] >= 0.0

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
