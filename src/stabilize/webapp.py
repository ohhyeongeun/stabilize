"""Zero-dependency HTTP web application server for ``stabilize``.

Exposes live interactive workspaces backed directly by the Python ``stabilize``
engine (``State``, ``IncrMap``, ``TimingWheel``, ``Clock``, ``Tracer``,
``patdiff``, and ``run_benchmarks``) with bounded LRU session isolation.
"""

from __future__ import annotations

import json
import mimetypes
import os
import random
import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from stabilize.alerts import (
    AlertEvaluation,
    AlertRule,
    MetaAlertFinding,
    Metric,
    compile_meta_alerts,
)
from stabilize.blazingmq import BlazingQueue, QueueMetrics, RoutingMode
from stabilize.bookbuilder import L3BookBuilder, Side
from stabilize.causal import (
    CausalGraph,
    compile_causal_dag,
    discover_causal_graph,
    generate_quant_causal_dataset,
)
from stabilize.cli import OptionGreeks, bs_greeks, run_benchmarks
from stabilize.clock import Clock
from stabilize.cook import CookScheduler, ResourcePool
from stabilize.corral import simulate_gateway_race
from stabilize.cutoff import Cutoff
from stabilize.engine import Incr, Observer, State, Var
from stabilize.execution import (
    DEFAULT_VENUES,
    ABResult,
    ArmConfig,
    ExecutionResult,
    IntradayAlphaModel,
    MarketImpactModel,
    Strategy,
    TcaMonitor,
    run_ab_experiment,
    simulate_execution,
)
from stabilize.execution import Side as ExecSide
from stabilize.feeds import (
    BytesFetcher,
    JsonFetcher,
    LiveMarketFeedEngine,
    SharedMacroCache,
    http_get_bytes,
    http_get_json,
)
from stabilize.incr_map import MapVar
from stabilize.memento import CheckpointManager, MementoStore, memento_map2
from stabilize.memray import MemoryProfiler, MemoryReport
from stabilize.patdiff import DiffOp, format_patdiff, patience_diff, refine_words
from stabilize.rtl import DEFAULT_SAMPLE_SV, export_dag_to_sv, parse_systemverilog
from stabilize.telemetry import (
    InterfaceWatcher,
    LanzTelemetryMonitor,
    collect_host_peekaboo,
)
from stabilize.timing_wheel import Alarm, TimingWheel
from stabilize.trace import Tracer, export_dot, export_speedscope, export_vcd

WEB_DIR = Path(__file__).resolve().parent / "web"
MAX_SESSIONS = 128
MAX_BODY_BYTES = 262_144  # 256 KiB


# ---------------------------------------------------------------------------
# Per-Session Interactive Engine Workspaces
# ---------------------------------------------------------------------------


class PortfolioWorkbench:
    """Live interactive Option Greeks + Dynamic Bind + Clock + Tracer DAG."""

    def __init__(self, cutoff_tol: float = 0.05) -> None:
        self.cutoff_tol = max(0.0, cutoff_tol)
        self.tracer = Tracer(max_cycles=64)
        self.state = State(tracer=self.tracer)
        self.clock = Clock(self.state, start=0.0, tick_duration=0.01)

        self.aapl_spot: Var[float] = self.state.var(
            190.0, cutoff=Cutoff.abs_tol(self.cutoff_tol), label="spot:AAPL"
        )
        self.nvda_spot: Var[float] = self.state.var(
            135.0, cutoff=Cutoff.abs_tol(self.cutoff_tol), label="spot:NVDA"
        )
        self.vix: Var[float] = self.state.var(
            16.0, cutoff=Cutoff.abs_tol(0.1), label="VIX"
        )
        self.rate: Var[float] = self.state.var(
            0.045, cutoff=Cutoff.abs_tol(1e-5), label="rate"
        )
        self.denom: Var[float] = self.state.var(2.0, label="guard:denom")
        self.use_inv: Var[bool] = self.state.var(True, label="guard:enabled")

        self.tau: Incr[float] = self.clock.watch_now().map(
            lambda t: max(0.01, 0.25 - t * 0.002),
            cutoff=Cutoff.abs_tol(1e-6),
            label="tau",
        )
        self.regime: Incr[str] = self.vix.watch().map(
            lambda v: "STRESS" if v >= 25.0 else "NORMAL",
            cutoff=Cutoff.equal(),
            label="vol_regime",
        )

        def _eff_vol(r: str) -> Incr[float]:
            if r == "STRESS":
                return self.vix.watch().map(
                    lambda v: (v / 100.0) * 1.25, label="stress_vol"
                )
            return self.vix.watch().map(lambda v: v / 100.0, label="normal_vol")

        self.eff_vol: Incr[float] = self.state.bind(
            self.regime, _eff_vol, label="effective_vol"
        )

        # Safe dynamic division node proving zero phantom recomputations
        def _safe_branch(enabled: bool) -> Incr[float]:
            if not enabled:
                return self.state.const(0.0, label="safe_fallback")
            return self.denom.watch().map(lambda d: round(1.0 / d, 4), label="inv_denom")

        self.safe_ratio: Incr[float] = self.state.bind(
            self.use_inv.watch(), _safe_branch, label="safe_div"
        )

        self.aapl_call: Incr[OptionGreeks] = self.state.map3(
            self.aapl_spot.watch(),
            self.eff_vol,
            self.tau,
            lambda s, v, t: bs_greeks(
                s, 195.0, t, self.rate.stabilized_value, v, qty=100.0, is_call=True
            ),
            label="AAPL_195C",
        )
        self.nvda_put: Incr[OptionGreeks] = self.state.map3(
            self.nvda_spot.watch(),
            self.eff_vol,
            self.tau,
            lambda s, v, t: bs_greeks(
                s, 130.0, t, self.rate.stabilized_value, v, qty=150.0, is_call=False
            ),
            label="NVDA_130P",
        )
        self.net_pv: Incr[float] = self.state.map2(
            self.aapl_call,
            self.nvda_put,
            lambda a, n: round(a.position_value + n.position_value, 2),
            label="net_pv",
        )
        self.net_delta: Incr[float] = self.state.map2(
            self.aapl_call,
            self.nvda_put,
            lambda a, n: round(a.position_delta + n.position_delta, 3),
            label="net_delta",
        )
        self.net_gamma: Incr[float] = self.state.map2(
            self.aapl_call,
            self.nvda_put,
            lambda a, n: round(a.position_gamma + n.position_gamma, 4),
            label="net_gamma",
        )
        self.alert: Incr[str] = self.state.if_(
            self.net_delta.map(lambda d: abs(d) > 35.0, label="delta_breach"),
            self.state.const("HEDGE_REQUIRED", label="alert:hedge"),
            self.state.const("BALANCED", label="alert:ok"),
            label="risk_alert",
        )

        self.obs_regime: Observer[str] = self.state.observe(self.regime)
        self.obs_vol: Observer[float] = self.state.observe(self.eff_vol)
        self.obs_aapl: Observer[OptionGreeks] = self.state.observe(self.aapl_call)
        self.obs_nvda: Observer[OptionGreeks] = self.state.observe(self.nvda_put)
        self.obs_pv: Observer[float] = self.state.observe(self.net_pv)
        self.obs_delta: Observer[float] = self.state.observe(self.net_delta)
        self.obs_gamma: Observer[float] = self.state.observe(self.net_gamma)
        self.obs_alert: Observer[str] = self.state.observe(self.alert)
        self.obs_safe: Observer[float] = self.state.observe(self.safe_ratio)

        self.last_note: str = "Initialized portfolio DAG and stabilized."
        self.last_note_key: str = "note.dag.init"
        self.last_note_params: dict[str, Any] = {}
        self.prev_snapshot_text: str = ""
        self.last_diff: str = ""
        self.state.stabilize()
        self.state.check_invariants()
        self.prev_snapshot_text = self._snapshot_text()

    def _snapshot_text(self) -> str:
        return "\n".join(
            [
                f"clock: {self.clock.now:.2f}d",
                f"regime: {self.obs_regime.value()}",
                f"eff_vol: {self.obs_vol.value() * 100:.2f}%",
                f"AAPL_spot: {self.aapl_spot.value:.2f}",
                f"NVDA_spot: {self.nvda_spot.value:.2f}",
                f"VIX: {self.vix.value:.2f}",
                f"net_pv: {self.obs_pv.value():,.2f}",
                f"net_delta: {self.obs_delta.value():+.3f}",
                f"net_gamma: {self.obs_gamma.value():+.4f}",
                f"risk_alert: {self.obs_alert.value()}",
                f"safe_div: {self.obs_safe.value():.4f}",
            ]
        )

    def apply_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "update"))
        if action == "reset":
            tol = float(payload.get("cutoff_tol", self.cutoff_tol))
            self.__init__(cutoff_tol=tol)  # type: ignore[misc]
            return self.to_dict()

        if "cutoff_tol" in payload:
            tol = max(0.0, float(payload["cutoff_tol"]))
            self.cutoff_tol = tol
            self.aapl_spot.watch().set_cutoff(Cutoff.abs_tol(tol))
            self.nvda_spot.watch().set_cutoff(Cutoff.abs_tol(tol))

        if action == "noise":
            bump = min(0.02, self.cutoff_tol * 0.4) if self.cutoff_tol > 0 else 0.02
            self.aapl_spot.set(round(self.aapl_spot.value + bump, 4))
            self.last_note = (
                f"Applied sub-cutoff tick AAPL +{bump:.4f} "
                f"(tolerance {self.cutoff_tol:.4f}) — downstream pruned."
            )
            self.last_note_key = "note.dag.noise"
            self.last_note_params = {
                "bump": f"{bump:.4f}",
                "tol": f"{self.cutoff_tol:.4f}",
            }
        elif action == "rally":
            self.aapl_spot.set(round(self.aapl_spot.value + 6.5, 2))
            self.last_note = (
                f"AAPL jumped to {self.aapl_spot.value:.2f} — NVDA branch remained untouched."
            )
            self.last_note_key = "note.dag.rally"
            self.last_note_params = {"aapl": f"{self.aapl_spot.value:.2f}"}
        elif action == "vix_spike":
            new_vix = 28.5 if self.vix.value < 25.0 else 15.5
            self.vix.set(new_vix)
            self.clock.advance_clock_by(2.0)
            target = "STRESS" if new_vix >= 25.0 else "NORMAL"
            self.last_note = (
                f"VIX moved to {new_vix:.1f} & Clock +2.0d — bind rewired graph to {target} "
                f"and invalidated old RHS scope."
            )
            self.last_note_key = "note.dag.vix_spike"
            self.last_note_params = {"vix": f"{new_vix:.1f}", "regime": target}
        elif action == "phantom_safe_div":
            if self.use_inv.value:
                self.denom.set(0.0)
                self.use_inv.set(False)
                self.last_note = (
                    "Simultaneously set denom=0.0 and disabled guard: bind.lhs_change ran "
                    "before inv_denom (zero phantom ZeroDivisionError)."
                )
                self.last_note_key = "note.dag.phantom_off"
                self.last_note_params = {}
            else:
                self.denom.set(2.5)
                self.use_inv.set(True)
                self.last_note = "Restored denom=2.5 and re-enabled dynamic inverse branch."
                self.last_note_key = "note.dag.phantom_on"
                self.last_note_params = {}
        else:
            if "aapl" in payload:
                self.aapl_spot.set(float(payload["aapl"]))
            if "nvda" in payload:
                self.nvda_spot.set(float(payload["nvda"]))
            if "vix" in payload:
                self.vix.set(float(payload["vix"]))
            if "rate" in payload:
                self.rate.set(float(payload["rate"]))
            if "advance_days" in payload:
                dt = max(0.0, float(payload["advance_days"]))
                if dt > 0:
                    self.clock.advance_clock_by(dt)
            self.last_note = "Stabilized updated market parameters."
            self.last_note_key = "note.dag.updated"
            self.last_note_params = {}

        self.state.stabilize()
        self.state.check_invariants()
        cur_snap = self._snapshot_text()
        self.last_diff = format_patdiff(
            self.prev_snapshot_text,
            cur_snap,
            old_label=f"cycle #{max(1, self.state.stabilization_num - 1)}",
            new_label=f"cycle #{self.state.stabilization_num}",
        )
        self.prev_snapshot_text = cur_snap
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        nodes = self.state.necessary_nodes()
        node_ids = {n.id for n in nodes}
        aapl_g = self.obs_aapl.value()
        nvda_g = self.obs_nvda.value()
        st = self.state.stats
        return {
            "inputs": {
                "aapl": round(self.aapl_spot.value, 4),
                "nvda": round(self.nvda_spot.value, 4),
                "vix": round(self.vix.value, 2),
                "rate": round(self.rate.value, 4),
                "clock_days": round(self.clock.now, 2),
                "cutoff_tol": self.cutoff_tol,
                "denom": self.denom.value,
                "use_inv": self.use_inv.value,
            },
            "metrics": {
                "regime": self.obs_regime.value(),
                "eff_vol_pct": round(self.obs_vol.value() * 100.0, 2),
                "net_pv": self.obs_pv.value(),
                "net_delta": self.obs_delta.value(),
                "net_gamma": self.obs_gamma.value(),
                "risk_alert": self.obs_alert.value(),
                "safe_ratio": self.obs_safe.value(),
                "aapl_call": {
                    "price": round(aapl_g.price, 3),
                    "delta": round(aapl_g.delta, 4),
                    "gamma": round(aapl_g.gamma, 5),
                    "vega": round(aapl_g.vega, 4),
                    "position_value": round(aapl_g.position_value, 2),
                },
                "nvda_put": {
                    "price": round(nvda_g.price, 3),
                    "delta": round(nvda_g.delta, 4),
                    "gamma": round(nvda_g.gamma, 5),
                    "vega": round(nvda_g.vega, 4),
                    "position_value": round(nvda_g.position_value, 2),
                },
            },
            "stats": {
                "stabilizations": st.stabilizations,
                "necessary_nodes": len(nodes),
                "total_recomputed": st.num_nodes_recomputed,
                "total_cutoff": st.num_nodes_cutoff,
                "total_invalidated": st.num_nodes_invalidated,
                "height_adjustments": st.num_height_adjustments,
                "invariants_ok": True,
            },
            "note": self.last_note,
            "note_key": self.last_note_key,
            "note_params": self.last_note_params,
            "patdiff": self.last_diff,
            "nodes": [
                {
                    "id": n.id,
                    "label": n.label or f"{n.kind_name}#{n.id}",
                    "kind": n.kind_name,
                    "height": n.height,
                    "observed": bool(n.observers),
                    "changed_at": n.changed_at,
                    "recomputed_at": n.recomputed_at,
                    "cutoff": n.cutoff.name,
                    "value": repr(n._value)[:72],
                }
                for n in nodes
            ],
            "edges": [
                {"src": child.id, "dst": n.id}
                for n in nodes
                for _idx, child in n.iter_indexed_children()
                if child.id in node_ids
            ],
            "cycles": [
                {
                    "num": c.stabilization_num,
                    "dur_us": round(c.duration_ns / 1000.0, 2),
                    "recomputed": c.num_recomputed,
                    "changed": c.num_changed,
                    "cutoff": c.num_cutoff,
                    "events": [
                        {
                            "id": e.node_id,
                            "label": e.label,
                            "kind": e.kind,
                            "height": e.height,
                            "outcome": e.outcome,
                            "dur_us": round(e.duration_ns / 1000.0, 2),
                        }
                        for e in c.events
                    ],
                }
                for c in self.tracer.cycles[-24:]
            ],
        }


class OrderBookWorkbench:
    """Live interactive Level-2 Order Book powered by ``MapVar`` / ``IncrMap``."""

    def __init__(self) -> None:
        self.state = State()
        self.map_evals = 0
        self.last_tick_map_evals = 0
        self.last_note = "Initialized L2 order book with 10 bid & 10 ask levels."
        self.last_note_key = "note.book.init"
        self.last_note_params: dict[str, Any] = {}
        self.rng = random.Random(101)

        init_bids = {round(100.00 - i * 0.05, 2): float(120 + i * 45) for i in range(10)}
        init_asks = {round(100.05 + i * 0.05, 2): float(100 + i * 40) for i in range(10)}
        self.bids: MapVar[float, float] = MapVar(self.state, init_bids, label="bids")
        self.asks: MapVar[float, float] = MapVar(self.state, init_asks, label="asks")

        self.bid_band = self.bids.watch().subrange(
            self.state.const((99.80, 100.05)), label="near_bids"
        )
        self.ask_band = self.asks.watch().subrange(
            self.state.const((100.00, 100.25)), label="near_asks"
        )

        def _notional(px: float, qty: float) -> float:
            self.map_evals += 1
            return round(px * qty, 2)

        self.bid_notional = (
            self.bid_band.map_values(_notional, label="bid_notional")
            .unordered_fold(
                init=0.0,
                add=lambda acc, _px, v: acc + v,
                remove=lambda acc, _px, v: acc - v,
                cutoff=Cutoff.abs_tol(1e-6),
                label="near_bid_notional",
            )
        )
        self.ask_notional = (
            self.ask_band.map_values(_notional, label="ask_notional")
            .unordered_fold(
                init=0.0,
                add=lambda acc, _px, v: acc + v,
                remove=lambda acc, _px, v: acc - v,
                cutoff=Cutoff.abs_tol(1e-6),
                label="near_ask_notional",
            )
        )
        self.imbalance = self.state.map2(
            self.bid_notional,
            self.ask_notional,
            lambda b, a: (b - a) / (b + a) if (b + a) > 0 else 0.0,
            label="imbalance",
        )
        self.obs_bid = self.state.observe(self.bid_notional)
        self.obs_ask = self.state.observe(self.ask_notional)
        self.obs_imb = self.state.observe(self.imbalance)
        self.state.stabilize()
        self.last_tick_map_evals = self.map_evals

    def apply_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "quote"))
        if action == "reset":
            self.__init__()  # type: ignore[misc]
            return self.to_dict()

        before_evals = self.map_evals
        if action == "off_touch":
            self.bids.set(99.55, round(self.bids.get(99.55, 500.0) or 500.0, 1) + 250.0)
            self.last_note = (
                "Updated deep off-touch bid ($99.55) outside near-touch band — "
                "0 map_values calls & imbalance cut off."
            )
            self.last_note_key = "note.book.off_touch"
            self.last_note_params = {}
        elif action == "sweep_ask":
            if len(self.asks) > 0:
                best = min(self.asks.data.keys())
                self.asks.remove(best)
                self.last_note = f"Swept best ask level at ${best:.2f}."
                self.last_note_key = "note.book.sweep_ask"
                self.last_note_params = {"price": f"{best:.2f}"}
            else:
                self.last_note = "Ask book is empty; reset to replenish."
                self.last_note_key = "note.book.ask_empty"
                self.last_note_params = {}
        elif action == "burst":
            n = max(1, min(200, int(payload.get("count", 50))))
            for _ in range(n):
                if self.rng.random() < 0.5:
                    px = round(100.00 - self.rng.randint(0, 9) * 0.05, 2)
                    self.bids.set(px, float(self.rng.randint(40, 600)))
                else:
                    px = round(100.05 + self.rng.randint(0, 9) * 0.05, 2)
                    self.asks.set(px, float(self.rng.randint(40, 600)))
            self.last_note = f"Coalesced {n} quote mutations into a single O(|delta|) cycle."
            self.last_note_key = "note.book.burst"
            self.last_note_params = {"count": n}
        else:
            side = str(payload.get("side", "bid"))
            price = round(float(payload.get("price", 100.00)), 2)
            qty = float(payload.get("qty", 150.0))
            target = self.bids if side == "bid" else self.asks
            if qty <= 0:
                target.remove(price)
                self.last_note = f"Removed {side} level at ${price:.2f}."
                self.last_note_key = "note.book.removed"
                self.last_note_params = {"side": side, "price": f"{price:.2f}"}
            else:
                target.set(price, qty)
                self.last_note = f"Set {side} level ${price:.2f} -> {qty:.0f} shares."
                self.last_note_key = "note.book.set"
                self.last_note_params = {
                    "side": side,
                    "price": f"{price:.2f}",
                    "qty": f"{qty:.0f}",
                }

        self.state.stabilize()
        self.state.check_invariants()
        self.last_tick_map_evals = self.map_evals - before_evals
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        bids_sorted = sorted(self.bids.data.items(), key=lambda kv: -kv[0])
        asks_sorted = sorted(self.asks.data.items(), key=lambda kv: kv[0])
        best_bid = bids_sorted[0][0] if bids_sorted else 0.0
        best_ask = asks_sorted[0][0] if asks_sorted else 0.0
        spread = round(best_ask - best_bid, 4) if (bids_sorted and asks_sorted) else 0.0
        return {
            "bids": [
                {"price": px, "qty": q, "in_band": 99.80 <= px <= 100.05}
                for px, q in bids_sorted
            ],
            "asks": [
                {"price": px, "qty": q, "in_band": 100.00 <= px <= 100.25}
                for px, q in asks_sorted
            ],
            "best_bid": best_bid,
            "best_ask": best_ask,
            "spread": spread,
            "near_bid_notional": round(self.obs_bid.value(), 2),
            "near_ask_notional": round(self.obs_ask.value(), 2),
            "imbalance": round(self.obs_imb.value(), 4),
            "total_levels": len(bids_sorted) + len(asks_sorted),
            "last_tick_map_evals": self.last_tick_map_evals,
            "total_map_evals": self.map_evals,
            "stabilizations": self.state.stabilization_num,
            "note": self.last_note,
            "note_key": self.last_note_key,
            "note_params": self.last_note_params,
        }


@dataclass(slots=True)
class _WheelAlarmEntry:
    alarm_id: int
    label: str
    at_tick: int
    alarm: Alarm[str]


class TimingWheelWorkbench:
    """Live interactive hierarchical ``TimingWheel`` visualizer."""

    def __init__(self) -> None:
        self.wheel: TimingWheel[str] = TimingWheel(start_tick=0, level_bits=(6, 4, 4))
        self._next_id = 1
        self.entries: dict[int, _WheelAlarmEntry] = {}
        self.fired_log: list[dict[str, Any]] = []
        self.last_note = "Initialized 3-level hierarchical TimingWheel (level_bits=(6, 4, 4))."
        self.last_note_key = "note.wheel.init"
        self.last_note_params: dict[str, Any] = {}
        for tick, lbl in [
            (8, "market-open-ping"),
            (25, "quote-ttl-check"),
            (64, "level1-cascade-boundary"),
            (180, "risk-snapshot-fix"),
            (620, "eod-settlement-timer"),
        ]:
            self._schedule(tick, lbl)

    def _schedule(self, at_tick: int, label: str) -> None:
        aid = self._next_id
        self._next_id += 1
        alarm = self.wheel.add(at_tick, f"#{aid} {label}")
        self.entries[aid] = _WheelAlarmEntry(
            alarm_id=aid, label=label, at_tick=alarm.at_tick, alarm=alarm
        )

    def apply_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "advance"))
        if action == "reset":
            self.__init__()  # type: ignore[misc]
            return self.to_dict()
        if action == "add":
            delay = max(0, int(payload.get("delay", 15)))
            label = str(payload.get("label", "custom-alarm")).strip()[:40] or "custom-alarm"
            target_tick = self.wheel.now_tick + delay
            self._schedule(target_tick, label)
            self.last_note = f"Scheduled '{label}' at tick {target_tick} (O(1) wheel insert)."
            self.last_note_key = "note.wheel.add"
            self.last_note_params = {"label": label, "tick": target_tick}
        elif action == "cancel":
            aid = int(payload.get("alarm_id", 0))
            entry = self.entries.get(aid)
            if entry is not None and self.wheel.remove(entry.alarm):
                self.last_note = f"Cancelled alarm #{aid} ('{entry.label}') in O(1)."
                self.last_note_key = "note.wheel.cancel"
                self.last_note_params = {"id": aid, "label": entry.label}
            else:
                self.last_note = f"Alarm #{aid} is no longer scheduled."
                self.last_note_key = "note.wheel.not_found"
                self.last_note_params = {"id": aid}
        else:
            step = max(1, min(2000, int(payload.get("step", 25))))
            target = self.wheel.now_tick + step
            fired = self.wheel.advance_clock_to(target)
            for al in fired:
                self.fired_log.append({"at_tick": al.at_tick, "value": al.value})
            self.fired_log = self.fired_log[-40:]
            self.last_note = f"Advanced wheel to tick {target}; fired {len(fired)} alarm(s)."
            self.last_note_key = "note.wheel.advance"
            self.last_note_params = {"tick": target, "count": len(fired)}
        self.wheel.check_invariant()
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        levels: list[dict[str, Any]] = []
        for lvl_idx, wheel_slots in enumerate(self.wheel._wheels):
            live_in_lvl = sum(
                1 for bucket in wheel_slots for a in bucket if not a.is_cancelled
            )
            occupied_slots = sum(
                1 for bucket in wheel_slots if any(not a.is_cancelled for a in bucket)
            )
            levels.append(
                {
                    "level": lvl_idx,
                    "bits": self.wheel.level_bits[lvl_idx],
                    "num_slots": len(wheel_slots),
                    "span_ticks": self.wheel._spans[lvl_idx],
                    "live_alarms": live_in_lvl,
                    "occupied_slots": occupied_slots,
                }
            )
        overflow_live = sum(1 for a in self.wheel._overflow if not a.is_cancelled)
        scheduled: list[dict[str, Any]] = [
            {
                "id": e.alarm_id,
                "label": e.label,
                "at_tick": e.at_tick,
                "delta": max(0, e.at_tick - self.wheel.now_tick),
                "level": e.alarm._level,
                "slot": e.alarm._slot,
            }
            for e in self.entries.values()
            if e.alarm.is_scheduled
        ]
        scheduled.sort(key=lambda x: (int(x["at_tick"]), int(x["id"])))
        return {
            "now_tick": self.wheel.now_tick,
            "scheduled_count": len(self.wheel),
            "next_alarm_tick": self.wheel.next_alarm_tick(),
            "levels": levels,
            "overflow_alarms": overflow_live,
            "scheduled": scheduled,
            "fired_log": list(reversed(self.fired_log)),
            "note": self.last_note,
            "note_key": self.last_note_key,
            "note_params": self.last_note_params,
        }


class L3BookWorkbench:
    """Live Level-3 Order-by-Order BookBuilder workbench (HRT Bookbuilder style)."""

    def __init__(self) -> None:
        self.state = State()
        self.book = L3BookBuilder(self.state)
        self.obs_bid = self.state.observe(self.book.near_bid_notional)
        self.obs_ask = self.state.observe(self.book.near_ask_notional)
        self.obs_imb = self.state.observe(self.book.imbalance)
        self._next_oid = 1001
        self.last_note = "Initialized Level-3 exchange book with 6 resting FIFO orders."
        self.last_note_key = "note.l3.init"
        self.last_note_params: dict[str, Any] = {}

        for side, px, qty in [
            ("bid", 100.00, 120.0),
            ("bid", 100.00, 80.0),
            ("bid", 99.95, 250.0),
            ("ask", 100.05, 100.0),
            ("ask", 100.05, 140.0),
            ("ask", 100.10, 200.0),
        ]:
            self.book.add_order(self._next_oid, side, px, qty)  # type: ignore[arg-type]
            self._next_oid += 1
        self.state.stabilize()
        self.state.check_invariants()

    def apply_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "add"))
        if action == "reset":
            self.__init__()  # type: ignore[misc]
            return self.to_dict()

        if action == "add":
            side_raw = str(payload.get("side", "bid"))
            side: Side = "ask" if side_raw == "ask" else "bid"
            price = round(float(payload.get("price", 100.00)), 2)
            qty = max(1.0, float(payload.get("qty", 100.0)))
            oid = self._next_oid
            self._next_oid += 1
            self.book.add_order(oid, side, price, qty)
            self.last_note = f"Added L3 {side} order #{oid} ({qty:.0f} @ ${price:.2f})."
            self.last_note_key = "note.l3.add"
            self.last_note_params = {
                "oid": oid,
                "side": side,
                "qty": f"{qty:.0f}",
                "price": f"{price:.2f}",
            }
        elif action == "modify":
            oid = int(payload.get("order_id", 0))
            qty = float(payload.get("qty", 50.0))
            ev = self.book.modify_order(oid, qty)
            self.last_note = f"Modified order #{oid} -> {ev.remaining_qty:.0f} shares."
            self.last_note_key = "note.l3.modify"
            self.last_note_params = {"oid": oid, "qty": f"{ev.remaining_qty:.0f}"}
        elif action == "execute":
            oid = int(payload.get("order_id", 0))
            fill = max(1.0, float(payload.get("fill_qty", 50.0)))
            ev = self.book.execute_order(oid, fill)
            self.last_note = (
                f"Executed {ev.qty:.0f} against order #{oid} "
                f"(remaining {ev.remaining_qty:.0f})."
            )
            self.last_note_key = "note.l3.execute"
            self.last_note_params = {
                "oid": oid,
                "fill": f"{ev.qty:.0f}",
                "rem": f"{ev.remaining_qty:.0f}",
            }
        elif action == "delete":
            oid = int(payload.get("order_id", 0))
            self.book.delete_order(oid)
            self.last_note = f"Cancelled resting order #{oid}."
            self.last_note_key = "note.l3.delete"
            self.last_note_params = {"oid": oid}
        elif action == "sweep_top":
            asks = self.book.resting_orders(side="ask", limit=1)
            if asks:
                top = asks[0]
                ev = self.book.execute_order(top.order_id, top.qty)
                self.last_note = (
                    f"Filled top ask order #{top.order_id} ({ev.qty:.0f} @ ${top.price:.2f})."
                )
                self.last_note_key = "note.l3.execute"
                self.last_note_params = {
                    "oid": top.order_id,
                    "fill": f"{ev.qty:.0f}",
                    "rem": "0",
                }
            else:
                self.last_note = "No resting ask orders to execute."
                self.last_note_key = "note.book.ask_empty"
                self.last_note_params = {}

        self.state.stabilize()
        self.state.check_invariants()
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        bb = self.book.best_bid()
        ba = self.book.best_ask()
        spread = self.book.spread()
        orders = self.book.resting_orders(limit=40)
        return {
            "order_count": self.book.order_count,
            "best_bid": bb[0] if bb else 0.0,
            "best_bid_qty": bb[1] if bb else 0.0,
            "best_ask": ba[0] if ba else 0.0,
            "best_ask_qty": ba[1] if ba else 0.0,
            "spread": spread if spread is not None else 0.0,
            "near_bid_notional": round(self.obs_bid.value(), 2),
            "near_ask_notional": round(self.obs_ask.value(), 2),
            "imbalance": round(self.obs_imb.value(), 4),
            "orders": [
                {
                    "order_id": o.order_id,
                    "side": o.side,
                    "price": o.price,
                    "qty": o.qty,
                    "seq": o.seq,
                }
                for o in orders
            ],
            "events": [
                {
                    "seq": ev.seq,
                    "kind": ev.kind.value,
                    "order_id": ev.order_id,
                    "side": ev.side,
                    "price": ev.price,
                    "qty": ev.qty,
                    "remaining_qty": ev.remaining_qty,
                }
                for ev in reversed(self.book.recent_events[-16:])
            ],
            "note": self.last_note,
            "note_key": self.last_note_key,
            "note_params": self.last_note_params,
        }


class AlertDSLWorkbench:
    """Live HeraclesQL-inspired Alerting DSL & Meta-Alert Engine workbench."""

    def __init__(self, *, delta_limit: float = 35.0, for_cycles: int = 2) -> None:
        self.delta_limit = max(1.0, delta_limit)
        self.for_cycles = max(1, min(5, for_cycles))
        self.state = State()
        self.tick_var: Var[int] = self.state.var(0, label="alert:tick")
        self.net_delta: Var[float] = self.state.var(14.0, label="sig:net_delta")
        self.vix: Var[float] = self.state.var(17.0, label="sig:vix")
        self.spread: Var[float] = self.state.var(0.05, label="sig:spread")
        self.latency_ms: Var[float] = self.state.var(12.0, label="sig:latency_ms")

        signals: dict[str, Incr[float]] = {
            "net_delta": self.net_delta.watch(),
            "vix": self.vix.watch(),
            "spread": self.spread.watch(),
            "latency_ms": self.latency_ms.watch(),
        }
        rules = [
            AlertRule(
                name="delta_exposure_breach",
                expr=(Metric("net_delta").abs() > self.delta_limit) & (Metric("vix") >= 20.0),
                severity="critical",
                for_cycles=self.for_cycles,
            ),
            AlertRule(
                name="vol_surge_avg3",
                expr=Metric("vix").rolling_avg(3) > 24.0,
                severity="warning",
                for_cycles=1,
            ),
            AlertRule(
                name="book_spread_wide",
                expr=(Metric("spread") > 0.15) | (Metric("latency_ms") > 40.0),
                severity="warning",
                for_cycles=2,
            ),
            AlertRule(
                name="latency_jump_delta",
                expr=Metric("latency_ms").delta(1) > 15.0,
                severity="info",
                for_cycles=1,
            ),
        ]
        compiled = [r.compile(self.state, signals, tick_clock=self.tick_var.watch()) for r in rules]
        self.meta_node = compile_meta_alerts(
            self.state, compiled, flap_threshold=3, storm_streak=3
        )
        self.eval_obs: list[Observer[AlertEvaluation]] = [self.state.observe(n) for n in compiled]
        self.meta_obs: Observer[list[MetaAlertFinding]] = self.state.observe(self.meta_node)

        self.last_note = (
            "Compiled 4 typed HeraclesQL-style alert rules + Meta-Alert monitor into DAG."
        )
        self.last_note_key = "note.alerts.init"
        self.last_note_params: dict[str, Any] = {}
        self.state.stabilize()
        self.state.check_invariants()

    def _tick_stabilize(self) -> None:
        self.tick_var.set(self.tick_var.value + 1)
        self.state.stabilize()
        self.state.check_invariants()

    def apply_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "evaluate"))
        if action == "reset" or action == "recompile":
            d_lim = float(payload.get("delta_limit", self.delta_limit))
            f_cyc = int(payload.get("for_cycles", self.for_cycles))
            self.__init__(delta_limit=d_lim, for_cycles=f_cyc)  # type: ignore[misc]
            if action == "recompile":
                self.last_note = (
                    f"Recompiled Alert DSL rules (|net_delta| > {self.delta_limit:g}, "
                    f"for {self.for_cycles} cycles)."
                )
                self.last_note_key = "note.alerts.recompile"
                self.last_note_params = {
                    "limit": f"{self.delta_limit:g}",
                    "cycles": self.for_cycles,
                }
            return self.to_dict()

        if action == "simulate_flap":
            # Oscillate latency sharply to trigger flapping meta-alert
            for lat in [5.0, 35.0, 6.0, 38.0, 7.0]:
                self.latency_ms.set(lat)
                self._tick_stabilize()
            self.last_note = (
                "Injected 5 oscillating latency ticks — Meta-Alert detected rule flapping."
            )
            self.last_note_key = "note.alerts.flap"
            self.last_note_params = {}
            return self.to_dict()

        if action == "simulate_storm":
            self.net_delta.set(self.delta_limit + 12.0)
            self.vix.set(29.0)
            for _ in range(3):
                self._tick_stabilize()
            self.last_note = (
                "Injected 3 consecutive stress ticks — critical rule firing & storm meta-alert "
                "active."
            )
            self.last_note_key = "note.alerts.storm"
            self.last_note_params = {}
            return self.to_dict()

        if "net_delta" in payload:
            self.net_delta.set(float(payload["net_delta"]))
        if "vix" in payload:
            self.vix.set(float(payload["vix"]))
        if "spread" in payload:
            self.spread.set(float(payload["spread"]))
        if "latency_ms" in payload:
            self.latency_ms.set(float(payload["latency_ms"]))
        self._tick_stabilize()
        self.last_note = f"Evaluated compiled Alert DSL DAG at tick #{self.tick_var.value}."
        self.last_note_key = "note.alerts.eval"
        self.last_note_params = {"tick": self.tick_var.value}
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        evals = [obs.value() for obs in self.eval_obs]
        metas = self.meta_obs.value()
        return {
            "tick": self.tick_var.value,
            "config": {"delta_limit": self.delta_limit, "for_cycles": self.for_cycles},
            "signals": {
                "net_delta": round(self.net_delta.value, 2),
                "vix": round(self.vix.value, 2),
                "spread": round(self.spread.value, 3),
                "latency_ms": round(self.latency_ms.value, 1),
            },
            "rules": [
                {
                    "name": ev.name,
                    "severity": ev.severity,
                    "status": ev.status.value,
                    "raw_matched": ev.raw_matched,
                    "consecutive": ev.consecutive_matches,
                    "for_cycles": ev.for_cycles,
                    "transitions": ev.transitions,
                    "expr": ev.rendered_expr,
                }
                for ev in evals
            ],
            "meta_alerts": [
                {
                    "rule_name": m.rule_name,
                    "kind": m.kind,
                    "detail": m.detail,
                    "transitions": m.transitions,
                }
                for m in metas
            ],
            "summary": {
                "firing": sum(1 for e in evals if e.status.value == "firing"),
                "pending": sum(1 for e in evals if e.status.value == "pending"),
                "ok": sum(1 for e in evals if e.status.value == "ok"),
                "meta_count": len(metas),
            },
            "note": self.last_note,
            "note_key": self.last_note_key,
            "note_params": self.last_note_params,
        }


class CookWorkbench:
    """Interactive Two Sigma Cook DRF Fair Scheduler & Preemption workbench."""

    def __init__(self) -> None:
        self.scheduler = CookScheduler(ResourcePool(cpus=32.0, mem_gb=128.0, gpus=8))
        self.scheduler.submit(
            user="quant-alpha",
            name="sp500-factor-backtest",
            cpus=12.0,
            mem_gb=48.0,
            gpus=3,
            priority=40,
            duration_ticks=6,
        )
        self.scheduler.submit(
            user="quant-alpha",
            name="tick-replay-sweep",
            cpus=12.0,
            mem_gb=48.0,
            gpus=3,
            priority=30,
            duration_ticks=7,
        )
        self.scheduler.submit(
            user="ml-research",
            name="orderflow-transformer",
            cpus=8.0,
            mem_gb=32.0,
            gpus=2,
            priority=60,
            duration_ticks=5,
        )
        self.last_note = (
            "Initialized 32-CPU / 128GB / 8-GPU cluster at 100% utilization "
            "(quant-alpha 75% DRF, ml-research 25% DRF)."
        )
        self.last_note_key = "note.cook.init"
        self.last_note_params: dict[str, Any] = {}

    def apply_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "submit"))
        if action == "reset":
            self.__init__()  # type: ignore[misc]
            return self.to_dict()

        if action == "step":
            ticks = max(1, min(20, int(payload.get("ticks", 1))))
            done = self.scheduler.step(ticks)
            self.last_note = (
                f"Advanced cluster clock to tick #{self.scheduler.now_tick}; "
                f"completed {done} job(s)."
            )
            self.last_note_key = "note.cook.step"
            self.last_note_params = {"tick": self.scheduler.now_tick, "done": done}
            return self.to_dict()

        before_preempts = len(self.scheduler.preemptions)
        if action == "urgent_preempt":
            job = self.scheduler.submit(
                user="risk-desk",
                name="intraday-var-stress",
                cpus=8.0,
                mem_gb=32.0,
                gpus=2,
                priority=95,
                duration_ticks=4,
            )
        else:
            job = self.scheduler.submit(
                user=str(payload.get("user", "risk-desk")),
                name=str(payload.get("name", "alpha-job")),
                cpus=float(payload.get("cpus", 8.0)),
                mem_gb=float(payload.get("mem_gb", 32.0)),
                gpus=int(payload.get("gpus", 2)),
                priority=int(payload.get("priority", 80)),
                duration_ticks=int(payload.get("duration_ticks", 4)),
            )

        delta_preempts = len(self.scheduler.preemptions) - before_preempts
        if delta_preempts > 0:
            self.last_note = (
                f"Dispatched {job.job_id} ({job.user}) via DRF preemption "
                f"({delta_preempts} over-share job(s) preempted)."
            )
            self.last_note_key = "note.cook.preempted"
            self.last_note_params = {
                "jid": job.job_id,
                "user": job.user,
                "count": delta_preempts,
            }
        else:
            self.last_note = (
                f"Submitted {job.job_id} ({job.user}) -> status={job.status.value}."
            )
            self.last_note_key = "note.cook.submitted"
            self.last_note_params = {
                "jid": job.job_id,
                "user": job.user,
                "status": job.status.value,
            }
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        out = self.scheduler.to_dict()
        out["note"] = self.last_note
        out["note_key"] = self.last_note_key
        out["note_params"] = self.last_note_params
        return out


class MementoWorkbench:
    """Interactive Two Sigma Memento provenance cache & FastFreeze checkpoint workbench."""

    def __init__(self) -> None:
        self.state = State()
        self.store = MementoStore()
        self.spot: Var[float] = self.state.var(190.0, label="mem:spot")
        self.vol: Var[float] = self.state.var(0.22, label="mem:vol")
        self.alpha_w: Var[float] = self.state.var(1.25, label="mem:alpha_w")

        self.fair_val = memento_map2(
            self.state,
            self.store,
            self.spot.watch(),
            self.vol.watch(),
            lambda s, v: round(bs_greeks(s, 195.0, 0.25, 0.045, v, 100.0, True).position_value, 2),
            name="bs_call_pv",
            version="v1",
        )
        self.alpha_score = memento_map2(
            self.state,
            self.store,
            self.fair_val,
            self.alpha_w.watch(),
            lambda pv, w: round(pv * w, 2),
            name="weighted_alpha_pv",
            version="v1",
        )
        self.obs_pv = self.state.observe(self.fair_val)
        self.obs_score = self.state.observe(self.alpha_score)
        self.state.stabilize()
        self.state.check_invariants()

        self.checkpoints = CheckpointManager(
            self.state,
            {"spot": self.spot, "vol": self.vol, "alpha_w": self.alpha_w},
        )
        self.checkpoints.freeze("baseline")
        self.last_diff = ""
        self.last_note = (
            "Initialized Memento SHA-256 provenance DAG and sealed FastFreeze baseline ff-001."
        )
        self.last_note_key = "note.memento.init"
        self.last_note_params: dict[str, Any] = {}

    def apply_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "evaluate"))
        if action == "reset":
            self.__init__()  # type: ignore[misc]
            return self.to_dict()

        if action == "freeze":
            label = str(payload.get("label", "snapshot")).strip()[:36] or "snapshot"
            cp = self.checkpoints.freeze(label)
            self.last_note = f"Sealed FastFreeze checkpoint {cp.checkpoint_id} ({cp.label})."
            self.last_note_key = "note.memento.freeze"
            self.last_note_params = {"cid": cp.checkpoint_id, "label": cp.label}
            return self.to_dict()

        if action == "restore":
            cid = str(payload.get("checkpoint_id", "ff-001"))
            hits_before = self.store.hits
            cp, diff = self.checkpoints.restore(cid)
            new_hits = self.store.hits - hits_before
            self.last_diff = diff
            self.last_note = (
                f"Restored FastFreeze {cp.checkpoint_id} ({cp.label}) — "
                f"{new_hits} SHA-256 Memento cache hit(s)."
            )
            self.last_note_key = "note.memento.restore"
            self.last_note_params = {
                "cid": cp.checkpoint_id,
                "label": cp.label,
                "hits": new_hits,
            }
            return self.to_dict()

        if action == "oscillate":
            cur_spot = self.spot.value
            cur_vol = self.vol.value
            hits_before = self.store.hits
            self.spot.set(round(cur_spot + 8.5, 2))
            self.vol.set(round(min(0.8, cur_vol + 0.06), 4))
            self.state.stabilize()
            self.spot.set(cur_spot)
            self.vol.set(cur_vol)
            self.state.stabilize()
            self.state.check_invariants()
            new_hits = self.store.hits - hits_before
            self.last_note = (
                f"Executed A->B->A regime round-trip — return leg scored "
                f"{new_hits} SHA-256 Memento cache hit(s)."
            )
            self.last_note_key = "note.memento.oscillate"
            self.last_note_params = {"hits": new_hits}
            return self.to_dict()

        hits_before = self.store.hits
        if "spot" in payload:
            self.spot.set(round(float(payload["spot"]), 2))
        if "vol" in payload:
            self.vol.set(round(max(0.05, min(1.5, float(payload["vol"]))), 4))
        if "alpha_w" in payload:
            self.alpha_w.set(round(float(payload["alpha_w"]), 3))
        self.state.stabilize()
        self.state.check_invariants()
        new_hits = self.store.hits - hits_before
        self.last_note = (
            f"Stabilized Memento DAG (cycle #{self.state.stabilization_num}, "
            f"+{new_hits} cache hit(s))."
        )
        self.last_note_key = "note.memento.eval"
        self.last_note_params = {"cycle": self.state.stabilization_num, "hits": new_hits}
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        return {
            "inputs": {
                "spot": self.spot.value,
                "vol": self.vol.value,
                "alpha_w": self.alpha_w.value,
            },
            "outputs": {
                "fair_val": self.obs_pv.value(),
                "alpha_score": self.obs_score.value(),
            },
            "stats": {
                "hits": self.store.hits,
                "misses": self.store.misses,
                "hit_rate_pct": self.store.hit_rate_pct,
                "cached_entries": len(self.store),
                "checkpoints_count": len(self.checkpoints.checkpoints),
                "stabilizations": self.state.stabilization_num,
            },
            "checkpoints": [cp.to_dict() for cp in reversed(self.checkpoints.checkpoints)],
            "provenance": [r.to_dict() for r in reversed(self.store.history[-14:])],
            "patdiff": self.last_diff,
            "note": self.last_note,
            "note_key": self.last_note_key,
            "note_params": self.last_note_params,
        }


class BlazingMQWorkbench:
    """Interactive Bloomberg BlazingMQ-inspired broker + DAG metrics workbench."""

    def __init__(self, mode: RoutingMode = RoutingMode.PRIORITY) -> None:
        self.state = State()
        self.queue = BlazingQueue(
            "bmq://quant.ticks/btc-perp",
            mode=mode,
            max_delivery_attempts=3,
            high_watermark=6,
            low_watermark=2,
        )
        self.metrics_obs: Observer[QueueMetrics] = self.state.observe(
            self.queue.attach_state(self.state)
        )
        self.queue.register_consumer("risk-engine-a", app_id="risk-engine", priority=100)
        self.queue.register_consumer("risk-engine-b", app_id="risk-engine", priority=50)
        self.queue.register_consumer("audit-logger", app_id="audit-log", priority=80)

        self._tick_seq = 0
        self.queue.publish({"sym": "BTC-PERP", "px": 94250.0, "qty": 2.5}, dedup_key="init-1")
        self.queue.publish({"sym": "ETH-PERP", "px": 3420.5, "qty": 14.0}, dedup_key="init-2")
        self.queue.dispatch()
        self.queue.process_inflight()
        self.state.stabilize()
        self.state.check_invariants()

        self.last_note = (
            f"Initialized BlazingMQ broker ({mode.value}) with 3 consumers & DAG metrics observer."
        )
        self.last_note_key = "note.bmq.init"
        self.last_note_params: dict[str, Any] = {"mode": mode.value}

    def apply_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "publish"))
        if action in ("reset", "set_mode"):
            raw_mode = str(payload.get("mode", self.queue.mode.value)).upper()
            try:
                new_mode = RoutingMode(raw_mode)
            except ValueError:
                new_mode = RoutingMode.PRIORITY
            self.__init__(mode=new_mode)  # type: ignore[misc]
            if action == "set_mode":
                self.last_note = f"Switched BlazingMQ routing strategy to {new_mode.value}."
                self.last_note_key = "note.bmq.mode"
                self.last_note_params = {"mode": new_mode.value}
            return self.to_dict()

        if action == "toggle_consumer":
            cid = str(payload.get("consumer_id", "risk-engine-a"))
            target = next((c for c in self.queue.consumers if c.consumer_id == cid), None)
            if target is None:
                raise ValueError(f"Unknown consumer: {cid}")
            requeued = self.queue.set_consumer_online(cid, not target.online)
            self.state.stabilize()
            status_txt = "ONLINE" if target.online else "OFFLINE"
            self.last_note = (
                f"Consumer {cid} -> {status_txt} ({requeued} inflight message(s) failed over)."
            )
            self.last_note_key = "note.bmq.consumer"
            self.last_note_params = {"cid": cid, "status": status_txt, "requeued": requeued}
            return self.to_dict()

        if action == "poison_drill":
            self._tick_seq += 1
            self.queue.publish(
                {"sym": "BTC-PERP", "px": "NaN_CORRUPT_FRAME", "seq": self._tick_seq},
                poison=True,
            )
            self.queue.publish(
                {"sym": "BTC-PERP", "px": round(94250.0 + self._tick_seq * 12.5, 2), "qty": 3.0}
            )
            quarantined = 0
            confirmed = 0
            for _ in range(self.queue.max_delivery_attempts):
                self.queue.dispatch()
                res = self.queue.process_inflight()
                quarantined += res["quarantined"]
                confirmed += res["confirmed"]
            self.state.stabilize()
            self.state.check_invariants()
            self.last_note = (
                f"Poison-pill drill complete: quarantined {quarantined} corrupt message(s), "
                f"confirmed {confirmed} healthy message(s)."
            )
            self.last_note_key = "note.bmq.poison"
            self.last_note_params = {"quarantined": quarantined, "confirmed": confirmed}
            return self.to_dict()

        if action == "dispatch":
            dispatched = self.queue.dispatch()
            res = self.queue.process_inflight()
            self.state.stabilize()
            self.state.check_invariants()
            self.last_note = (
                f"Dispatched {len(dispatched)} message(s) -> confirmed {res['confirmed']}, "
                f"nacked {res['nacked']}, quarantined {res['quarantined']}."
            )
            self.last_note_key = "note.bmq.dispatch"
            self.last_note_params = {
                "dispatched": len(dispatched),
                "confirmed": res["confirmed"],
                "nacked": res["nacked"],
                "quarantined": res["quarantined"],
            }
            return self.to_dict()

        if action == "burst":
            count = max(1, min(10, int(payload.get("count", 6))))
            dedup = bool(payload.get("dedup_test", False))
            created = 0
            for i in range(count):
                self._tick_seq += 1
                dk = "dup-burst-key" if (dedup and i > 0) else None
                msgs = self.queue.publish(
                    {
                        "sym": "BTC-PERP" if i % 2 == 0 else "ETH-PERP",
                        "px": round(94200.0 + self._tick_seq * 4.5, 2),
                        "qty": round(1.0 + (i % 4) * 0.5, 1),
                    },
                    dedup_key=dk,
                )
                created += len(msgs)
            self.state.stabilize()
            self.state.check_invariants()
            self.last_note = (
                f"Published burst ({created} enqueued, depth={self.queue.depth()}, "
                f"backpressure={'ON' if self.queue.backpressure_active else 'OFF'})."
            )
            self.last_note_key = "note.bmq.burst"
            self.last_note_params = {
                "created": created,
                "depth": self.queue.depth(),
                "bp": "ON" if self.queue.backpressure_active else "OFF",
            }
            return self.to_dict()

        # Default: publish single message (normal or poison)
        self._tick_seq += 1
        poison = bool(payload.get("poison", False))
        dedup_key_raw = str(payload.get("dedup_key", "")).strip()
        dedup_key = dedup_key_raw or None
        created_msgs = self.queue.publish(
            {
                "sym": str(payload.get("symbol", "BTC-PERP")),
                "px": round(94250.0 + self._tick_seq * 7.25, 2),
                "seq": self._tick_seq,
            },
            dedup_key=dedup_key,
            poison=poison,
        )
        self.state.stabilize()
        self.state.check_invariants()
        if not created_msgs and dedup_key:
            self.last_note = f"Suppressed duplicate message with dedup_key='{dedup_key}'."
            self.last_note_key = "note.bmq.dedup"
            self.last_note_params = {"key": dedup_key}
        else:
            self.last_note = (
                f"Published {len(created_msgs)} message(s) in {self.queue.mode.value} mode "
                f"(depth={self.queue.depth()})."
            )
            self.last_note_key = "note.bmq.publish"
            self.last_note_params = {
                "count": len(created_msgs),
                "mode": self.queue.mode.value,
                "depth": self.queue.depth(),
            }
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        snap = self.queue.snapshot()
        obs_m = self.metrics_obs.value()
        snap["dag_observed_depth"] = obs_m.depth
        snap["dag_stabilizations"] = self.state.stabilization_num
        snap["note"] = self.last_note
        snap["note_key"] = self.last_note_key
        snap["note_params"] = self.last_note_params
        return snap


class MemrayWorkbench:
    """Interactive Bloomberg Memray / pytest-memray stabilization memory profiler."""

    def __init__(self) -> None:
        self.workload = "dag_options"
        self.limit_kib = 512.0
        self._last_report: MemoryReport | None = None
        self._retained_leak_sink: list[bytes] = []
        self.last_note = "Ready to profile stabilize DAG memory allocations with Memray engine."
        self.last_note_key = "note.memray.init"
        self.last_note_params: dict[str, Any] = {}

    def _run_profile(self, workload: str, limit_kib: float) -> MemoryReport:
        self.workload = workload
        self.limit_kib = max(32.0, min(8192.0, limit_kib))
        budget_bytes = int(self.limit_kib * 1024)
        self._retained_leak_sink.clear()

        with MemoryProfiler(
            label=f"stabilize:{workload}",
            top_n=8,
            budget_bytes=budget_bytes,
            leak_threshold_bytes=24 * 1024,
        ) as prof:
            if workload == "incrmap_book":
                st = State()
                book: MapVar[int, tuple[float, float]] = MapVar(
                    st,
                    {i: (100.0 + i * 0.05, 10.0 + (i % 7)) for i in range(600)},
                    label="memray:book",
                )
                notional = (
                    book.watch()
                    .map_values(lambda _k, pq: pq[0] * pq[1])
                    .unordered_fold(
                        init=0.0,
                        add=lambda a, _k, v: a + v,
                        remove=lambda a, _k, v: a - v,
                    )
                )
                obs = st.observe(notional)
                st.stabilize()
                for tick in range(120):
                    book.set(tick % 600, (100.0 + (tick % 40) * 0.05, 15.0 + tick * 0.1))
                    st.stabilize()
                _ = obs.value()
            elif workload == "leak_stress":
                st = State()
                src = st.var(100.0, label="memray:leak_src")
                out = src.watch().map(lambda x: x * 1.01, label="memray:leak_out")
                obs = st.observe(out)
                st.stabilize()
                # Deliberately retain un-freed buffers to demonstrate leak & budget detection
                for tick in range(36):
                    src.set(100.0 + tick * 0.5)
                    st.stabilize()
                    self._retained_leak_sink.append(bytes(4096))
                _ = obs.value()
            else:
                st = State()
                spots = [st.var(100.0 + i * 2.0, label=f"s{i}") for i in range(10)]
                vol = st.var(0.22, label="vol")
                opts = [
                    st.map2(
                        spots[i % 10].watch(),
                        vol.watch(),
                        lambda s, v, k=100.0 + (i % 15): bs_greeks(  # type: ignore[misc]
                            s, k, 0.25, 0.045, v, 10.0, True
                        ).position_value,
                        cutoff=Cutoff.abs_tol(1e-4),
                    )
                    for i in range(120)
                ]
                total = st.unordered_array_fold(
                    opts,
                    init=0.0,
                    add=lambda a, v: a + v,
                    remove=lambda a, v: a - v,
                )
                obs = st.observe(total)
                st.stabilize()
                for tick in range(40):
                    spots[tick % 10].set(101.0 + (tick % 10) * 2.0 + (tick % 5) * 0.3)
                    st.stabilize()
                _ = obs.value()

        assert prof.report is not None
        self._last_report = prof.report
        if prof.report.budget_passed and not prof.report.leak_suspected:
            self.last_note = (
                f"Profiled {workload}: peak {prof.report.peak_kib:.1f} KiB "
                f"(within {self.limit_kib:.0f} KiB budget, no leaks detected)."
            )
            self.last_note_key = "note.memray.pass"
        elif not prof.report.budget_passed:
            self.last_note = (
                f"Budget EXCEEDED on {workload}: peak {prof.report.peak_kib:.1f} KiB "
                f"> limit {self.limit_kib:.0f} KiB."
            )
            self.last_note_key = "note.memray.exceeded"
        else:
            self.last_note = (
                f"Leak signal on {workload}: net retained {prof.report.net_retained_kib:+.1f} KiB "
                f"(peak {prof.report.peak_kib:.1f} KiB)."
            )
            self.last_note_key = "note.memray.leak"
        self.last_note_params = {
            "workload": workload,
            "peak": f"{prof.report.peak_kib:.1f}",
            "limit": f"{self.limit_kib:.0f}",
            "retained": f"{prof.report.net_retained_kib:+.1f}",
        }
        return prof.report

    def apply_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "profile"))
        if action == "reset":
            self._retained_leak_sink.clear()
            self._run_profile("dag_options", 512.0)
            return self.to_dict()
        workload = str(payload.get("workload", self.workload))
        if workload not in ("dag_options", "incrmap_book", "leak_stress"):
            workload = "dag_options"
        limit_kib = float(payload.get("limit_kib", self.limit_kib))
        self._run_profile(workload, limit_kib)
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        if self._last_report is None:
            self._run_profile(self.workload, self.limit_kib)
        assert self._last_report is not None
        return {
            "workload": self.workload,
            "limit_kib": self.limit_kib,
            "report": self._last_report.to_dict(),
            "note": self.last_note,
            "note_key": self.last_note_key,
            "note_params": self.last_note_params,
        }


class CausalWorkbench:
    """Interactive Bloomberg Causal-TS time-series causal discovery & live DAG workbench."""

    def __init__(self) -> None:
        self.include_time_index = True
        self.trend_strength = 0.08
        self.max_lag = 2
        self.alpha = 0.02
        self.shock_var = "EFFR_SHOCK"
        self.shock_sigma = 1.5
        self._graph: CausalGraph | None = None
        self._predictions: dict[str, float] = {}
        self.last_note = "Discovered lagged causal graph with CDNOTS nonstationary conditioning."
        self.last_note_key = "note.causal.init"
        self.last_note_params: dict[str, Any] = {}

    def _run_discovery(self) -> None:
        dataset = generate_quant_causal_dataset(
            n_samples=120,
            trend_strength=self.trend_strength,
            seed=42,
        )
        graph = discover_causal_graph(
            dataset,
            max_lag=self.max_lag,
            alpha=self.alpha,
            include_time_index=self.include_time_index,
        )
        self._graph = graph

        # Compile discovered causal DAG directly into a live stabilize.State!
        st = State()
        inputs: dict[str, Var[float]] = {
            name: st.var(self.shock_sigma if name == self.shock_var else 0.0, label=f"in:{name}")
            for name in graph.variables
        }
        preds = compile_causal_dag(st, graph, inputs)
        observers = {name: st.observe(node) for name, node in preds.items()}
        st.stabilize()
        st.check_invariants()
        self._predictions = {name: round(obs.value(), 4) for name, obs in observers.items()}

        if self.include_time_index:
            self.last_note = (
                f"CDNOTS ON: discovered {len(graph.edges)} causal edge(s) and suppressed "
                f"{graph.spurious_suppressed} spurious trend link(s)."
            )
            self.last_note_key = "note.causal.cdnots_on"
            self.last_note_params = {
                "edges": len(graph.edges),
                "suppressed": graph.spurious_suppressed,
            }
        else:
            self.last_note = (
                f"CDNOTS OFF (naive Granger): discovered {len(graph.edges)} edge(s) — "
                f"shared secular drift may create spurious links."
            )
            self.last_note_key = "note.causal.cdnots_off"
            self.last_note_params = {"edges": len(graph.edges)}

    def apply_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "discover"))
        if action == "reset":
            self.include_time_index = True
            self.trend_strength = 0.08
            self.max_lag = 2
            self.alpha = 0.02
            self.shock_var = "EFFR_SHOCK"
            self.shock_sigma = 1.5
            self._run_discovery()
            return self.to_dict()

        if "include_time_index" in payload:
            self.include_time_index = bool(payload["include_time_index"])
        if "trend_strength" in payload:
            self.trend_strength = max(0.0, min(0.25, float(payload["trend_strength"])))
        if "max_lag" in payload:
            self.max_lag = max(1, min(3, int(payload["max_lag"])))
        if "alpha" in payload:
            self.alpha = max(0.001, min(0.15, float(payload["alpha"])))
        if "shock_var" in payload:
            cand = str(payload["shock_var"])
            if cand in ("EFFR_SHOCK", "VIX", "BTC_RET", "ETH_RET", "GOLD_DRIFT"):
                self.shock_var = cand
        if "shock_sigma" in payload:
            self.shock_sigma = max(-5.0, min(5.0, float(payload["shock_sigma"])))
        self._run_discovery()
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        if self._graph is None:
            self._run_discovery()
        assert self._graph is not None
        return {
            "config": {
                "include_time_index": self.include_time_index,
                "trend_strength": round(self.trend_strength, 3),
                "max_lag": self.max_lag,
                "alpha": self.alpha,
                "shock_var": self.shock_var,
                "shock_sigma": round(self.shock_sigma, 2),
            },
            "graph": self._graph.to_dict(),
            "dag_predictions": self._predictions,
            "note": self.last_note,
            "note_key": self.last_note_key,
            "note_params": self.last_note_params,
        }


_BUGGY_SAMPLE_SV = """\
// Deliberate RTL hazards to verify svlangserver static lint rules
module unsafe_order_gate (
  input  logic        clk,
  input  logic [31:0] price_in,
  output logic [31:0] quote_out
);
  always_ff @(posedge clk) begin
    quote_out = price_in + 32'd1; // SV003: blocking '=' inside always_ff!
  end

  external_mac_ip u_mac (
    .clk (clk)
  );
endmodule
"""


class RtlWorkbench:
    """Interactive IMC svlangserver-inspired SystemVerilog RTL & DAG compiler workbench."""

    def __init__(self) -> None:
        self.source: str = DEFAULT_SAMPLE_SV
        self.analysis = parse_systemverilog(self.source)
        self.last_note = (
            f"Indexed {len(self.analysis.modules)} SystemVerilog module(s) with "
            f"{len(self.analysis.diagnostics)} diagnostic(s)."
        )
        self.last_note_key = "note.rtl.init"
        self.last_note_params: dict[str, Any] = {
            "mods": len(self.analysis.modules),
            "diags": len(self.analysis.diagnostics),
        }

    def apply_update(
        self,
        payload: dict[str, Any],
        *,
        portfolio_state: State | None = None,
    ) -> dict[str, Any]:
        action = str(payload.get("action", "analyze"))
        if action == "reset":
            self.__init__()  # type: ignore[misc]
            return self.to_dict()

        if action == "compile_dag" and portfolio_state is not None:
            self.source = export_dag_to_sv(
                portfolio_state, top_module="stabilize_portfolio_fpga"
            )
            self.analysis = parse_systemverilog(self.source)
            self.last_note = (
                f"Compiled live Portfolio DAG into {self.analysis.line_count}-line "
                f"pipelined SystemVerilog ({len(self.analysis.modules)} modules, 0 errors)."
            )
            self.last_note_key = "note.rtl.compiled"
            self.last_note_params = {
                "lines": self.analysis.line_count,
                "mods": len(self.analysis.modules),
            }
            return self.to_dict()

        if action == "inject_bug":
            self.source = _BUGGY_SAMPLE_SV
            self.analysis = parse_systemverilog(self.source)
            self.last_note = (
                f"Static RTL lint detected {len(self.analysis.diagnostics)} hazard(s) "
                f"(blocking '=' in always_ff, missing reset, external IP)."
            )
            self.last_note_key = "note.rtl.bug"
            self.last_note_params = {"diags": len(self.analysis.diagnostics)}
            return self.to_dict()

        raw_src = str(payload.get("source", self.source))
        if len(raw_src) > 65_536:
            raise ValueError("SystemVerilog source exceeds 64 KiB limit")
        self.source = raw_src
        self.analysis = parse_systemverilog(self.source)
        self.last_note = (
            f"Indexed {len(self.analysis.modules)} module(s), "
            f"{sum(len(m.ports) for m in self.analysis.modules)} port(s), "
            f"{len(self.analysis.diagnostics)} diagnostic(s)."
        )
        self.last_note_key = "note.rtl.analyzed"
        self.last_note_params = {
            "mods": len(self.analysis.modules),
            "ports": sum(len(m.ports) for m in self.analysis.modules),
            "diags": len(self.analysis.diagnostics),
        }
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "analysis": self.analysis.to_dict(),
            "note": self.last_note,
            "note_key": self.last_note_key,
            "note_params": self.last_note_params,
        }


class TelemetryWorkbench:
    """Interactive IMC telerista (LANZ) + ifwatch (NIC) + peekaboo (Host) workbench."""

    def __init__(self) -> None:
        self.lanz = LanzTelemetryMonitor()
        self.ifwatch = InterfaceWatcher()
        self.last_note = (
            "Monitoring 4 Arista LANZ switch ports (IncrMap), 4 low-latency NICs, "
            "and live host hardware telemetry."
        )
        self.last_note_key = "note.tel.init"
        self.last_note_params: dict[str, Any] = {}

    def apply_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "ingest"))
        if action == "reset":
            self.__init__()  # type: ignore[misc]
            return self.to_dict()

        if action == "microburst":
            self.lanz.ingest("Ethernet1/1", queue_depth_kb=268.0, tx_drops=4)
            self.lanz.ingest("Ethernet1/2", queue_depth_kb=104.0, tx_drops=0)
            self.last_note = (
                "Injected exchange-open LANZ microburst on Ethernet1/1 (268 KB, 4 TX drops)."
            )
            self.last_note_key = "note.tel.microburst"
            self.last_note_params = {"port": "Ethernet1/1", "depth": "268.0", "drops": 4}
            return self.to_dict()

        if action == "drain":
            for idx, port in enumerate(self.lanz.ports):
                self.lanz.ingest(port, queue_depth_kb=10.0 + idx * 3.0, tx_drops=0)
            self.last_note = "Drained all Arista LANZ switch queues back to normal baseline."
            self.last_note_key = "note.tel.drain"
            self.last_note_params = {}
            return self.to_dict()

        if action == "toggle_nic":
            name = str(payload.get("interface", "sfp0"))
            nic = self.ifwatch.interfaces.get(name)
            if nic is None:
                raise ValueError(f"Unknown interface: {name}")
            ev = self.ifwatch.set_link(name, link_up=not nic.link_up)
            self.last_note = (
                f"ifwatch published {ev['event']} on {name} "
                f"(flaps={ev['flaps']}, speed={ev['speed_gbps']}G)."
            )
            self.last_note_key = "note.tel.nic"
            self.last_note_params = {
                "event": ev["event"],
                "nic": name,
                "flaps": ev["flaps"],
            }
            return self.to_dict()

        if action == "refresh_host":
            self.last_note = "Refreshed live peekaboo runtime host hardware & NIC metrics."
            self.last_note_key = "note.tel.host"
            self.last_note_params = {}
            return self.to_dict()

        port = str(payload.get("port", "Ethernet1/1"))
        depth = float(payload.get("queue_depth_kb", 80.0))
        drops = int(payload.get("tx_drops", 0))
        rec = self.lanz.ingest(port, queue_depth_kb=depth, tx_drops=drops)
        self.last_note = (
            f"Ingested LANZ sample on {rec.port}: {rec.queue_depth_kb:.1f} KB "
            f"({rec.latency_ns} ns, status={rec.status.value})."
        )
        self.last_note_key = "note.tel.ingest"
        self.last_note_params = {
            "port": rec.port,
            "depth": f"{rec.queue_depth_kb:.1f}",
            "lat": rec.latency_ns,
            "status": rec.status.value,
        }
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        return {
            "lanz": self.lanz.snapshot(),
            "ifwatch": self.ifwatch.snapshot(),
            "peekaboo": collect_host_peekaboo(),
            "note": self.last_note,
            "note_key": self.last_note_key,
            "note_params": self.last_note_params,
        }


def _parse_strategy(raw: Any, default: Strategy = Strategy.VWAP) -> Strategy:
    if raw is None:
        return default
    try:
        return Strategy(str(raw).upper())
    except ValueError as exc:
        raise ValueError(f"Unknown execution strategy: {raw}") from exc


def _bounded(raw: Any, default: float, lo: float, hi: float, name: str) -> float:
    val = float(raw) if raw is not None else default
    if not lo <= val <= hi:
        raise ValueError(f"{name} must be within [{lo}, {hi}]")
    return val


class ExecutionWorkbench:
    """Algorithmic execution, market impact, TCA & A/B lab (Millennium CLS-inspired)."""

    N_BUCKETS = 13
    BUCKET_MINUTES = 390.0 * 0.25 / 13  # quarter of a 390-minute session, 13 buckets

    def __init__(self) -> None:
        self.state = State()
        self.impact = MarketImpactModel()
        self.alpha = IntradayAlphaModel(self.state)
        self.tca = TcaMonitor(self.state)
        self.seed = 7
        self.use_alpha = False
        self.last: ExecutionResult | None = None
        self.comparison: list[dict[str, Any]] = []
        self.ab: ABResult | None = None
        self._run(Strategy.VWAP, ExecSide.BUY, 0.05, urgency=1.5, pov_rate=0.10, use_dark=True)
        self.last_note = (
            "Execution desk ready: VWAP parent order routed across "
            "internal, dark and lit venues."
        )
        self.last_note_key = "note.exec.init"
        self.last_note_params: dict[str, Any] = {}

    def _run(
        self,
        strategy: Strategy,
        side: ExecSide,
        pct_adv: float,
        *,
        urgency: float,
        pov_rate: float,
        use_dark: bool,
    ) -> ExecutionResult:
        qty = round(pct_adv * self.impact.adv_shares)
        drift = (
            self.alpha.drift_path_bps(self.N_BUCKETS, self.BUCKET_MINUTES)
            if self.use_alpha
            else None
        )
        tilt = self.alpha.urgency_tilt(side) if self.use_alpha else 0.0

        def _sim(strat: Strategy) -> ExecutionResult:
            return simulate_execution(
                strategy=strat,
                side=side,
                qty=qty,
                n_buckets=self.N_BUCKETS,
                pov_rate=pov_rate,
                urgency=urgency,
                alpha_tilt=tilt,
                use_dark=use_dark,
                alpha_drift_bps=drift,
                impact=self.impact,
                seed=self.seed,
            )

        result = _sim(strategy)
        self.comparison = []
        for strat in Strategy:
            r = result if strat is strategy else _sim(strat)
            self.comparison.append(
                {
                    "strategy": strat.value,
                    "expected_cost_bps": r.pretrade["expected_cost_bps"],
                    "timing_risk_bps": r.pretrade["timing_risk_bps"],
                    "is_bps": round(r.is_bps, 3),
                    "adjusted_is_bps": round(r.adjusted_is_bps, 3),
                    "vwap_slippage_bps": round(r.vwap_slippage_bps, 3),
                    "completion": round(r.completion, 4),
                    "selected": strat is strategy,
                }
            )
        self.last = result
        self.tca.record(result)
        return result

    def apply_update(self, payload: dict[str, Any]) -> dict[str, Any]:
        action = str(payload.get("action", "run"))
        if action == "reset":
            self.__init__()  # type: ignore[misc]
            return self.to_dict()

        if action == "set_alpha":
            values = {
                name: _bounded(payload.get(name), 0.0, -50.0, 50.0, name)
                for name, _tau in IntradayAlphaModel.TIMESCALES
            }
            self.alpha.set_signals(**values)
            self.use_alpha = bool(payload.get("use_alpha", True))
            tilt = self.alpha.urgency_tilt(ExecSide.BUY)
            self.last_note = (
                f"Blended multi-timescale alpha = {self.alpha.blended_bps:.2f} bps "
                f"(buy-side urgency tilt {tilt:+.2f})."
            )
            self.last_note_key = "note.exec.alpha"
            self.last_note_params = {
                "alpha": f"{self.alpha.blended_bps:.2f}",
                "tilt": f"{tilt:+.2f}",
            }
            return self.to_dict()

        if action == "ab_test":
            arm_a = ArmConfig(
                name=str(payload.get("arm_a_name") or "A"),
                strategy=_parse_strategy(payload.get("arm_a_strategy"), Strategy.VWAP),
                urgency=_bounded(payload.get("arm_a_urgency"), 1.5, 0.01, 8.0, "urgency"),
                use_dark=bool(payload.get("arm_a_dark", False)),
            )
            arm_b = ArmConfig(
                name=str(payload.get("arm_b_name") or "B"),
                strategy=_parse_strategy(payload.get("arm_b_strategy"), Strategy.IS),
                urgency=_bounded(payload.get("arm_b_urgency"), 1.0, 0.01, 8.0, "urgency"),
                use_dark=bool(payload.get("arm_b_dark", True)),
            )
            n_orders = int(_bounded(payload.get("n_orders"), 48, 8, 200, "n_orders"))
            metric = str(payload.get("metric", "adjusted"))
            self.seed += 1
            self.ab = run_ab_experiment(
                arm_a,
                arm_b,
                n_orders=n_orders,
                seed=self.seed,
                impact=self.impact,
                n_buckets=self.N_BUCKETS,
                metric=metric,
            )
            p_cluster = self.ab.cluster_test["p"]
            p_naive = self.ab.naive_test["p"]
            if self.ab.winner == "inconclusive":
                self.last_note = (
                    f"A/B inconclusive: cluster-level p={p_cluster:.4f} "
                    f"(naive order-level p={p_naive:.4f})."
                )
                self.last_note_key = "note.exec.ab_inconclusive"
            else:
                self.last_note = (
                    f"A/B winner: {self.ab.winner} (cluster-level p={p_cluster:.4f}, "
                    f"naive order-level p={p_naive:.4f})."
                )
                self.last_note_key = "note.exec.ab_winner"
            self.last_note_params = {
                "winner": self.ab.winner,
                "p": f"{p_cluster:.4f}",
                "naive": f"{p_naive:.4f}",
            }
            return self.to_dict()

        strategy = _parse_strategy(payload.get("strategy"))
        side_raw = str(payload.get("side", "BUY")).upper()
        if side_raw not in ("BUY", "SELL"):
            raise ValueError("side must be BUY or SELL")
        side = ExecSide[side_raw]
        pct_adv = _bounded(payload.get("pct_adv"), 5.0, 0.1, 25.0, "pct_adv") / 100.0
        urgency = _bounded(payload.get("urgency"), 1.5, 0.01, 8.0, "urgency")
        pov_rate = _bounded(payload.get("pov_rate"), 10.0, 1.0, 50.0, "pov_rate") / 100.0
        use_dark = bool(payload.get("use_dark", True))
        if "use_alpha" in payload:
            self.use_alpha = bool(payload.get("use_alpha"))
        self.seed += 1
        res = self._run(
            strategy, side, pct_adv, urgency=urgency, pov_rate=pov_rate, use_dark=use_dark
        )
        self.last_note = (
            f"{strategy.value} {side.name} {res.qty:,.0f} sh: IS {res.is_bps:.2f} bps, "
            f"market-adjusted {res.adjusted_is_bps:.2f} bps, VWAP slippage "
            f"{res.vwap_slippage_bps:.2f} bps."
        )
        self.last_note_key = "note.exec.run"
        self.last_note_params = {
            "strategy": strategy.value,
            "side": side.name,
            "qty": f"{res.qty:,.0f}",
            "is": f"{res.is_bps:.2f}",
            "adj": f"{res.adjusted_is_bps:.2f}",
            "vwap": f"{res.vwap_slippage_bps:.2f}",
        }
        return self.to_dict()

    def to_dict(self) -> dict[str, Any]:
        return {
            "result": self.last.to_dict() if self.last is not None else None,
            "comparison": self.comparison,
            "alpha": self.alpha.snapshot(),
            "use_alpha": self.use_alpha,
            "ab": self.ab.to_dict() if self.ab is not None else None,
            "tca": self.tca.snapshot(),
            "venues": [v.to_dict() for v in DEFAULT_VENUES],
            "impact_model": {
                "daily_vol_bps": self.impact.daily_vol_bps,
                "adv_shares": self.impact.adv_shares,
                "spread_bps": self.impact.spread_bps,
                "temp_coeff": self.impact.temp_coeff,
                "perm_coeff": self.impact.perm_coeff,
            },
            "note": self.last_note,
            "note_key": self.last_note_key,
            "note_params": self.last_note_params,
        }


class SessionBundle:
    """Isolated per-browser session holding live Python engine instances."""

    def __init__(
        self,
        *,
        macro_cache: SharedMacroCache | None = None,
        fetch_json: JsonFetcher = http_get_json,
        fetch_bytes: BytesFetcher = http_get_bytes,
    ) -> None:
        self.lock = threading.Lock()
        self.portfolio = PortfolioWorkbench()
        self.orderbook = OrderBookWorkbench()
        self.l3book = L3BookWorkbench()
        self.wheel = TimingWheelWorkbench()
        self.alerts = AlertDSLWorkbench()
        self.cook = CookWorkbench()
        self.memento = MementoWorkbench()
        self.blazingmq = BlazingMQWorkbench()
        self.memray = MemrayWorkbench()
        self.causal = CausalWorkbench()
        self.rtl = RtlWorkbench()
        self.telemetry = TelemetryWorkbench()
        self.execution = ExecutionWorkbench()
        self.live = LiveMarketFeedEngine(
            macro_cache=macro_cache,
            fetch_json=fetch_json,
            fetch_bytes=fetch_bytes,
        )
        self.last_used = time.monotonic()


class SessionManager:
    """Thread-safe bounded LRU store of active interactive sessions."""

    def __init__(
        self,
        max_sessions: int = MAX_SESSIONS,
        *,
        fetch_json: JsonFetcher = http_get_json,
        fetch_bytes: BytesFetcher = http_get_bytes,
    ) -> None:
        self._lock = threading.Lock()
        self._sessions: OrderedDict[str, SessionBundle] = OrderedDict()
        self._max_sessions = max_sessions
        self._macro_cache = SharedMacroCache(ttl_s=600.0)
        self._fetch_json = fetch_json
        self._fetch_bytes = fetch_bytes

    def get_or_create(self, session_id: str | None) -> tuple[str, SessionBundle]:
        sid = (session_id or "").strip()
        if not sid or len(sid) > 64:
            sid = uuid.uuid4().hex
        with self._lock:
            bundle = self._sessions.get(sid)
            if bundle is None:
                bundle = SessionBundle(
                    macro_cache=self._macro_cache,
                    fetch_json=self._fetch_json,
                    fetch_bytes=self._fetch_bytes,
                )
                self._sessions[sid] = bundle
                while len(self._sessions) > self._max_sessions:
                    self._sessions.popitem(last=False)
            else:
                self._sessions.move_to_end(sid)
                bundle.last_used = time.monotonic()
            return sid, bundle


# ---------------------------------------------------------------------------
# Patience Diff API Helper
# ---------------------------------------------------------------------------


def compute_patdiff_payload(old_text: str, new_text: str, context: int = 3) -> dict[str, Any]:
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    diff_lines = patience_diff(old_lines, new_lines)
    formatted = format_patdiff(
        old_text, new_text, old_label="before", new_label="after", context=context
    )
    rows: list[dict[str, Any]] = []
    i = 0
    n = len(diff_lines)
    deletes = 0
    inserts = 0
    equals = 0
    while i < n:
        cur = diff_lines[i]
        if cur.op is DiffOp.EQUAL:
            equals += 1
            rows.append(
                {
                    "op": "equal",
                    "old_no": cur.old_lineno,
                    "new_no": cur.new_lineno,
                    "spans": [{"op": "equal", "text": cur.text}],
                }
            )
            i += 1
            continue
        dels = []
        while i < n and diff_lines[i].op is DiffOp.DELETE:
            dels.append(diff_lines[i])
            deletes += 1
            i += 1
        ins = []
        while i < n and diff_lines[i].op is DiffOp.INSERT:
            ins.append(diff_lines[i])
            inserts += 1
            i += 1
        if len(dels) == len(ins) and dels:
            for dl, il in zip(dels, ins, strict=True):
                o_sp, n_sp = refine_words(dl.text, il.text)
                rows.append(
                    {
                        "op": "delete",
                        "old_no": dl.old_lineno,
                        "new_no": None,
                        "spans": [{"op": s.op.value, "text": s.text} for s in o_sp],
                    }
                )
                rows.append(
                    {
                        "op": "insert",
                        "old_no": None,
                        "new_no": il.new_lineno,
                        "spans": [{"op": s.op.value, "text": s.text} for s in n_sp],
                    }
                )
        else:
            for dl in dels:
                rows.append(
                    {
                        "op": "delete",
                        "old_no": dl.old_lineno,
                        "new_no": None,
                        "spans": [{"op": "delete", "text": dl.text}],
                    }
                )
            for il in ins:
                rows.append(
                    {
                        "op": "insert",
                        "old_no": None,
                        "new_no": il.new_lineno,
                        "spans": [{"op": "insert", "text": il.text}],
                    }
                )
    return {
        "rows": rows,
        "unified": formatted,
        "summary": {"equal": equals, "deleted": deletes, "inserted": inserts},
    }


# ---------------------------------------------------------------------------
# HTTP Server & Handler
# ---------------------------------------------------------------------------


def make_handler(sessions: SessionManager) -> type[BaseHTTPRequestHandler]:
    """Create a request handler class bound to ``sessions``."""

    class StabilizeHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # Keep request logs concise and non-noisy
            if os.environ.get("STABILIZE_QUIET_LOGS") == "1":
                return
            super().log_message(format, *args)

        def _send_bytes(
            self,
            status: int,
            body: bytes,
            content_type: str,
            extra_headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _send_json(
            self, status: int, data: Any, *, session_id: str | None = None
        ) -> None:
            raw = json.dumps(data).encode("utf-8")
            headers = {"X-Session-Id": session_id} if session_id else None
            self._send_bytes(status, raw, "application/json; charset=utf-8", headers)

        def _read_json(self) -> dict[str, Any]:
            length_hdr = self.headers.get("Content-Length", "0")
            try:
                length = int(length_hdr)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length") from exc
            if length < 0 or length > MAX_BODY_BYTES:
                raise ValueError("Request body exceeds maximum size")
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            parsed = json.loads(raw.decode("utf-8"))
            if not isinstance(parsed, dict):
                raise ValueError("JSON body must be an object")
            return parsed

        def _serve_static(self, rel_path: str) -> None:
            clean = rel_path.lstrip("/") or "index.html"
            target = (WEB_DIR / clean).resolve()
            if not str(target).startswith(str(WEB_DIR.resolve())) or not target.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                return
            mime, _ = mimetypes.guess_type(str(target))
            ctype = mime or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
                ctype = f"{ctype}; charset=utf-8"
            self._send_bytes(HTTPStatus.OK, target.read_bytes(), ctype)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            qs = parse_qs(parsed.query)
            req_sid = self.headers.get("X-Session-Id") or (qs.get("session", [None])[0])

            if path == "/api/health":
                self._send_json(HTTPStatus.OK, {"status": "ok", "service": "stabilize"})
                return

            if path == "/api/portfolio":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.portfolio.to_dict(), session_id=sid)
                return

            if path == "/api/portfolio/export/dot":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    dot = export_dot(bundle.portfolio.state).encode("utf-8")
                self._send_bytes(
                    HTTPStatus.OK,
                    dot,
                    "text/vnd.graphviz; charset=utf-8",
                    {
                        "Content-Disposition": 'attachment; filename="stabilize-dag.dot"',
                        "X-Session-Id": sid,
                    },
                )
                return

            if path == "/api/portfolio/export/perfetto":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    trace_bytes = json.dumps(
                        bundle.portfolio.tracer.to_chrome_trace(), indent=2
                    ).encode("utf-8")
                self._send_bytes(
                    HTTPStatus.OK,
                    trace_bytes,
                    "application/json; charset=utf-8",
                    {
                        "Content-Disposition": 'attachment; filename="stabilize.trace.json"',
                        "X-Session-Id": sid,
                    },
                )
                return

            if path == "/api/portfolio/export/speedscope":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    ss_bytes = export_speedscope(bundle.portfolio.tracer).encode("utf-8")
                self._send_bytes(
                    HTTPStatus.OK,
                    ss_bytes,
                    "application/json; charset=utf-8",
                    {
                        "Content-Disposition": 'attachment; filename="stabilize.speedscope.json"',
                        "X-Session-Id": sid,
                    },
                )
                return

            if path == "/api/portfolio/export/vcd":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    vcd_bytes = export_vcd(bundle.portfolio.tracer).encode("utf-8")
                self._send_bytes(
                    HTTPStatus.OK,
                    vcd_bytes,
                    "text/plain; charset=utf-8",
                    {
                        "Content-Disposition": 'attachment; filename="stabilize.vcd"',
                        "X-Session-Id": sid,
                    },
                )
                return

            if path == "/api/orderbook":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.orderbook.to_dict(), session_id=sid)
                return

            if path == "/api/l3book":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.l3book.to_dict(), session_id=sid)
                return

            if path == "/api/wheel":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.wheel.to_dict(), session_id=sid)
                return

            if path == "/api/alerts":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.alerts.to_dict(), session_id=sid)
                return

            if path == "/api/cook":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.cook.to_dict(), session_id=sid)
                return

            if path == "/api/memento":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.memento.to_dict(), session_id=sid)
                return

            if path == "/api/blazingmq":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.blazingmq.to_dict(), session_id=sid)
                return

            if path == "/api/memray":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.memray.to_dict(), session_id=sid)
                return

            if path == "/api/causal":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.causal.to_dict(), session_id=sid)
                return

            if path == "/api/rtl":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.rtl.to_dict(), session_id=sid)
                return

            if path == "/api/telemetry":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.telemetry.to_dict(), session_id=sid)
                return

            if path == "/api/execution":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.execution.to_dict(), session_id=sid)
                return

            if path == "/api/live/snapshot":
                sid, bundle = sessions.get_or_create(req_sid)
                with bundle.lock:
                    self._send_json(HTTPStatus.OK, bundle.live.to_dict(), session_id=sid)
                return

            if path == "/api/live/stream":
                sid, bundle = sessions.get_or_create(req_sid)
                inst = qs.get("instrument", [bundle.live.instrument])[0]
                try:
                    interval = max(0.05, min(30.0, float(qs.get("interval", ["3.0"])[0])))
                except ValueError:
                    interval = 3.0
                try:
                    max_ticks = max(1, min(40, int(qs.get("max_ticks", ["30"])[0])))
                except ValueError:
                    max_ticks = 30
                try:
                    cutoff_raw = qs.get("cutoff", [None])[0]
                    cutoff_usd = float(cutoff_raw) if cutoff_raw is not None else None
                except ValueError:
                    cutoff_usd = None
                inc_bin = qs.get("include_binance", ["1"])[0] != "0"

                self.close_connection = True
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache, no-store")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Session-Id", sid)
                self.send_header("Connection", "close")
                self.end_headers()
                try:
                    self.wfile.write(b"retry: 3000\n\n")
                    self.wfile.flush()
                    for idx in range(max_ticks):
                        with bundle.lock:
                            snap = bundle.live.poll(
                                instrument=inst,
                                cutoff_usd=cutoff_usd,
                                include_binance=inc_bin,
                            )
                        frame = f"event: tick\ndata: {json.dumps(snap)}\n\n".encode()
                        self.wfile.write(frame)
                        self.wfile.flush()
                        if idx + 1 < max_ticks:
                            time.sleep(interval)
                    self.wfile.write(b"event: done\ndata: {}\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                return

            if path in ("/", "/index.html", "/styles.css", "/i18n.js", "/app.js", "/favicon.svg"):
                self._serve_static("index.html" if path == "/" else path)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            req_sid = self.headers.get("X-Session-Id")
            try:
                body = self._read_json()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return

            try:
                if path == "/api/portfolio":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.portfolio.apply_update(body)
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/orderbook":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.orderbook.apply_update(body)
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/l3book":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.l3book.apply_update(body)
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/wheel":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.wheel.apply_update(body)
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/alerts":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.alerts.apply_update(body)
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/cook":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.cook.apply_update(body)
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/memento":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.memento.apply_update(body)
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/blazingmq":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.blazingmq.apply_update(body)
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/memray":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.memray.apply_update(body)
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/causal":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.causal.apply_update(body)
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/rtl":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.rtl.apply_update(
                            body, portfolio_state=bundle.portfolio.state
                        )
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/telemetry":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.telemetry.apply_update(body)
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/execution":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        out = bundle.execution.apply_update(body)
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/live/poll":
                    sid, bundle = sessions.get_or_create(req_sid)
                    inst_raw = body.get("instrument")
                    inst = str(inst_raw) if inst_raw is not None else None
                    cutoff_raw = body.get("cutoff_usd")
                    cutoff_usd = float(cutoff_raw) if cutoff_raw is not None else None
                    inc_bin = bool(body.get("include_binance", True))
                    force_macro = bool(body.get("force_macro", False))
                    with bundle.lock:
                        out = bundle.live.poll(
                            instrument=inst,
                            cutoff_usd=cutoff_usd,
                            include_binance=inc_bin,
                            force_macro=force_macro,
                        )
                    self._send_json(HTTPStatus.OK, out, session_id=sid)
                    return

                if path == "/api/live/sync_portfolio":
                    sid, bundle = sessions.get_or_create(req_sid)
                    with bundle.lock:
                        live_snap = bundle.live.to_dict()
                        effr = live_snap["macro"]["nyfed_effr_pct"]
                        if effr is None:
                            live_snap = bundle.live.poll(include_binance=False)
                            effr = live_snap["macro"]["nyfed_effr_pct"]
                        update_payload: dict[str, Any] = {"action": "update"}
                        if effr is not None:
                            update_payload["rate"] = round(float(effr) / 100.0, 6)
                        port_out = bundle.portfolio.apply_update(update_payload)
                        if effr is not None:
                            port_out["note"] = (
                                f"Synced live NY Fed EFFR ({effr:.2f}%) into portfolio DAG."
                            )
                            port_out["note_key"] = "note.live.synced_rate"
                            port_out["note_params"] = {"effr": f"{effr:.2f}"}
                    self._send_json(HTTPStatus.OK, port_out, session_id=sid)
                    return

                if path == "/api/corral/race":
                    primary_latency = max(1, min(2000, int(body.get("primary_latency", 180))))
                    backup_stagger = max(1, min(2000, int(body.get("backup_stagger", 100))))
                    backup_latency = max(1, min(2000, int(body.get("backup_latency", 55))))
                    timeout = max(5, min(3000, int(body.get("timeout", 250))))
                    primary_fails = bool(body.get("primary_fails", False))
                    res = simulate_gateway_race(
                        primary_latency=primary_latency,
                        backup_stagger=backup_stagger,
                        backup_latency=backup_latency,
                        timeout=timeout,
                        primary_fails=primary_fails,
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return

                if path == "/api/patdiff":
                    old_text = str(body.get("old_text", ""))
                    new_text = str(body.get("new_text", ""))
                    ctx = max(0, min(10, int(body.get("context", 3))))
                    self._send_json(
                        HTTPStatus.OK, compute_patdiff_payload(old_text, new_text, ctx)
                    )
                    return

                if path == "/api/bench":
                    options = max(50, min(2000, int(body.get("options", 600))))
                    ticks = max(20, min(500, int(body.get("ticks", 250))))
                    map_size = max(100, min(10000, int(body.get("map_size", 4000))))
                    map_ticks = max(20, min(1000, int(body.get("map_ticks", 500))))
                    alarms = max(500, min(30000, int(body.get("alarms", 15000))))
                    res = run_benchmarks(
                        num_options=options,
                        num_ticks=ticks,
                        map_size=map_size,
                        map_ticks=map_ticks,
                        wheel_alarms=alarms,
                    )
                    self._send_json(HTTPStatus.OK, res)
                    return

                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"Unknown route: {path}"})
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    return StabilizeHandler


def create_server(
    host: str | None = None,
    port: int | None = None,
    *,
    fetch_json: JsonFetcher = http_get_json,
    fetch_bytes: BytesFetcher = http_get_bytes,
) -> ThreadingHTTPServer:
    """Create a configured ``ThreadingHTTPServer`` without blocking."""
    resolved_port = int(os.environ.get("PORT", "8080")) if port is None else port
    if host is None:
        resolved_host = "0.0.0.0" if os.environ.get("K_SERVICE") else "127.0.0.1"
    else:
        resolved_host = host
    sessions = SessionManager(fetch_json=fetch_json, fetch_bytes=fetch_bytes)
    handler = make_handler(sessions)
    return ThreadingHTTPServer((resolved_host, resolved_port), handler)


def run_server(host: str | None = None, port: int | None = None) -> None:
    """Start the ``stabilize`` web workbench server until interrupted."""
    server = create_server(host=host, port=port)
    actual_port = server.server_address[1]
    print(f"stabilize web workbench listening at http://localhost:{actual_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


__all__ = [
    "AlertDSLWorkbench",
    "BlazingMQWorkbench",
    "CausalWorkbench",
    "CookWorkbench",
    "ExecutionWorkbench",
    "L3BookWorkbench",
    "MementoWorkbench",
    "MemrayWorkbench",
    "OrderBookWorkbench",
    "PortfolioWorkbench",
    "RtlWorkbench",
    "SessionManager",
    "TelemetryWorkbench",
    "TimingWheelWorkbench",
    "compute_patdiff_payload",
    "create_server",
    "run_server",
]
