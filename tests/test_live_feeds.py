"""Deterministic offline tests for ``stabilize.feeds`` and live REST/SSE endpoints."""

from __future__ import annotations

import json
import threading
import urllib.request
from typing import Any

import pytest

from stabilize.feeds import (
    FeedError,
    LiveMarketFeedEngine,
    SharedMacroCache,
    fetch_binance_futures_ticker,
    fetch_boc_fx,
    fetch_deribit_options_summary,
    fetch_deribit_orderbook,
    fetch_ecb_fx,
    fetch_ecb_yield,
    fetch_nyfed_effr,
)
from stabilize.webapp import create_server


def _make_mock_transport(state: dict[str, Any]) -> tuple[Any, Any]:
    """Build deterministic mock JSON and bytes fetchers simulating live market ticks."""

    def fake_json(url: str, params: dict[str, Any] | None = None) -> Any:
        p = params or {}
        if "deribit.com" in url and "get_order_book" in url:
            inst = str(p.get("instrument_name", "BTC-PERPETUAL"))
            if inst == "BTC-PERPETUAL":
                px = float(state["btc_px"])
                bids = state["btc_bids"]
                asks = state["btc_asks"]
            else:
                px = float(state["eth_px"])
                bids = [[px - 0.5, 5000.0], [px - 1.0, 4000.0]]
                asks = [[px + 0.5, 4500.0], [px + 1.0, 3500.0]]
            return {
                "jsonrpc": "2.0",
                "result": {
                    "instrument_name": inst,
                    "timestamp": 1798724472000 + int(state["seq"]) * 3000,
                    "mark_price": px,
                    "index_price": px - 2.0,
                    "best_bid_price": bids[0][0],
                    "best_ask_price": asks[0][0],
                    "bids": bids,
                    "asks": asks,
                    "funding_8h": 0.00012,
                    "open_interest": 520000000.0,
                },
            }
        if "deribit.com" in url and "get_book_summary_by_currency" in url:
            iv = float(state["iv_pct"])
            px = float(state["btc_px"])
            return {
                "jsonrpc": "2.0",
                "result": [
                    {
                        "instrument_name": "BTC-29JAN27-50000-C",
                        "underlying_price": px,
                        "mark_price": 0.042,
                        "mark_iv": iv,
                        "bid_price": 0.041,
                        "ask_price": 0.043,
                        "open_interest": 820.0,
                        "quote_currency": "BTC",
                        "creation_timestamp": 1798724472000,
                    },
                    {
                        "instrument_name": "BTC-29JAN27-52000-C",
                        "underlying_price": px,
                        "mark_price": 0.025,
                        "mark_iv": iv + 1.0,
                        "bid_price": 0.024,
                        "ask_price": 0.026,
                        "open_interest": 410.0,
                        "quote_currency": "BTC",
                        "creation_timestamp": 1798724472000,
                    },
                ],
            }
        if "newyorkfed.org" in url:
            state["macro_calls"] += 1
            return {
                "refRates": [
                    {
                        "effectiveDate": "2026-12-29",
                        "type": "EFFR",
                        "percentRate": 4.14,
                        "volumeInBillions": 98,
                        "targetRateFrom": 4.00,
                        "targetRateTo": 4.25,
                    }
                ]
            }
        if "bankofcanada.ca" in url:
            return {
                "seriesDetail": {"FXUSDCAD": {"label": "USD/CAD"}},
                "observations": [{"d": "2026-12-30", "FXUSDCAD": {"v": "1.4426"}}],
            }
        if "fapi.binance.com" in url:
            if state.get("binance_451", True):
                raise FeedError("HTTP 451 (provider regional restriction)")
            return {
                "symbol": "BTCUSDT",
                "lastPrice": f"{state['btc_px']:.2f}",
                "priceChangePercent": "1.25",
                "quoteVolume": "9800000000",
                "closeTime": 1798724472000,
            }
        raise FeedError(f"Unexpected mock URL: {url}")

    def fake_bytes(url: str, params: dict[str, Any] | None = None) -> bytes:
        if "EXR/D.USD.EUR" in url:
            return b"KEY,TIME_PERIOD,OBS_VALUE\nEXR.D.USD.EUR.SP00.A,2026-12-30,1.0597\n"
        if "EXR/D.KRW.EUR" in url:
            return b"KEY,TIME_PERIOD,OBS_VALUE\nEXR.D.KRW.EUR.SP00.A,2026-12-30,1413.00\n"
        if "EXR/D.JPY.EUR" in url:
            return b"KEY,TIME_PERIOD,OBS_VALUE\nEXR.D.JPY.EUR.SP00.A,2026-12-30,172.23\n"
        if "YC/" in url:
            return b"KEY,TIME_PERIOD,OBS_VALUE\nYC.10Y,2026-12-29,3.338\n"
        raise FeedError(f"Unexpected mock bytes URL: {url}")

    return fake_json, fake_bytes


def test_individual_provider_parsers_and_honest_errors() -> None:
    mock_state: dict[str, Any] = {
        "seq": 1,
        "btc_px": 50800.0,
        "eth_px": 1635.0,
        "iv_pct": 55.0,
        "btc_bids": [[50799.5, 10000.0], [50799.0, 20000.0]],
        "btc_asks": [[50800.0, 12000.0], [50800.5, 15000.0]],
        "macro_calls": 0,
        "binance_451": False,
    }
    fj, fb = _make_mock_transport(mock_state)

    ob = fetch_deribit_orderbook("BTC-PERPETUAL", depth=5, fetch_json=fj)
    assert ob.mark_price == 50800.0 and len(ob.bids) == 2 and ob.row.source == "deribit"

    opt = fetch_deribit_options_summary("BTC", fetch_json=fj)
    assert opt.atm_iv_pct == 55.5 and opt.active_contracts == 2

    effr = fetch_nyfed_effr(fetch_json=fj)
    assert effr.source == "nyfed" and effr.value == "4.14"

    ecb_usd = fetch_ecb_fx("USD", fetch_bytes=fb)
    assert ecb_usd.source == "ecb" and ecb_usd.value == "1.0597"

    ecb_y10 = fetch_ecb_yield("10Y", fetch_bytes=fb)
    assert ecb_y10.source == "ecb-yield" and ecb_y10.value == "3.338"

    boc = fetch_boc_fx("FXUSDCAD", fetch_json=fj)
    assert boc.source == "boc" and boc.value == "1.4426"

    bn = fetch_binance_futures_ticker("BTCUSDT", fetch_json=fj)
    assert bn.source == "binance" and bn.value == "50800.00"

    # Honest error propagation when regional HTTP 451 occurs
    mock_state["binance_451"] = True
    with pytest.raises(FeedError, match="451"):
        fetch_binance_futures_ticker("BTCUSDT", fetch_json=fj)


def test_live_market_feed_engine_incremental_cutoff_and_delta_map() -> None:
    mock_state: dict[str, Any] = {
        "seq": 1,
        "btc_px": 50800.0,
        "eth_px": 1635.0,
        "iv_pct": 55.0,
        "btc_bids": [[50799.5, 10000.0], [50799.0, 20000.0]],
        "btc_asks": [[50800.0, 12000.0], [50800.5, 15000.0]],
        "macro_calls": 0,
        "binance_451": True,
    }
    fj, fb = _make_mock_transport(mock_state)
    cache = SharedMacroCache(ttl_s=600.0)
    eng = LiveMarketFeedEngine(
        cutoff_usd=5.0, macro_cache=cache, fetch_json=fj, fetch_bytes=fb
    )

    # Tick 1: initial population across all 4 book levels & macro benchmarks
    t1 = eng.poll()
    assert t1["tick"] == 1
    assert t1["market"]["btc_mark"] == 50800.0
    assert t1["market"]["binance_btc"] is None  # never fabricated on HTTP 451
    assert t1["macro"]["nyfed_effr_pct"] == 4.14
    assert t1["macro"]["usd_krw"] == round(1413.00 / 1.0597, 2)
    assert t1["incremental"]["last_tick_map_evals"] == 4
    assert t1["incremental"]["regime"] == "NORMAL"
    assert mock_state["macro_calls"] == 1

    pv_after_t1 = t1["incremental"]["portfolio_pv_usd"]

    # Tick 2: sub-cutoff BTC move (+$1.50 < $5.00) and ONLY 1 of 4 book levels changed!
    mock_state["seq"] = 2
    mock_state["btc_px"] = 50801.5
    mock_state["btc_bids"] = [[50799.5, 15000.0], [50799.0, 20000.0]]
    t2 = eng.poll()
    assert t2["tick"] == 2
    assert mock_state["macro_calls"] == 1  # macro served from SharedMacroCache
    assert t2["incremental"]["last_tick_map_evals"] == 1  # strictly O(|delta|)!
    assert t2["incremental"]["last_cutoff"] >= 1
    assert t2["incremental"]["portfolio_pv_usd"] == pv_after_t1
    assert "tick #1" in t2["patdiff"] and "tick #2" in t2["patdiff"]

    # Tick 3: IV spikes to 72% -> dynamic bind switches NORMAL -> HIGH_VOL & Alert fires
    mock_state["seq"] = 3
    mock_state["iv_pct"] = 72.0
    t3 = eng.poll()
    assert t3["incremental"]["regime"] == "HIGH_VOL"
    iv_alert = next(a for a in t3["alerts"] if a["name"] == "live_iv_regime_high")
    assert iv_alert["status"] == "firing"


def test_webapp_live_rest_and_sse_endpoints() -> None:
    mock_state: dict[str, Any] = {
        "seq": 1,
        "btc_px": 50800.0,
        "eth_px": 1635.0,
        "iv_pct": 54.0,
        "btc_bids": [[50799.5, 10000.0], [50799.0, 20000.0]],
        "btc_asks": [[50800.0, 12000.0], [50800.5, 15000.0]],
        "macro_calls": 0,
        "binance_451": True,
    }
    fj, fb = _make_mock_transport(mock_state)
    server = create_server(host="127.0.0.1", port=0, fetch_json=fj, fetch_bytes=fb)
    port = server.server_address[1]
    base = f"http://127.0.0.1:{port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        # 1. Initial snapshot before poll
        with urllib.request.urlopen(f"{base}/api/live/snapshot", timeout=5) as r:
            sid = r.headers.get("X-Session-Id", "")
            snap0 = json.loads(r.read())
            assert r.status == 200 and snap0["initialized"] is False and sid

        # 2. POST /api/live/poll
        req = urllib.request.Request(
            f"{base}/api/live/poll",
            data=json.dumps({"instrument": "BTC-PERPETUAL", "cutoff_usd": 5.0}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Session-Id": sid},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            polled = json.loads(r.read())
            assert r.status == 200 and polled["tick"] == 1
            assert polled["macro"]["nyfed_effr_pct"] == 4.14

        # 3. GET /api/live/stream (real Server-Sent Events with 2 bounded ticks)
        stream_url = (
            f"{base}/api/live/stream?session={sid}&instrument=BTC-PERPETUAL"
            "&interval=0.05&max_ticks=2"
        )
        with urllib.request.urlopen(stream_url, timeout=5) as r:
            assert r.status == 200
            assert "text/event-stream" in (r.headers.get("Content-Type") or "")
            raw_sse = r.read().decode("utf-8")
            assert raw_sse.count("event: tick") == 2
            assert "event: done" in raw_sse

        # 4. POST /api/live/sync_portfolio -> syncs NY Fed EFFR (4.14%) into Portfolio DAG
        sync_req = urllib.request.Request(
            f"{base}/api/live/sync_portfolio",
            data=b"{}",
            headers={"Content-Type": "application/json", "X-Session-Id": sid},
            method="POST",
        )
        with urllib.request.urlopen(sync_req, timeout=5) as r:
            port_data = json.loads(r.read())
            assert r.status == 200
            assert abs(port_data["inputs"]["rate"] - 0.0414) < 1e-6
            assert port_data["note_key"] == "note.live.synced_rate"
    finally:
        server.shutdown()
        server.server_close()
