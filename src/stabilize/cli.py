"""Command-line interface for ``stabilize``.

Subcommands:
- ``stabilize bench`` — Benchmark incremental stabilization vs naive full recomputation
  across dynamic option-Greeks DAGs, ``IncrMap`` order books, and ``TimingWheel`` cascades.
- ``stabilize demo`` — Run an interactive streaming multi-asset portfolio risk scenario
  with ``bind`` regime switching, ``Cutoff`` tick filtering, ``Clock`` decay, and ``patdiff``.
- ``stabilize trace`` — Generate Graphviz DOT, Perfetto/Chrome Trace JSON, and an
  interactive HTML DAG inspector report.
- ``stabilize diff`` — Patience Diff two text files (inspired by ``janestreet/patdiff``).
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from stabilize.clock import Clock
from stabilize.cutoff import Cutoff
from stabilize.engine import Incr, State, Var
from stabilize.incr_map import MapVar
from stabilize.patdiff import format_patdiff
from stabilize.timing_wheel import TimingWheel
from stabilize.trace import (
    Tracer,
    export_chrome_trace,
    export_dot,
    export_html_report,
    export_speedscope,
    export_vcd,
)

# ---------------------------------------------------------------------------
# Quantitative Helpers (Black-Scholes Pricing & Greeks, zero dependencies)
# ---------------------------------------------------------------------------

_INV_SQRT_2PI = 1.0 / math.sqrt(2.0 * math.pi)
_SQRT_2 = math.sqrt(2.0)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / _SQRT_2))


def _norm_pdf(x: float) -> float:
    return _INV_SQRT_2PI * math.exp(-0.5 * x * x)


@dataclass(frozen=True, slots=True)
class OptionSpec:
    symbol: str
    underlying: str
    strike: float
    maturity: float
    quantity: float
    is_call: bool = True


@dataclass(frozen=True, slots=True)
class OptionGreeks:
    price: float
    delta: float
    gamma: float
    vega: float
    position_value: float
    position_delta: float
    position_gamma: float


def bs_greeks(
    spot: float,
    strike: float,
    tau: float,
    rate: float,
    vol: float,
    qty: float,
    is_call: bool = True,
) -> OptionGreeks:
    """Compute exact Black-Scholes option price and first/second-order Greeks."""
    if tau <= 1e-9 or vol <= 1e-9 or spot <= 0.0:
        intrinsic = max(0.0, spot - strike) if is_call else max(0.0, strike - spot)
        delta = (1.0 if spot > strike else 0.0) if is_call else (-1.0 if spot < strike else 0.0)
        return OptionGreeks(
            price=intrinsic,
            delta=delta,
            gamma=0.0,
            vega=0.0,
            position_value=intrinsic * qty,
            position_delta=delta * qty,
            position_gamma=0.0,
        )
    sqrt_t = math.sqrt(tau)
    sig_rt = vol * sqrt_t
    d1 = (math.log(spot / strike) + (rate + 0.5 * vol * vol) * tau) / sig_rt
    d2 = d1 - sig_rt
    disc = math.exp(-rate * tau)
    nd1 = _norm_cdf(d1)
    nd2 = _norm_cdf(d2)
    pdf_d1 = _norm_pdf(d1)

    if is_call:
        price = spot * nd1 - strike * disc * nd2
        delta = nd1
    else:
        price = strike * disc * (1.0 - nd2) - spot * (1.0 - nd1)
        delta = nd1 - 1.0

    gamma = pdf_d1 / (spot * sig_rt)
    vega = spot * pdf_d1 * sqrt_t * 0.01  # per 1% vol move
    return OptionGreeks(
        price=price,
        delta=delta,
        gamma=gamma,
        vega=vega,
        position_value=price * qty,
        position_delta=delta * qty,
        position_gamma=gamma * qty,
    )


# ---------------------------------------------------------------------------
# Benchmark Suite
# ---------------------------------------------------------------------------


def run_benchmarks(
    *,
    num_options: int = 1000,
    num_underlyings: int = 50,
    num_ticks: int = 500,
    map_size: int = 5000,
    map_ticks: int = 1000,
    wheel_alarms: int = 20000,
    seed: int = 42,
) -> dict[str, Any]:
    """Run reproducible benchmarks comparing incremental vs naive full recomputation."""
    rng = random.Random(seed)
    results: dict[str, Any] = {}

    # 1. Option Portfolio Greeks DAG (1 underlying tick updates ~20 of 1000 options)
    underlyings = [f"SYM{i:03d}" for i in range(num_underlyings)]
    spots_init = {u: rng.uniform(50.0, 250.0) for u in underlyings}
    vols_init = {u: rng.uniform(0.15, 0.45) for u in underlyings}
    specs = [
        OptionSpec(
            symbol=f"OPT{i:04d}",
            underlying=underlyings[i % num_underlyings],
            strike=spots_init[underlyings[i % num_underlyings]] * rng.uniform(0.85, 1.15),
            maturity=rng.uniform(0.1, 1.5),
            quantity=rng.choice([-100.0, -50.0, 50.0, 100.0]),
            is_call=(i % 2 == 0),
        )
        for i in range(num_options)
    ]
    tick_schedule = [
        (rng.choice(underlyings), rng.uniform(-0.008, 0.008)) for _ in range(num_ticks)
    ]

    # Incremental run
    state = State()
    rate_var = state.var(0.045, label="rate")
    spot_vars: dict[str, Var[float]] = {
        u: state.var(spots_init[u], cutoff=Cutoff.abs_tol(1e-6), label=f"spot:{u}")
        for u in underlyings
    }
    vol_vars: dict[str, Var[float]] = {
        u: state.var(vols_init[u], cutoff=Cutoff.abs_tol(1e-6), label=f"vol:{u}")
        for u in underlyings
    }

    opt_nodes: list[Incr[OptionGreeks]] = []
    for sp in specs:
        s_node = spot_vars[sp.underlying].watch()
        v_node = vol_vars[sp.underlying].watch()

        def _make_pricer(spec: OptionSpec) -> Any:
            return lambda spot, vol, r: bs_greeks(
                spot, spec.strike, spec.maturity, r, vol, spec.quantity, spec.is_call
            )

        opt_nodes.append(
            state.map3(s_node, v_node, rate_var.watch(), _make_pricer(sp), label=sp.symbol)
        )

    total_pv = state.unordered_array_fold(
        opt_nodes,
        init=0.0,
        add=lambda acc, g: acc + g.position_value,
        remove=lambda acc, g: acc - g.position_value,
        full_compute_every_n_changes=2000,
        label="portfolio_pv",
    )
    total_delta = state.unordered_array_fold(
        opt_nodes,
        init=0.0,
        add=lambda acc, g: acc + g.position_delta,
        remove=lambda acc, g: acc - g.position_delta,
        full_compute_every_n_changes=2000,
        label="portfolio_delta",
    )
    obs_pv = state.observe(total_pv)
    obs_delta = state.observe(total_delta)
    state.stabilize()

    recomp_before = state.stats.num_nodes_recomputed
    t0 = time.perf_counter()
    for sym, rel_move in tick_schedule:
        spot_vars[sym].set(spot_vars[sym].value * (1.0 + rel_move))
        state.stabilize()
    incr_s = time.perf_counter() - t0
    incr_recomps = state.stats.num_nodes_recomputed - recomp_before
    incr_final_pv = obs_pv.value()
    incr_final_delta = obs_delta.value()

    # Naive full recomputation run
    naive_spots = dict(spots_init)
    t1 = time.perf_counter()
    naive_pv = 0.0
    naive_delta = 0.0
    for sym, rel_move in tick_schedule:
        naive_spots[sym] *= 1.0 + rel_move
        pv_acc = 0.0
        d_acc = 0.0
        for sp in specs:
            g = bs_greeks(
                naive_spots[sp.underlying],
                sp.strike,
                sp.maturity,
                0.045,
                vols_init[sp.underlying],
                sp.quantity,
                sp.is_call,
            )
            pv_acc += g.position_value
            d_acc += g.position_delta
        naive_pv = pv_acc
        naive_delta = d_acc
    naive_s = time.perf_counter() - t1

    results["portfolio_greeks"] = {
        "options": num_options,
        "underlyings": num_underlyings,
        "ticks": num_ticks,
        "incremental_ms": round(incr_s * 1000.0, 2),
        "naive_ms": round(naive_s * 1000.0, 2),
        "speedup_x": round(naive_s / max(incr_s, 1e-9), 2),
        "node_evals_incremental": incr_recomps,
        "node_evals_naive": num_options * num_ticks,
        "max_pv_error": abs(incr_final_pv - naive_pv),
        "max_delta_error": abs(incr_final_delta - naive_delta),
    }

    # 2. IncrMap 5,000-level Order Book Aggregation
    m_state = State()
    initial_book = {
        f"L{i:05d}": (100.0 + i * 0.01, float(rng.randint(1, 50)))
        for i in range(map_size)
    }
    book_var = MapVar(m_state, initial_book, label="orderbook")
    notional_map = book_var.watch().map_values(lambda _k, pq: pq[0] * pq[1], label="notional")
    total_notional = notional_map.unordered_fold(
        init=0.0,
        add=lambda acc, _k, v: acc + v,
        remove=lambda acc, _k, v: acc - v,
        full_compute_every_n_changes=5000,
        label="total_notional",
    )
    obs_notional = m_state.observe(total_notional)
    m_state.stabilize()

    map_updates = [
        (
            f"L{rng.randrange(map_size):05d}",
            (100.0 + rng.uniform(0, 50), float(rng.randint(1, 100))),
        )
        for _ in range(map_ticks)
    ]

    t2 = time.perf_counter()
    for k, pq in map_updates:
        book_var.set(k, pq)
        m_state.stabilize()
    map_incr_s = time.perf_counter() - t2
    incr_notional_final = obs_notional.value()

    naive_book = dict(initial_book)
    t3 = time.perf_counter()
    naive_notional = 0.0
    for k, pq in map_updates:
        naive_book[k] = pq
        naive_notional = sum(p * q for p, q in naive_book.values())
    map_naive_s = time.perf_counter() - t3

    results["incr_map_orderbook"] = {
        "levels": map_size,
        "ticks": map_ticks,
        "incremental_ms": round(map_incr_s * 1000.0, 2),
        "naive_ms": round(map_naive_s * 1000.0, 2),
        "speedup_x": round(map_naive_s / max(map_incr_s, 1e-9), 2),
        "max_error": abs(incr_notional_final - naive_notional),
    }

    # 3. TimingWheel multi-level cascade throughput
    wheel: TimingWheel[int] = TimingWheel(start_tick=0, level_bits=(8, 6, 6, 6))
    t4 = time.perf_counter()
    for i in range(wheel_alarms):
        wheel.add(rng.randint(1, 4096), i)
    sched_s = time.perf_counter() - t4

    fired_count = 0

    def _count_fire(_alarm: Any) -> None:
        nonlocal fired_count
        fired_count += 1

    t5 = time.perf_counter()
    wheel.advance_clock_to(4096, handle_fired=_count_fire)
    fire_s = time.perf_counter() - t5

    results["timing_wheel"] = {
        "alarms": wheel_alarms,
        "fired": fired_count,
        "schedule_ms": round(sched_s * 1000.0, 2),
        "advance_fire_ms": round(fire_s * 1000.0, 2),
        "ops_per_sec": round(wheel_alarms / max(sched_s + fire_s, 1e-9)),
    }

    return results


# ---------------------------------------------------------------------------
# Live Portfolio Risk Demo + Trace Builder
# ---------------------------------------------------------------------------


def build_demo_engine() -> tuple[State, Tracer, list[str]]:
    """Build and run a rich multi-tick portfolio risk scenario with full tracing."""
    tracer = Tracer(max_cycles=128)
    state = State(tracer=tracer)
    clock = Clock(state, start=0.0, tick_duration=0.01)

    # Market state
    aapl_spot = state.var(190.0, cutoff=Cutoff.abs_tol(0.05), label="spot:AAPL")
    nvda_spot = state.var(135.0, cutoff=Cutoff.abs_tol(0.05), label="spot:NVDA")
    vix = state.var(16.0, cutoff=Cutoff.abs_tol(0.1), label="VIX")
    rate = state.var(0.045, label="rate")

    # Remaining time to expiry decays automatically with Clock
    tau = clock.watch_now().map(lambda t: max(0.01, 0.25 - t * 0.002), label="tau")

    # Dynamic volatility regime via bind: high-VIX switches to stress-vol surface!
    regime = vix.watch().map(
        lambda v: "STRESS" if v >= 25.0 else "NORMAL",
        cutoff=Cutoff.equal(),
        label="vol_regime",
    )

    def _effective_vol(r: str) -> Incr[float]:
        if r == "STRESS":
            return vix.watch().map(lambda v: (v / 100.0) * 1.25, label="stress_vol")
        return vix.watch().map(lambda v: v / 100.0, label="normal_vol")

    eff_vol = state.bind(regime, _effective_vol, label="effective_vol")

    aapl_call = state.map3(
        aapl_spot.watch(),
        eff_vol,
        tau,
        lambda s, v, t: bs_greeks(s, 195.0, t, rate.value, v, qty=100.0, is_call=True),
        label="AAPL_195C",
    )
    nvda_put = state.map3(
        nvda_spot.watch(),
        eff_vol,
        tau,
        lambda s, v, t: bs_greeks(s, 130.0, t, rate.value, v, qty=150.0, is_call=False),
        label="NVDA_130P",
    )
    net_delta = state.map2(
        aapl_call,
        nvda_put,
        lambda a, n: round(a.position_delta + n.position_delta, 3),
        label="net_delta",
    )
    net_pv = state.map2(
        aapl_call,
        nvda_put,
        lambda a, n: round(a.position_value + n.position_value, 2),
        label="net_pv",
    )
    alert = state.if_(
        net_delta.map(lambda d: abs(d) > 35.0, label="delta_breach"),
        state.const("HEDGE_REQUIRED", label="alert:hedge"),
        state.const("BALANCED", label="alert:ok"),
        label="risk_alert",
    )

    obs_regime = state.observe(regime)
    obs_pv = state.observe(net_pv)
    obs_delta = state.observe(net_delta)
    obs_alert = state.observe(alert)

    def _snapshot_text(step_name: str) -> str:
        return "\n".join(
            [
                f"step: {step_name}",
                f"clock: {clock.now:.2f}d",
                f"regime: {obs_regime.value()}",
                f"AAPL_spot: {aapl_spot.value:.2f}",
                f"NVDA_spot: {nvda_spot.value:.2f}",
                f"VIX: {vix.value:.2f}",
                f"net_pv: ${obs_pv.value():,.2f}",
                f"net_delta: {obs_delta.value():+.3f}",
                f"risk_alert: {obs_alert.value()}",
            ]
        )

    transcript: list[str] = []
    state.stabilize()
    state.check_invariants()
    prev_snap = _snapshot_text("t0:initial")
    transcript.append(prev_snap)

    # Tick 1: Sub-cutoff noise on AAPL (+0.02 < 0.05 tolerance -> ZERO downstream recomputes!)
    aapl_spot.set(190.02)
    state.stabilize()
    state.check_invariants()
    c1 = tracer.last_cycle
    recomp_c1 = c1.num_recomputed if c1 else 0
    cutoff_c1 = c1.num_cutoff if c1 else 0
    transcript.append(
        f"\n[Tick 1: AAPL +$0.02 noise -> Cutoff pruned! "
        f"recomputed={recomp_c1}, cutoff={cutoff_c1}]"
    )

    # Tick 2: Material rally in AAPL (+$6.50) — NVDA option does NOT recompute
    aapl_spot.set(196.50)
    state.stabilize()
    state.check_invariants()
    snap2 = _snapshot_text("t2:aapl_rally")
    transcript.append("\n[Tick 2: AAPL rally to $196.50 — Patience Diff]")
    transcript.append(format_patdiff(prev_snap, snap2, old_label="t0", new_label="t2"))
    prev_snap = snap2

    # Tick 3: VIX spike to 28.5 triggers dynamic `bind` switch NORMAL -> STRESS + time decay
    vix.set(28.5)
    clock.advance_clock_by(2.0)
    state.stabilize()
    state.check_invariants()
    snap3 = _snapshot_text("t3:vix_stress_regime")
    transcript.append("\n[Tick 3: VIX=28.5 triggers bind(NORMAL -> STRESS) + Clock(+2.0)]")
    transcript.append(format_patdiff(prev_snap, snap3, old_label="t2", new_label="t3"))

    return state, tracer, transcript


# ---------------------------------------------------------------------------
# Argument Parser & Entrypoint
# ---------------------------------------------------------------------------


def _cmd_bench(args: argparse.Namespace) -> int:
    res = run_benchmarks(
        num_options=args.options,
        num_ticks=args.ticks,
        map_size=args.map_size,
        map_ticks=args.map_ticks,
        wheel_alarms=args.alarms,
    )
    if args.json:
        print(json.dumps(res, indent=2))
        return 0

    pg = res["portfolio_greeks"]
    im = res["incr_map_orderbook"]
    tw = res["timing_wheel"]
    print("stabilize benchmark suite")
    print("=" * 72)
    print(
        f"1) Option Portfolio Greeks DAG ({pg['options']} options, "
        f"{pg['underlyings']} underlyings, {pg['ticks']} ticks)"
    )
    print(
        f"   Incremental : {pg['incremental_ms']:8.2f} ms  "
        f"({pg['node_evals_incremental']:,} node evals)"
    )
    print(
        f"   Naive full  : {pg['naive_ms']:8.2f} ms  "
        f"({pg['node_evals_naive']:,} option evals)"
    )
    print(
        f"   Speedup     : {pg['speedup_x']:8.2f}x  "
        f"(PV drift={pg['max_pv_error']:.2e}, Delta drift={pg['max_delta_error']:.2e})"
    )
    print("-" * 72)
    print(f"2) IncrMap L2 Order Book ({im['levels']} price levels, {im['ticks']} quote updates)")
    print(f"   Incremental : {im['incremental_ms']:8.2f} ms")
    print(f"   Naive full  : {im['naive_ms']:8.2f} ms")
    print(f"   Speedup     : {im['speedup_x']:8.2f}x  (error={im['max_error']:.2e})")
    print("-" * 72)
    print(f"3) Hierarchical TimingWheel ({tw['alarms']:,} alarms scheduled & cascaded)")
    print(
        f"   Schedule    : {tw['schedule_ms']:8.2f} ms | "
        f"Advance+Fire: {tw['advance_fire_ms']:8.2f} ms | "
        f"Throughput: {tw['ops_per_sec']:,} alarms/s"
    )
    return 0


def _cmd_demo(_args: argparse.Namespace) -> int:
    state, tracer, transcript = build_demo_engine()
    print("\n".join(transcript))
    print("\n--- Engine Telemetry ---")
    st = state.stats
    print(
        f"stabilizations={st.stabilizations} | necessary={len(state.necessary_nodes())} | "
        f"recomputed={st.num_nodes_recomputed} | cutoffs={st.num_nodes_cutoff} | "
        f"invalidated={st.num_nodes_invalidated} | cycles_traced={len(tracer.cycles)}"
    )
    return 0


def _cmd_trace(args: argparse.Namespace) -> int:
    state, tracer, _ = build_demo_engine()
    wrote_any = False
    if args.html:
        export_html_report(state, tracer, path=args.html)
        print(f"Wrote interactive HTML DAG inspector -> {args.html}")
        wrote_any = True
    if args.chrome:
        export_chrome_trace(tracer, path=args.chrome)
        print(f"Wrote Perfetto/Chrome Trace JSON    -> {args.chrome}")
        wrote_any = True
    if args.speedscope:
        export_speedscope(tracer, path=args.speedscope)
        print(f"Wrote Speedscope profile JSON       -> {args.speedscope}")
        wrote_any = True
    if args.vcd:
        export_vcd(tracer, path=args.vcd)
        print(f"Wrote IEEE 1364 VCD waveform        -> {args.vcd}")
        wrote_any = True
    if args.dot:
        export_dot(state, path=args.dot)
        print(f"Wrote Graphviz DOT graph            -> {args.dot}")
        wrote_any = True
    if not wrote_any:
        print(export_dot(state))
    return 0


def _cmd_diff(args: argparse.Namespace) -> int:
    old_text = Path(args.old_file).read_text(encoding="utf-8")
    new_text = Path(args.new_file).read_text(encoding="utf-8")
    diff = format_patdiff(
        old_text,
        new_text,
        old_label=args.old_file,
        new_label=args.new_file,
        context=args.context,
        color=args.color,
    )
    if diff:
        print(diff)
        return 1
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    from stabilize.webapp import run_server

    run_server(host=args.host or None, port=args.port)
    return 0


def _cmd_live(args: argparse.Namespace) -> int:
    from stabilize.feeds import LiveMarketFeedEngine

    engine = LiveMarketFeedEngine(instrument=args.instrument, cutoff_usd=args.cutoff)
    ticks = max(1, int(args.ticks))
    interval = max(0.0, float(args.interval))

    for i in range(ticks):
        snap = engine.poll(include_binance=not args.no_binance)
        if args.json:
            print(json.dumps(snap, indent=2))
        else:
            mkt = snap["market"]
            mac = snap["macro"]
            inc = snap["incremental"]
            print(f"=== stabilize live tick #{snap['tick']} ({snap['fetched_at']}) ===")
            print(f"  {snap['note']}")
            print(
                f"  BTC=${mkt['btc_mark']}  ETH=${mkt['eth_mark']}  "
                f"ATM_IV={mkt['btc_atm_iv_pct']}% ({inc['regime']})  "
                f"NYFed_EFFR={mac['nyfed_effr_pct']}%  ECB_USD/KRW={mac['usd_krw']}"
            )
            print(
                f"  Portfolio PV=${inc['portfolio_pv_usd']} (₩{inc['portfolio_pv_krw']})  "
                f"IncrMap={inc['last_tick_map_evals']}/{inc['total_levels']} lvls  "
                f"DAG recomputed={inc['last_recomputed']} cutoff={inc['last_cutoff']}"
            )
            if snap["patdiff"]:
                print(snap["patdiff"])
        if i + 1 < ticks and interval > 0:
            time.sleep(interval)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="stabilize",
        description="Glitch-free self-adjusting computation toolkit.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_bench = sub.add_parser("bench", help="Run incremental vs naive performance benchmarks")
    p_bench.add_argument("--options", type=int, default=1000)
    p_bench.add_argument("--ticks", type=int, default=500)
    p_bench.add_argument("--map-size", type=int, default=5000)
    p_bench.add_argument("--map-ticks", type=int, default=1000)
    p_bench.add_argument("--alarms", type=int, default=20000)
    p_bench.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    p_bench.set_defaults(func=_cmd_bench)

    p_demo = sub.add_parser("demo", help="Run streaming multi-asset portfolio risk demo")
    p_demo.set_defaults(func=_cmd_demo)

    p_trace = sub.add_parser(
        "trace", help="Export DOT, Perfetto, Speedscope, VCD waveform, and HTML DAG reports"
    )
    p_trace.add_argument("--html", type=str, default="", help="Output path for interactive HTML")
    p_trace.add_argument("--chrome", type=str, default="", help="Output path for Perfetto JSON")
    p_trace.add_argument(
        "--speedscope", type=str, default="", help="Output path for Speedscope JSON"
    )
    p_trace.add_argument("--vcd", type=str, default="", help="Output path for VCD waveform")
    p_trace.add_argument("--dot", type=str, default="", help="Output path for Graphviz DOT")
    p_trace.set_defaults(func=_cmd_trace)

    p_diff = sub.add_parser("diff", help="Compute Patience Diff between two files")
    p_diff.add_argument("old_file")
    p_diff.add_argument("new_file")
    p_diff.add_argument("-C", "--context", type=int, default=3)
    p_diff.add_argument("--color", action="store_true")
    p_diff.set_defaults(func=_cmd_diff)

    p_serve = sub.add_parser("serve", help="Launch the interactive stabilize web workbench")
    p_serve.add_argument("--host", type=str, default="", help="Bind host (defaults to 127.0.0.1)")
    p_serve.add_argument("--port", type=int, default=8080, help="Port to listen on (default 8080)")
    p_serve.set_defaults(func=_cmd_serve)

    p_live = sub.add_parser(
        "live",
        help="Stream live open-data-api-hub feeds (Deribit, NY Fed, ECB, BoC) into stabilize",
    )
    p_live.add_argument(
        "--instrument",
        choices=["BTC-PERPETUAL", "ETH-PERPETUAL"],
        default="BTC-PERPETUAL",
        help="Active Deribit L2 order book instrument",
    )
    p_live.add_argument("--ticks", type=int, default=2, help="Number of live ticks to poll")
    p_live.add_argument("--interval", type=float, default=2.0, help="Seconds between live ticks")
    p_live.add_argument("--cutoff", type=float, default=5.0, help="Spot cutoff tolerance in USD")
    p_live.add_argument("--no-binance", action="store_true", help="Skip Binance USD-M probe")
    p_live.add_argument("--json", action="store_true", help="Emit JSON snapshots")
    p_live.set_defaults(func=_cmd_live)

    ns = parser.parse_args(argv)
    return int(ns.func(ns))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
