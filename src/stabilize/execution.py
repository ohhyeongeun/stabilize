"""Algorithmic execution, market impact, TCA & A/B experimentation.

A clean-room, zero-dependency research toolkit inspired by the concepts listed in
Millennium's *Central Liquidity Strategies / Execution Services* quantitative
research description (no affiliation, no proprietary code):

* **Execution schedulers** (:func:`build_schedule`) — TWAP, VWAP (U-shaped
  intraday volume curve), POV (percent-of-volume) and Almgren–Chriss
  Implementation-Shortfall trajectories with an alpha-driven urgency tilt.
* **Market impact** (:class:`MarketImpactModel`) — Almgren et al. (2005)
  temporary (``η·σ·participation^0.6``) and permanent (``γ·σ·X/V``) impact
  plus the square-root law for pre-trade cost estimation and timing risk.
* **Venue microstructure & smart order routing** (:data:`DEFAULT_VENUES`) —
  internal crossing, mid-point dark pools and lit exchanges with fees, fill
  probabilities, latency and an *information-leakage* coefficient.
* **Transaction Cost Analysis** (:func:`simulate_execution`) — Perold
  implementation shortfall with exact additive attribution (alpha, timing,
  permanent impact, leakage, spread, temporary impact, fees, opportunity
  cost), VWAP slippage and venue fill breakdown.
* **Multi-timescale intraday alpha** (:class:`IntradayAlphaModel`) — order-flow
  imbalance / mean-reversion / momentum signals blended inside a
  ``stabilize.State`` DAG and projected onto the execution horizon.
* **A/B experiments on correlated orders** (:func:`run_ab_experiment`) —
  cluster-randomised arm assignment with a Welch *t*-test at the cluster level
  (the correct unit when parent orders share a symbol-day price path), compared
  against the naive order-level test that overstates significance.
* **Live TCA monitor** (:class:`TcaMonitor`) — an ``IncrMap`` blotter with
  ``O(|Δ|)`` notional-weighted shortfall aggregation per strategy.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .engine import Incr, Observer, State, Var
from .incr_map import MapVar

__all__ = [
    "DEFAULT_VENUES",
    "ABResult",
    "ArmConfig",
    "ExecutionResult",
    "Fill",
    "IntradayAlphaModel",
    "MarketImpactModel",
    "Side",
    "Strategy",
    "TcaMonitor",
    "TcaRecord",
    "Venue",
    "VenueKind",
    "build_schedule",
    "intraday_volume_profile",
    "run_ab_experiment",
    "simulate_execution",
    "welch_t_test",
]


class Side(int, Enum):
    """Parent order direction (sign convention for cost in bps)."""

    BUY = 1
    SELL = -1


class Strategy(str, Enum):
    """Supported execution scheduling algorithms."""

    TWAP = "TWAP"
    VWAP = "VWAP"
    POV = "POV"
    IS = "IS"


class VenueKind(str, Enum):
    """Liquidity venue categories."""

    INTERNAL = "INTERNAL"
    DARK = "DARK"
    LIT = "LIT"


@dataclass(frozen=True)
class Venue:
    """A liquidity venue with simple microstructure characteristics."""

    name: str
    kind: VenueKind
    fee_bps: float
    fill_prob: float
    latency_us: float
    leakage: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "kind": self.kind.value,
            "fee_bps": self.fee_bps,
            "fill_prob": self.fill_prob,
            "latency_us": self.latency_us,
            "leakage": self.leakage,
        }


DEFAULT_VENUES: tuple[Venue, ...] = (
    Venue("INTERNAL-CROSS", VenueKind.INTERNAL, 0.00, 0.12, 15.0, 0.00),
    Venue("DARK-MIDPOINT", VenueKind.DARK, 0.10, 0.30, 120.0, 0.05),
    Venue("DARK-BLOCK", VenueKind.DARK, 0.12, 0.15, 240.0, 0.02),
    Venue("LIT-XNAS", VenueKind.LIT, 0.28, 0.90, 31.0, 0.40),
    Venue("LIT-XNYS", VenueKind.LIT, 0.30, 0.92, 38.0, 0.35),
    Venue("LIT-IEXG", VenueKind.LIT, 0.09, 0.74, 350.0, 0.10),
)


@dataclass(frozen=True)
class MarketImpactModel:
    """Almgren et al. (2005) style temporary/permanent impact + square-root law.

    ``daily_vol_bps`` is the daily return volatility in basis points and
    ``adv_shares`` the average daily volume.
    """

    daily_vol_bps: float = 120.0
    adv_shares: float = 5_000_000.0
    spread_bps: float = 4.0
    temp_coeff: float = 0.142
    perm_coeff: float = 0.314
    temp_exponent: float = 0.6

    def temporary_bps(self, participation: float) -> float:
        """Temporary (instantaneous) impact for a given participation rate."""
        p = max(participation, 0.0)
        return float(self.temp_coeff * self.daily_vol_bps * p**self.temp_exponent)

    def permanent_bps(self, qty: float) -> float:
        """Permanent (information) impact of trading ``qty`` shares."""
        return self.perm_coeff * self.daily_vol_bps * max(qty, 0.0) / self.adv_shares

    def square_root_bps(self, qty: float) -> float:
        """Square-root-law total impact estimate ``σ·sqrt(Q/ADV)``."""
        return self.daily_vol_bps * math.sqrt(max(qty, 0.0) / self.adv_shares)

    def bucket_vol_bps(self, n_buckets: int, horizon_frac: float = 1.0) -> float:
        """Price volatility per schedule bucket."""
        return self.daily_vol_bps * math.sqrt(horizon_frac / max(n_buckets, 1))

    def pretrade_estimate(
        self,
        schedule: Sequence[float],
        volumes: Sequence[float],
        *,
        horizon_frac: float = 1.0,
    ) -> dict[str, float]:
        """Expected cost and timing risk (bps) of a child-order schedule."""
        total = sum(schedule)
        if total <= 0:
            return {"expected_cost_bps": 0.0, "timing_risk_bps": 0.0, "sqrt_law_bps": 0.0}
        temp = sum(
            (q / total) * self.temporary_bps(q / v)
            for q, v in zip(schedule, volumes, strict=True)
            if v > 0
        )
        cost = 0.5 * self.spread_bps + temp + 0.5 * self.permanent_bps(total)
        sigma = self.bucket_vol_bps(len(schedule), horizon_frac)
        remaining = total
        var = 0.0
        for q in schedule:
            remaining -= q
            var += (remaining / total) ** 2
        return {
            "expected_cost_bps": round(cost, 3),
            "timing_risk_bps": round(sigma * math.sqrt(var), 3),
            "sqrt_law_bps": round(self.square_root_bps(total), 3),
        }


def intraday_volume_profile(n_buckets: int) -> list[float]:
    """Deterministic U-shaped intraday volume curve normalised to sum to 1."""
    if n_buckets <= 0:
        raise ValueError("n_buckets must be positive")
    if n_buckets == 1:
        return [1.0]
    c = (n_buckets - 1) / 2.0
    raw = [1.0 + 1.6 * ((i - c) / c) ** 2 for i in range(n_buckets)]
    raw[-1] *= 1.35  # closing auction concentration
    s = sum(raw)
    return [w / s for w in raw]


def _tilt(weights: list[float], tilt: float) -> list[float]:
    n = len(weights)
    if n <= 1 or tilt == 0.0:
        return weights
    tilted = [w * math.exp(-tilt * j / (n - 1)) for j, w in enumerate(weights)]
    s = sum(tilted)
    return [w / s for w in tilted]


def build_schedule(
    strategy: Strategy,
    qty: float,
    volumes: Sequence[float],
    *,
    pov_rate: float = 0.10,
    urgency: float = 1.5,
    alpha_tilt: float = 0.0,
) -> list[float]:
    """Return planned child quantities per bucket for ``strategy``.

    ``urgency`` is the dimensionless Almgren–Chriss ``κT``; ``alpha_tilt > 0``
    front-loads the schedule (adverse expected drift), ``< 0`` back-loads it.
    POV does not force completion: residual shares are left for opportunity cost.
    """
    n = len(volumes)
    if n == 0:
        raise ValueError("volumes must be non-empty")
    if qty <= 0:
        raise ValueError("qty must be positive")
    if strategy is Strategy.POV:
        if not 0.0 < pov_rate <= 0.5:
            raise ValueError("pov_rate must be in (0, 0.5]")
        remaining = qty
        out: list[float] = []
        for v in volumes:
            q = min(pov_rate * v, remaining)
            out.append(q)
            remaining -= q
        return out
    if strategy is Strategy.TWAP:
        weights = [1.0 / n] * n
    elif strategy is Strategy.VWAP:
        total_v = sum(volumes)
        weights = [v / total_v for v in volumes]
    else:
        kt = max(urgency, 1e-6)
        kappa = kt / n
        denom = math.sinh(kt)
        holdings = [math.sinh(kappa * (n - j)) / denom for j in range(n + 1)]
        weights = [holdings[j] - holdings[j + 1] for j in range(n)]
    weights = _tilt(weights, alpha_tilt)
    return [qty * w for w in weights]


@dataclass(frozen=True)
class Fill:
    """A child-order fill on a venue."""

    bucket: int
    venue: str
    kind: VenueKind
    qty: float
    price: float
    fee_bps: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "bucket": self.bucket,
            "venue": self.venue,
            "kind": self.kind.value,
            "qty": round(self.qty, 1),
            "price": round(self.price, 4),
            "fee_bps": self.fee_bps,
        }


@dataclass
class ExecutionResult:
    """Outcome of a simulated parent order with full TCA."""

    strategy: Strategy
    side: Side
    qty: float
    filled: float
    arrival_price: float
    avg_price: float
    final_mid: float
    market_vwap: float
    is_bps: float
    vwap_slippage_bps: float
    attribution: dict[str, float]
    pretrade: dict[str, float]
    schedule: list[dict[str, Any]]
    venues: list[dict[str, Any]]
    fills: list[Fill] = field(default_factory=list)
    exogenous_bps: float = 0.0

    @property
    def completion(self) -> float:
        return self.filled / self.qty if self.qty else 0.0

    @property
    def adjusted_is_bps(self) -> float:
        """Shortfall net of exogenous market moves (timing noise + alpha drift).

        Acts as a control variate: it isolates the costs the algorithm controls
        (impact, leakage, spread, fees, self-inflicted opportunity cost) and
        sharply reduces the variance of A/B comparisons.
        """
        return self.is_bps - self.exogenous_bps

    def to_dict(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy.value,
            "side": self.side.name,
            "qty": round(self.qty, 1),
            "filled": round(self.filled, 1),
            "completion": round(self.completion, 4),
            "arrival_price": round(self.arrival_price, 4),
            "avg_price": round(self.avg_price, 4),
            "final_mid": round(self.final_mid, 4),
            "market_vwap": round(self.market_vwap, 4),
            "is_bps": round(self.is_bps, 3),
            "adjusted_is_bps": round(self.adjusted_is_bps, 3),
            "vwap_slippage_bps": round(self.vwap_slippage_bps, 3),
            "attribution": {k: round(v, 3) for k, v in self.attribution.items()},
            "pretrade": self.pretrade,
            "schedule": self.schedule,
            "venues": self.venues,
            "fill_count": len(self.fills),
        }


_ATTRIBUTION_KEYS = (
    "alpha",
    "timing",
    "permanent",
    "leakage",
    "spread",
    "temporary",
    "fees",
    "opportunity",
)


def simulate_execution(
    *,
    strategy: Strategy,
    side: Side,
    qty: float,
    n_buckets: int = 13,
    arrival_price: float = 100.0,
    pov_rate: float = 0.10,
    urgency: float = 1.5,
    alpha_tilt: float = 0.0,
    use_dark: bool = True,
    use_internal: bool = True,
    alpha_drift_bps: Sequence[float] | None = None,
    impact: MarketImpactModel | None = None,
    venues: Sequence[Venue] = DEFAULT_VENUES,
    horizon_frac: float = 0.25,
    seed: int = 7,
) -> ExecutionResult:
    """Simulate a parent order through scheduler → router → venues → TCA.

    The mid price is modelled additively in bps relative to arrival so the
    implementation shortfall decomposes *exactly* into its components. Using
    the same ``seed`` across strategies yields common random numbers for a
    fair head-to-head comparison.
    """
    model = impact or MarketImpactModel()
    if arrival_price <= 0:
        raise ValueError("arrival_price must be positive")
    profile = intraday_volume_profile(n_buckets)
    volumes = [model.adv_shares * horizon_frac * w for w in profile]
    plan = build_schedule(
        strategy, qty, volumes, pov_rate=pov_rate, urgency=urgency, alpha_tilt=alpha_tilt
    )
    drift = list(alpha_drift_bps) if alpha_drift_bps is not None else [0.0] * n_buckets
    if len(drift) != n_buckets:
        raise ValueError("alpha_drift_bps length must equal n_buckets")

    rng = random.Random(seed)
    sigma = model.bucket_vol_bps(n_buckets, horizon_frac)
    half_spread = 0.5 * model.spread_bps
    s = float(side.value)

    internal = [v for v in venues if v.kind is VenueKind.INTERNAL] if use_internal else []
    dark = [v for v in venues if v.kind is VenueKind.DARK] if use_dark else []
    lit = [v for v in venues if v.kind is VenueKind.LIT]
    if not lit:
        raise ValueError("at least one LIT venue is required")
    lit_w = [v.fill_prob / (v.fee_bps + 0.1) for v in lit]
    lit_w_sum = sum(lit_w)

    cum = dict.fromkeys(("alpha", "timing", "permanent", "leakage"), 0.0)
    comp = dict.fromkeys(_ATTRIBUTION_KEYS, 0.0)  # share-weighted bps * qty
    fills: list[Fill] = []
    schedule_rows: list[dict[str, Any]] = []
    venue_qty: dict[str, float] = {v.name: 0.0 for v in venues}
    venue_fills: dict[str, int] = {v.name: 0 for v in venues}
    mkt_notional = 0.0
    mkt_volume = 0.0
    filled = 0.0
    notional = 0.0

    def mid_bps() -> float:
        return cum["alpha"] + cum["timing"] + cum["permanent"] + cum["leakage"]

    for j, (q, vol) in enumerate(zip(plan, volumes, strict=True)):
        # Market moves before this bucket trades: alpha drift + noise.
        cum["alpha"] += drift[j]
        cum["timing"] += rng.gauss(0.0, sigma)
        mid = arrival_price * (1.0 + mid_bps() / 1e4)
        mkt_notional += mid * vol
        mkt_volume += vol

        remaining = q
        bucket_fills: list[Fill] = []
        for v in (*internal, *dark):
            if remaining <= 0:
                break
            fq = remaining * v.fill_prob * rng.uniform(0.6, 1.0)
            if fq <= 0:
                continue
            bucket_fills.append(Fill(j, v.name, v.kind, fq, mid, v.fee_bps))
            remaining -= fq
        lit_qty = max(remaining, 0.0)
        temp = model.temporary_bps(lit_qty / vol) if vol > 0 else 0.0
        if lit_qty > 0:
            px = arrival_price * (1.0 + (mid_bps() + s * (half_spread + temp)) / 1e4)
            for v, w in zip(lit, lit_w, strict=True):
                fq = lit_qty * w / lit_w_sum
                bucket_fills.append(Fill(j, v.name, v.kind, fq, px, v.fee_bps))

        leak = 0.0
        for f in bucket_fills:
            fills.append(f)
            venue_qty[f.venue] += f.qty
            venue_fills[f.venue] += 1
            filled += f.qty
            notional += f.qty * f.price
            comp["alpha"] += f.qty * s * cum["alpha"]
            comp["timing"] += f.qty * s * cum["timing"]
            comp["permanent"] += f.qty * s * cum["permanent"]
            comp["leakage"] += f.qty * s * cum["leakage"]
            comp["fees"] += f.qty * f.fee_bps
            if f.kind is VenueKind.LIT:
                comp["spread"] += f.qty * half_spread
                comp["temporary"] += f.qty * temp
            venue = next(v for v in venues if v.name == f.venue)
            if vol > 0:
                leak += venue.leakage * math.sqrt(f.qty / vol) * 2.0

        # Our trading moves the price for subsequent buckets.
        cum["permanent"] += s * model.permanent_bps(q)
        cum["leakage"] += s * leak
        schedule_rows.append(
            {
                "bucket": j,
                "market_volume": round(vol),
                "planned": round(q, 1),
                "filled": round(sum(f.qty for f in bucket_fills), 1),
                "dark_pct": round(
                    100.0
                    * sum(f.qty for f in bucket_fills if f.kind is not VenueKind.LIT)
                    / max(q, 1e-9),
                    1,
                ),
                "mid": round(mid, 4),
                "participation_pct": round(100.0 * q / vol, 2) if vol > 0 else 0.0,
            }
        )

    final_mid = arrival_price * (1.0 + mid_bps() / 1e4)
    unfilled = max(qty - filled, 0.0)
    comp["opportunity"] = unfilled * s * (final_mid / arrival_price - 1.0) * 1e4
    attribution = {k: comp[k] / qty for k in _ATTRIBUTION_KEYS}
    exogenous = (
        attribution["timing"]
        + attribution["alpha"]
        + unfilled * s * (cum["timing"] + cum["alpha"]) / qty
    )
    is_bps = sum(attribution.values())
    avg_price = notional / filled if filled > 0 else arrival_price
    market_vwap = mkt_notional / mkt_volume if mkt_volume > 0 else arrival_price
    vwap_slip = s * (avg_price / market_vwap - 1.0) * 1e4
    venue_rows = [
        {
            "venue": v.name,
            "kind": v.kind.value,
            "qty": round(venue_qty[v.name], 1),
            "pct": round(100.0 * venue_qty[v.name] / filled, 2) if filled > 0 else 0.0,
            "fills": venue_fills[v.name],
            "fee_bps": v.fee_bps,
            "latency_us": v.latency_us,
            "leakage": v.leakage,
        }
        for v in venues
        if venue_qty[v.name] > 0
    ]
    return ExecutionResult(
        strategy=strategy,
        side=side,
        qty=qty,
        filled=filled,
        arrival_price=arrival_price,
        avg_price=avg_price,
        final_mid=final_mid,
        market_vwap=market_vwap,
        is_bps=is_bps,
        vwap_slippage_bps=vwap_slip,
        attribution=attribution,
        pretrade=model.pretrade_estimate(plan, volumes, horizon_frac=horizon_frac),
        schedule=schedule_rows,
        venues=venue_rows,
        fills=fills,
        exogenous_bps=exogenous,
    )


class IntradayAlphaModel:
    """Multi-timescale intraday alpha blended inside a ``stabilize`` DAG.

    Each signal is an expected return (bps) that decays with its own time
    constant ``tau`` (minutes). :meth:`drift_path_bps` projects the blended
    signal onto execution buckets so schedulers can trade ahead of it.
    """

    TIMESCALES: tuple[tuple[str, float], ...] = (
        ("ofi_1m", 1.0),
        ("reversion_5m", 5.0),
        ("momentum_30m", 30.0),
    )
    DEFAULT_WEIGHTS: Mapping[str, float] = {
        "ofi_1m": 0.5,
        "reversion_5m": 0.3,
        "momentum_30m": 0.8,
    }

    def __init__(self, state: State | None = None) -> None:
        self.state = state if state is not None else State()
        self.signals: dict[str, Var[float]] = {}
        self.weights: dict[str, Var[float]] = {}
        for name, _tau in self.TIMESCALES:
            self.signals[name] = self.state.var(0.0, label=f"alpha:{name}")
            self.weights[name] = self.state.var(
                float(self.DEFAULT_WEIGHTS[name]), label=f"alpha:w:{name}"
            )
        names = [n for n, _ in self.TIMESCALES]
        inputs: list[Incr[Any]] = [self.signals[n].watch() for n in names] + [
            self.weights[n].watch() for n in names
        ]
        k = len(names)

        def _blend(vals: tuple[Any, ...]) -> dict[str, float]:
            return {names[i]: float(vals[i]) * float(vals[k + i]) for i in range(k)}

        self._contrib: Incr[dict[str, float]] = self.state.map_n(
            inputs, _blend, label="alpha:contributions"
        )
        self._total: Incr[float] = self.state.map(
            self._contrib, lambda d: sum(d.values()), label="alpha:blended"
        )
        self._obs_contrib: Observer[dict[str, float]] = self.state.observe(self._contrib)
        self._obs_total: Observer[float] = self.state.observe(self._total)
        self.state.stabilize()

    def set_signals(self, **values: float) -> None:
        for name, val in values.items():
            if name not in self.signals:
                raise KeyError(f"unknown alpha signal: {name}")
            if not math.isfinite(val) or abs(val) > 500:
                raise ValueError("alpha signal must be finite and within ±500 bps")
            self.signals[name].set(float(val))
        self.state.stabilize()

    def set_weights(self, **values: float) -> None:
        for name, val in values.items():
            if name not in self.weights:
                raise KeyError(f"unknown alpha weight: {name}")
            self.weights[name].set(float(val))
        self.state.stabilize()

    @property
    def blended_bps(self) -> float:
        return self._obs_total.value()

    @property
    def contributions(self) -> dict[str, float]:
        return dict(self._obs_contrib.value())

    def drift_path_bps(self, n_buckets: int, bucket_minutes: float) -> list[float]:
        """Per-bucket incremental expected drift (bps) from decaying signals."""
        contrib = self._obs_contrib.value()
        taus = dict(self.TIMESCALES)
        out: list[float] = []
        for j in range(n_buckets):
            t0, t1 = j * bucket_minutes, (j + 1) * bucket_minutes
            out.append(
                sum(
                    c * (math.exp(-t0 / taus[name]) - math.exp(-t1 / taus[name]))
                    for name, c in contrib.items()
                )
            )
        return out

    def urgency_tilt(self, side: Side, *, scale: float = 0.15, cap: float = 2.5) -> float:
        """Front-load (positive) when expected drift is adverse to ``side``."""
        raw = float(side.value) * self.blended_bps * scale
        return max(-cap, min(cap, raw))

    def snapshot(self) -> dict[str, Any]:
        return {
            "signals": {n: self.signals[n].value for n, _ in self.TIMESCALES},
            "weights": {n: self.weights[n].value for n, _ in self.TIMESCALES},
            "taus_min": dict(self.TIMESCALES),
            "contributions": {k: round(v, 3) for k, v in self.contributions.items()},
            "blended_bps": round(self.blended_bps, 3),
        }


# ---------------------------------------------------------------------------
# Statistics: Welch t-test with Student-t p-values (no SciPy)
# ---------------------------------------------------------------------------


def _betacf(a: float, b: float, x: float) -> float:
    max_iter, eps, fpmin = 200, 3e-14, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > fpmin else fpmin)
    h = d
    for m in range(1, max_iter + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > fpmin else fpmin)
        c = 1.0 + aa / c
        c = c if abs(c) > fpmin else fpmin
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > fpmin else fpmin)
        c = 1.0 + aa / c
        c = c if abs(c) > fpmin else fpmin
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < eps:
            break
    return h


def _betainc(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    ln_bt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
    bt = math.exp(ln_bt + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def _two_sided_p(t_stat: float, df: float) -> float:
    if not math.isfinite(t_stat):
        return 0.0
    return _betainc(df / 2.0, 0.5, df / (df + t_stat * t_stat))


def _mean_var(xs: Sequence[float]) -> tuple[float, float]:
    n = len(xs)
    m = sum(xs) / n
    var = sum((x - m) ** 2 for x in xs) / (n - 1) if n > 1 else 0.0
    return m, var


def welch_t_test(a: Sequence[float], b: Sequence[float]) -> dict[str, float]:
    """Welch's unequal-variance t-test (two-sided) of ``mean(a) - mean(b)``."""
    if len(a) < 2 or len(b) < 2:
        raise ValueError("each sample needs at least 2 observations")
    ma, va = _mean_var(a)
    mb, vb = _mean_var(b)
    se2 = va / len(a) + vb / len(b)
    diff = ma - mb
    if se2 <= 0:
        return {"diff": diff, "t": math.inf if diff else 0.0, "df": 1.0, "p": 0.0 if diff else 1.0}
    t_stat = diff / math.sqrt(se2)
    df_num = se2**2
    df_den = (va / len(a)) ** 2 / (len(a) - 1) + (vb / len(b)) ** 2 / (len(b) - 1)
    df = df_num / df_den if df_den > 0 else float(len(a) + len(b) - 2)
    return {
        "diff": diff,
        "t": t_stat,
        "df": df,
        "p": _two_sided_p(t_stat, df),
        "se": math.sqrt(se2),
    }


@dataclass(frozen=True)
class ArmConfig:
    """One arm of an execution-algorithm A/B experiment."""

    name: str
    strategy: Strategy
    urgency: float = 1.5
    pov_rate: float = 0.10
    use_dark: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "strategy": self.strategy.value,
            "urgency": self.urgency,
            "pov_rate": self.pov_rate,
            "use_dark": self.use_dark,
        }


@dataclass
class ABResult:
    """Outcome of a cluster-randomised execution A/B experiment."""

    arm_a: ArmConfig
    arm_b: ArmConfig
    arms: dict[str, dict[str, float]]
    cluster_test: dict[str, float]
    naive_test: dict[str, float]
    winner: str
    orders: list[dict[str, Any]]
    metric: str = "adjusted"

    def to_dict(self) -> dict[str, Any]:
        def _r(d: Mapping[str, float]) -> dict[str, float]:
            return {k: round(v, 4) if math.isfinite(v) else v for k, v in d.items()}

        return {
            "arm_a": self.arm_a.to_dict(),
            "arm_b": self.arm_b.to_dict(),
            "arms": {k: _r(v) for k, v in self.arms.items()},
            "cluster_test": _r(self.cluster_test),
            "naive_test": _r(self.naive_test),
            "winner": self.winner,
            "metric": self.metric,
            "orders": self.orders[:24],
        }


def run_ab_experiment(
    arm_a: ArmConfig,
    arm_b: ArmConfig,
    *,
    n_orders: int = 48,
    cluster_size: int = 4,
    seed: int = 11,
    impact: MarketImpactModel | None = None,
    n_buckets: int = 13,
    alpha: float = 0.05,
    metric: str = "adjusted",
) -> ABResult:
    """Run a cluster-randomised A/B test of two execution configurations.

    Orders in the same cluster (symbol-day) share the market price path and
    so have correlated outcomes. Whole clusters are randomised to an arm and
    the Welch test is computed on cluster means; the naive order-level test is
    reported alongside to illustrate its inflated significance.

    ``metric`` is ``"adjusted"`` (market-adjusted shortfall, default) or
    ``"raw"`` (total implementation shortfall).
    """
    if metric not in ("adjusted", "raw"):
        raise ValueError("metric must be 'adjusted' or 'raw'")
    if n_orders < 8 or n_orders > 400:
        raise ValueError("n_orders must be within [8, 400]")
    if cluster_size < 1:
        raise ValueError("cluster_size must be >= 1")
    model = impact or MarketImpactModel()
    rng = random.Random(seed)
    n_clusters = max(4, math.ceil(n_orders / cluster_size))
    clusters = list(range(n_clusters))
    rng.shuffle(clusters)
    arm_of = {c: ("A" if i % 2 == 0 else "B") for i, c in enumerate(clusters)}

    order_rows: list[dict[str, Any]] = []
    per_arm: dict[str, list[float]] = {"A": [], "B": []}
    per_cluster: dict[int, list[float]] = {}
    for i in range(n_orders):
        cluster = i // cluster_size % n_clusters
        arm_name = arm_of[cluster]
        cfg = arm_a if arm_name == "A" else arm_b
        pct_adv = min(0.08, max(0.005, rng.lognormvariate(math.log(0.02), 0.6)))
        side = Side.BUY if rng.random() < 0.5 else Side.SELL
        res = simulate_execution(
            strategy=cfg.strategy,
            side=side,
            qty=round(pct_adv * model.adv_shares),
            n_buckets=n_buckets,
            pov_rate=cfg.pov_rate,
            urgency=cfg.urgency,
            use_dark=cfg.use_dark,
            impact=model,
            seed=seed * 1_000 + cluster,  # shared symbol-day path → correlation
        )
        outcome = res.adjusted_is_bps if metric == "adjusted" else res.is_bps
        per_arm[arm_name].append(outcome)
        per_cluster.setdefault(cluster, []).append(outcome)
        order_rows.append(
            {
                "order": f"P{i + 1:03d}",
                "cluster": cluster,
                "arm": arm_name,
                "side": side.name,
                "pct_adv": round(100 * pct_adv, 2),
                "is_bps": round(res.is_bps, 2),
                "adjusted_is_bps": round(res.adjusted_is_bps, 2),
            }
        )

    cluster_means = {c: sum(v) / len(v) for c, v in per_cluster.items()}
    ca = [m for c, m in cluster_means.items() if arm_of[c] == "A"]
    cb = [m for c, m in cluster_means.items() if arm_of[c] == "B"]
    cluster_test = welch_t_test(ca, cb)
    naive_test = welch_t_test(per_arm["A"], per_arm["B"])
    arms: dict[str, dict[str, float]] = {}
    for key, vals, cvals in (("A", per_arm["A"], ca), ("B", per_arm["B"], cb)):
        m, v = _mean_var(vals)
        arms[key] = {
            "orders": float(len(vals)),
            "clusters": float(len(cvals)),
            "mean_bps": m,
            "std_bps": math.sqrt(v),
        }
    if cluster_test["p"] < alpha:
        winner = arm_a.name if cluster_test["diff"] < 0 else arm_b.name
    else:
        winner = "inconclusive"
    return ABResult(arm_a, arm_b, arms, cluster_test, naive_test, winner, order_rows, metric)


# ---------------------------------------------------------------------------
# Live TCA monitor (IncrMap blotter)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TcaRecord:
    """Post-trade TCA row kept in the live blotter."""

    order_id: str
    strategy: str
    side: str
    notional: float
    is_bps: float
    vwap_slippage_bps: float
    dark_pct: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "strategy": self.strategy,
            "side": self.side,
            "notional": round(self.notional, 2),
            "is_bps": round(self.is_bps, 3),
            "vwap_slippage_bps": round(self.vwap_slippage_bps, 3),
            "dark_pct": round(self.dark_pct, 2),
        }


_Agg = tuple[tuple[str, float, float, int], ...]


def _agg_add(acc: _Agg, rec: TcaRecord, sign: int) -> _Agg:
    d = {k: (n, w, c) for k, n, w, c in acc}
    n, w, c = d.get(rec.strategy, (0.0, 0.0, 0))
    n += sign * rec.notional
    w += sign * rec.notional * rec.is_bps
    c += sign
    if c <= 0:
        d.pop(rec.strategy, None)
    else:
        d[rec.strategy] = (n, w, c)
    return tuple(sorted((k, v[0], v[1], v[2]) for k, v in d.items()))


class TcaMonitor:
    """Incremental TCA blotter: ``O(|Δ|)`` notional-weighted shortfall per strategy."""

    def __init__(self, state: State | None = None, *, capacity: int = 64) -> None:
        self.state = state if state is not None else State()
        self.capacity = capacity
        self.blotter: MapVar[str, TcaRecord] = MapVar(self.state, label="tca:blotter")
        empty: _Agg = ()
        agg = self.blotter.watch().unordered_fold(
            init=empty,
            add=lambda acc, _k, r: _agg_add(acc, r, 1),
            remove=lambda acc, _k, r: _agg_add(acc, r, -1),
            label="tca:by_strategy",
        )
        self._obs: Observer[_Agg] = self.state.observe(agg)
        self._seq = 0
        self.state.stabilize()

    def record(self, result: ExecutionResult) -> TcaRecord:
        self._seq += 1
        dark_qty = sum(f.qty for f in result.fills if f.kind is not VenueKind.LIT)
        rec = TcaRecord(
            order_id=f"ORD-{self._seq:04d}",
            strategy=result.strategy.value,
            side=result.side.name,
            notional=result.filled * result.avg_price,
            is_bps=result.is_bps,
            vwap_slippage_bps=result.vwap_slippage_bps,
            dark_pct=100.0 * dark_qty / result.filled if result.filled > 0 else 0.0,
        )
        self.blotter.set(rec.order_id, rec)
        if len(self.blotter) > self.capacity:
            oldest = min(self.blotter.data)
            self.blotter.remove(oldest)
        self.state.stabilize()
        return rec

    def by_strategy(self) -> list[dict[str, Any]]:
        return [
            {
                "strategy": k,
                "orders": c,
                "notional": round(n, 2),
                "wavg_is_bps": round(w / n, 3) if n else 0.0,
            }
            for k, n, w, c in self._obs.value()
        ]

    def snapshot(self) -> dict[str, Any]:
        rows = sorted(self.blotter.data.values(), key=lambda r: r.order_id, reverse=True)
        return {
            "orders": len(self.blotter),
            "by_strategy": self.by_strategy(),
            "blotter": [r.to_dict() for r in rows[:12]],
        }
