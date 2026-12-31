"""Tests for HRT-inspired extensions: L3BookBuilder, Alert DSL, Corral, Speedscope, and VCD."""

from __future__ import annotations

import json

import pytest

from stabilize import (
    AlertRule,
    AlertStatus,
    BookEventKind,
    L3BookBuilder,
    Metric,
    Scheduler,
    State,
    Tracer,
    all_of,
    any_of,
    compile_meta_alerts,
    export_speedscope,
    export_vcd,
    most_of,
    simulate_gateway_race,
    sleep_for,
)


def test_l3_bookbuilder_fifo_priority_and_incr_map_sync() -> None:
    s = State()
    bb = L3BookBuilder(s)
    obs_bid = s.observe(bb.near_bid_notional)
    obs_ask = s.observe(bb.near_ask_notional)
    obs_imb = s.observe(bb.imbalance)

    bb.add_order(1, "bid", 100.00, 100.0)
    bb.add_order(2, "bid", 100.00, 50.0)
    bb.add_order(3, "ask", 100.05, 120.0)
    s.stabilize()
    s.check_invariants()

    assert bb.best_bid() == (100.00, 150.0)
    assert bb.best_ask() == (100.05, 120.0)
    assert bb.spread() == 0.05
    assert obs_bid.value() == 15000.0
    assert obs_ask.value() == 12006.0
    assert obs_imb.value() > 0.0

    # Decreasing qty preserves FIFO order (#1 remains ahead of #2)
    bb.modify_order(1, 80.0)
    assert [o.order_id for o in bb.resting_orders(side="bid")] == [1, 2]

    # Increasing qty moves #1 to back of FIFO queue (exchange priority rule)
    bb.modify_order(1, 90.0)
    assert [o.order_id for o in bb.resting_orders(side="bid")] == [2, 1]

    # Partial and full execute
    ev_partial = bb.execute_order(3, 40.0)
    assert ev_partial.kind is BookEventKind.EXECUTE and ev_partial.remaining_qty == 80.0
    ev_full = bb.execute_order(3, 80.0)
    assert ev_full.remaining_qty == 0.0
    s.stabilize()
    assert bb.best_ask() is None
    assert obs_ask.value() == 0.0

    # Delete remaining order
    bb.delete_order(2)
    s.stabilize()
    assert bb.best_bid() == (100.00, 90.0)
    assert bb.order_count == 1
    s.check_invariants()


def test_heracles_alert_dsl_hysteresis_and_meta_alerts() -> None:
    s = State()
    tick = s.var(0, label="tick")
    delta = s.var(10.0, label="net_delta")
    vix = s.var(15.0, label="vix")

    signals = {"net_delta": delta.watch(), "vix": vix.watch()}

    rule_delta = AlertRule(
        name="high_delta",
        expr=(Metric("net_delta").abs() > 35.0) & (Metric("vix") >= 20.0),
        severity="critical",
        for_cycles=2,
    )
    rule_flap = AlertRule(
        name="vix_spike",
        expr=Metric("vix").rolling_avg(2) > 22.0,
        severity="warning",
        for_cycles=1,
    )
    assert "abs(net_delta) > 35" in rule_delta.render_metricsql()
    assert "avg_over_time(vix[2t]) > 22" in rule_flap.render_metricsql()

    n_delta = rule_delta.compile(s, signals, tick_clock=tick.watch())
    n_flap = rule_flap.compile(s, signals, tick_clock=tick.watch())
    meta = compile_meta_alerts(s, [n_delta, n_flap], flap_threshold=2, storm_streak=3)

    o_delta = s.observe(n_delta)
    o_flap = s.observe(n_flap)
    o_meta = s.observe(meta)

    s.stabilize()
    assert o_delta.value().status is AlertStatus.OK
    assert o_flap.value().status is AlertStatus.OK
    assert o_meta.value() == []

    # Cycle 1 of breach -> PENDING (requires 2 consecutive cycles)
    delta.set(42.0)
    vix.set(30.0)
    tick.set(1)
    s.stabilize()
    assert o_delta.value().status is AlertStatus.PENDING
    assert o_flap.value().status is AlertStatus.FIRING

    # Cycle 2 of breach -> FIRING
    tick.set(2)
    s.stabilize()
    assert o_delta.value().status is AlertStatus.FIRING

    # Drop vix to trigger transition -> OK -> then spike again -> meta-alert flags flapping!
    vix.set(10.0)
    tick.set(3)
    s.stabilize()
    assert o_flap.value().status is AlertStatus.OK
    assert any(f.kind == "flapping" and f.rule_name == "vix_spike" for f in o_meta.value())
    s.check_invariants()


def test_corral_structured_concurrency_and_gateway_race() -> None:
    # 1. Gateway race where staggered backup beats slow primary and cancels siblings
    race = simulate_gateway_race(
        primary_latency=220, backup_stagger=80, backup_latency=45, timeout=300
    )
    assert race["winner"] == "backup"
    assert race["elapsed_ms"] == 125
    assert race["cancelled_tasks"] == 2
    assert race["leaked_tasks"] == 0

    # 2. Primary fails fast -> backup still wins
    race_fail = simulate_gateway_race(
        primary_latency=40, backup_stagger=80, backup_latency=40, timeout=300, primary_fails=True
    )
    assert race_fail["winner"] == "backup"
    assert race_fail["elapsed_ms"] == 120

    # 3. all_of cancels sibling on error; most_of collects partial successes
    sched = Scheduler()

    async def _ok(val: str, delay: int) -> str:
        await sleep_for(delay)
        return val

    async def _boom(delay: int) -> str:
        await sleep_for(delay)
        raise RuntimeError("boom")

    async def _test_most() -> tuple[str | None, str | None]:
        res: tuple[str | None, str | None] = await most_of(_ok("A", 10), _boom(5))
        return res

    assert sched.run(_test_most()) == ("A", None)
    assert sched.now_tick == 10

    sched2 = Scheduler()

    async def _test_all_fail() -> tuple[str, str]:
        res: tuple[str, str] = await all_of(_ok("slow", 50), _boom(10))
        return res

    with pytest.raises(RuntimeError, match="boom"):
        sched2.run(_test_all_fail())
    assert sched2.now_tick == 10
    assert any(sp.status == "cancelled" for sp in sched2.spans)

    sched3 = Scheduler()

    async def _test_direct_any() -> tuple[str | None, str | None]:
        res: tuple[str | None, str | None] = await any_of(_ok("fast", 5), _ok("slow", 40))
        return res

    assert sched3.run(_test_direct_any()) == ("fast", None)
    assert sched3.now_tick == 5


def test_speedscope_and_vcd_exports() -> None:
    tracer = Tracer()
    s = State(tracer=tracer)
    x = s.var(10, label="spot:AAPL")
    y = x.watch().map(lambda v: v * 2, label="scaled")
    obs = s.observe(y)
    s.stabilize()
    x.set(15)
    s.stabilize()
    assert obs.value() == 30

    speedscope = json.loads(export_speedscope(tracer))
    assert speedscope["$schema"].endswith("file-format-schema.json")
    assert len(speedscope["shared"]["frames"]) >= 3
    assert speedscope["profiles"][0]["type"] == "evented"

    vcd = export_vcd(tracer)
    assert "$scope module stabilize_dag $end" in vcd
    assert "$enddefinitions $end" in vcd
    assert "#10" in vcd
    assert "b10" in vcd
