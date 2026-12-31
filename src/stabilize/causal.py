"""Multivariate time-series causal discovery inspired by Bloomberg's Causal-TS.

Models core ideas from ``github.com/bloomberg/causal-ts`` in zero-dependency
pure Python and integrates discovered causal structures directly into live
``stabilize.State`` predictive DAGs:

* **Lagged Partial Correlation & Granger Causality**: evaluates directed edges
  ``X(t - lag) -> Y(t)`` by regressing ``Y(t)`` on autoregressive controls
  ``Y(t - 1..max_lag)`` (plus optional nonstationary time-index covariate ``t``)
  and computing exact OLS partial correlation and Granger F-test statistics.
* **Nonstationary Time-Index Conditioning (``CDNOTS``-style)**: when
  ``include_time_index=True``, includes a linear + quadratic time trend basis
  in the conditioning set so shared secular market trends do not produce
  spurious causal edges.
* **Live ``stabilize.State`` Compilation** (:func:`compile_causal_dag`): turns a
  discovered :class:`CausalGraph` into live incremental prediction & anomaly
  residual nodes inside ``stabilize.State``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .engine import Incr, State, Var


@dataclass(frozen=True)
class CausalEdge:
    """Directed lagged causal edge ``source(t - lag) -> target(t)``."""

    source: str
    target: str
    lag: int
    weight: float
    partial_corr: float
    f_stat: float
    p_value: float
    significant: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "lag": self.lag,
            "weight": round(self.weight, 4),
            "partial_corr": round(self.partial_corr, 4),
            "f_stat": round(self.f_stat, 3),
            "p_value": round(self.p_value, 6),
            "significant": self.significant,
        }


@dataclass(frozen=True)
class CausalGraph:
    """Result of multivariate time-series causal structure learning."""

    variables: tuple[str, ...]
    edges: tuple[CausalEdge, ...]
    all_candidates: tuple[CausalEdge, ...]
    max_lag: int
    alpha: float
    include_time_index: bool
    n_samples: int
    spurious_suppressed: int = 0
    node_r2: dict[str, float] = field(default_factory=dict)

    def parents_of(self, target: str) -> list[CausalEdge]:
        return [e for e in self.edges if e.target == target]

    def to_dict(self) -> dict[str, Any]:
        return {
            "variables": list(self.variables),
            "edges": [e.to_dict() for e in self.edges],
            "candidate_count": len(self.all_candidates),
            "max_lag": self.max_lag,
            "alpha": self.alpha,
            "include_time_index": self.include_time_index,
            "n_samples": self.n_samples,
            "spurious_suppressed": self.spurious_suppressed,
            "node_r2": {k: round(v, 4) for k, v in self.node_r2.items()},
        }


def _solve_linear_system(a: list[list[float]], b: list[float]) -> list[float]:
    """Solve ``A x = b`` via Gaussian elimination with partial pivoting + ridge guard."""
    n = len(b)
    mat = [[*row, b[i]] for i, row in enumerate(a)]
    for i in range(n):
        mat[i][i] += 1e-9  # tiny Tikhonov ridge prevents singular matrix collapse

    for col in range(n):
        pivot_row = max(range(col, n), key=lambda r: abs(mat[r][col]))
        if abs(mat[pivot_row][col]) < 1e-14:
            continue
        if pivot_row != col:
            mat[col], mat[pivot_row] = mat[pivot_row], mat[col]
        pivot = mat[col][col]
        for j in range(col, n + 1):
            mat[col][j] /= pivot
        for row in range(n):
            if row == col:
                continue
            factor = mat[row][col]
            if factor != 0.0:
                for j in range(col, n + 1):
                    mat[row][j] -= factor * mat[col][j]
    return [mat[i][n] for i in range(n)]


def _ols_fit(
    x_rows: Sequence[Sequence[float]],
    y_vals: Sequence[float],
) -> tuple[list[float], list[float], float]:
    """Fit ordinary least squares ``y ~ X beta`` returning ``(beta, residuals, rss)``."""
    n = len(y_vals)
    p = len(x_rows[0])
    xtx = [[0.0] * p for _ in range(p)]
    xty = [0.0] * p

    for i in range(n):
        row = x_rows[i]
        yi = y_vals[i]
        for j in range(p):
            rj = row[j]
            xty[j] += rj * yi
            for k in range(j, p):
                xtx[j][k] += rj * row[k]
    for j in range(p):
        for k in range(j):
            xtx[j][k] = xtx[k][j]

    beta = _solve_linear_system(xtx, xty)
    residuals: list[float] = []
    rss = 0.0
    for i in range(n):
        pred = sum(x_rows[i][j] * beta[j] for j in range(p))
        err = y_vals[i] - pred
        residuals.append(err)
        rss += err * err
    return beta, residuals, rss


def _two_sided_t_pvalue(t_abs: float, df: int) -> float:
    """Accurate two-sided p-value approximation for Student's t using normal/Wilson-Hilferty."""
    if df <= 0 or not math.isfinite(t_abs):
        return 1.0
    # Convert t^2 = F(1, df) via effective z-score (accurate for df >= 5, zero deps)
    if df > 2:
        z = t_abs * math.sqrt(df / (df + (t_abs * t_abs) / 4.0))
        # Adjust slightly for heavy finite-df tails via Cornish-Fisher term
        z_adj = z * (1.0 - (1.0 + z * z) / (4.0 * max(df, 4)))
        z_eff = max(0.0, z_adj)
    else:
        z_eff = t_abs / math.sqrt(1.0 + t_abs * t_abs / max(df, 1))
    return max(1e-12, min(1.0, math.erfc(z_eff / math.sqrt(2.0))))


def _pearson_corr(xs: Sequence[float], ys: Sequence[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((xs[i] - mx) * (ys[i] - my) for i in range(n))
    den_x = sum((xs[i] - mx) ** 2 for i in range(n))
    den_y = sum((ys[i] - my) ** 2 for i in range(n))
    if den_x <= 1e-15 or den_y <= 1e-15:
        return 0.0
    return max(-1.0, min(1.0, num / math.sqrt(den_x * den_y)))


def _discover_raw(
    series: Mapping[str, Sequence[float]],
    *,
    max_lag: int,
    alpha: float,
    include_time_index: bool,
    min_partial_corr: float,
) -> tuple[list[CausalEdge], list[CausalEdge], dict[str, float]]:
    names = tuple(series.keys())
    n = len(next(iter(series.values())))
    rows_start = max_lag
    eff_n = n - rows_start

    # Standardize each series for scale-invariant partial correlations & weights
    normed: dict[str, list[float]] = {}
    for name in names:
        vals = [float(v) for v in series[name]]
        mean = sum(vals) / n
        var = sum((v - mean) ** 2 for v in vals) / max(n - 1, 1)
        std = math.sqrt(var) if var > 1e-15 else 1.0
        normed[name] = [(v - mean) / std for v in vals]

    # Normalized time index covariates for CDNOTS nonstationarity conditioning
    t_lin = [((t - rows_start) / max(eff_n - 1, 1)) * 2.0 - 1.0 for t in range(n)]
    t_quad = [v * v for v in t_lin]

    all_candidates: list[CausalEdge] = []
    significant_edges: list[CausalEdge] = []
    node_r2: dict[str, float] = {}

    for target in names:
        y = [normed[target][t] for t in range(rows_start, n)]
        y_mean = sum(y) / eff_n
        tss = sum((yi - y_mean) ** 2 for yi in y)

        # Control matrix Z: intercept + target autoregressive lags + optional time basis
        z_rows: list[list[float]] = []
        for t in range(rows_start, n):
            row = [1.0]
            for lag in range(1, max_lag + 1):
                row.append(normed[target][t - lag])
            if include_time_index:
                row.append(t_lin[t])
                row.append(t_quad[t])
            z_rows.append(row)

        _, resid_y, rss_restricted = _ols_fit(z_rows, y)
        best_r2 = max(0.0, 1.0 - (rss_restricted / tss)) if tss > 1e-15 else 0.0

        for source in names:
            if source == target:
                continue
            best_edge: CausalEdge | None = None
            for lag in range(1, max_lag + 1):
                x_lag = [normed[source][t - lag] for t in range(rows_start, n)]
                _, resid_x, _ = _ols_fit(z_rows, x_lag)
                parcorr = _pearson_corr(resid_x, resid_y)

                full_rows = [z_rows[i] + [x_lag[i]] for i in range(eff_n)]
                beta_full, _, rss_full = _ols_fit(full_rows, y)
                df_denom = eff_n - len(full_rows[0])
                if df_denom <= 2 or rss_full <= 1e-15:
                    f_stat = 0.0
                    p_val = 1.0
                else:
                    gain = max(0.0, rss_restricted - rss_full)
                    f_stat = (gain / 1.0) / (rss_full / df_denom)
                    p_val = _two_sided_t_pvalue(math.sqrt(max(0.0, f_stat)), df_denom)

                sig = (p_val < alpha) and (abs(parcorr) >= min_partial_corr)
                cand = CausalEdge(
                    source=source,
                    target=target,
                    lag=lag,
                    weight=beta_full[-1],
                    partial_corr=parcorr,
                    f_stat=f_stat,
                    p_value=p_val,
                    significant=sig,
                )
                all_candidates.append(cand)
                if best_edge is None or abs(cand.partial_corr) > abs(best_edge.partial_corr):
                    best_edge = cand
                if sig and tss > 1e-15:
                    r2_full = max(0.0, 1.0 - (rss_full / tss))
                    if r2_full > best_r2:
                        best_r2 = r2_full

            if best_edge is not None and best_edge.significant:
                significant_edges.append(best_edge)

        node_r2[target] = best_r2

    significant_edges.sort(key=lambda e: (-abs(e.partial_corr), e.source, e.target))
    return significant_edges, all_candidates, node_r2


def discover_causal_graph(
    series: Mapping[str, Sequence[float]],
    *,
    max_lag: int = 2,
    alpha: float = 0.02,
    include_time_index: bool = True,
    min_partial_corr: float = 0.22,
) -> CausalGraph:
    """Discover lagged directed causal edges across multivariate time series.

    When ``include_time_index=True`` (Bloomberg ``causal-ts`` ``CDNOTS``
    principle), conditions every independence test on a smooth time-index node
    so shared secular drifts do not create false-positive causal links.
    """
    if len(series) < 2:
        raise ValueError("discover_causal_graph requires at least 2 variables")
    if max_lag < 1:
        raise ValueError("max_lag must be >= 1")
    lengths = {len(v) for v in series.values()}
    if len(lengths) != 1:
        raise ValueError("All series must have the same length")
    n = next(iter(lengths))
    if n < max_lag + 12:
        raise ValueError(f"Need at least {max_lag + 12} observations, got {n}")

    edges, candidates, node_r2 = _discover_raw(
        series,
        max_lag=max_lag,
        alpha=alpha,
        include_time_index=include_time_index,
        min_partial_corr=min_partial_corr,
    )

    suppressed = 0
    if include_time_index:
        naive_edges, _, _ = _discover_raw(
            series,
            max_lag=max_lag,
            alpha=alpha,
            include_time_index=False,
            min_partial_corr=min_partial_corr,
        )
        sig_pairs = {(e.source, e.target) for e in edges}
        naive_pairs = {(e.source, e.target) for e in naive_edges}
        suppressed = len(naive_pairs - sig_pairs)

    return CausalGraph(
        variables=tuple(series.keys()),
        edges=tuple(edges),
        all_candidates=tuple(candidates),
        max_lag=max_lag,
        alpha=alpha,
        include_time_index=include_time_index,
        n_samples=n,
        spurious_suppressed=suppressed,
        node_r2=node_r2,
    )


def generate_quant_causal_dataset(
    n_samples: int = 120,
    *,
    trend_strength: float = 0.08,
    seed: int = 42,
) -> dict[str, list[float]]:
    """Generate a reproducible nonstationary macro-crypto time series dataset.

    Ground-truth causal DAG:
    * ``EFFR_SHOCK(t-1) -> VIX(t)`` (positive)
    * ``VIX(t-1) -> BTC_RET(t)`` (negative)
    * ``BTC_RET(t-1) -> ETH_RET(t)`` (positive)
    * ``GLOBAL_TREND`` shared secular drift contaminates ``EFFR_SHOCK`` and
      ``GOLD_DRIFT`` (no true causal link between ``GOLD_DRIFT`` and ``BTC_RET``
      or ``ETH_RET``), testing ``CDNOTS`` nonstationary deconfounding.
    """
    # Deterministic LCG + Box-Muller Gaussian noise (zero random global state)
    s = seed & 0xFFFFFFFF

    def rand_norm() -> float:
        nonlocal s
        s = (1664525 * s + 1013904223) & 0xFFFFFFFF
        u1 = max(1e-9, s / 4294967296.0)
        s = (1664525 * s + 1013904223) & 0xFFFFFFFF
        u2 = s / 4294967296.0
        return math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)

    effr: list[float] = [0.0]
    vix: list[float] = [0.0]
    btc: list[float] = [0.0]
    eth: list[float] = [0.0]
    gold: list[float] = [0.0]

    for t in range(1, n_samples):
        drift = trend_strength * t
        effr.append(0.35 * effr[t - 1] + 0.55 * drift + rand_norm() * 0.65)
        vix.append(
            0.30 * vix[t - 1]
            + 0.72 * (effr[t - 1] - 0.55 * trend_strength * (t - 1))
            + 0.25 * drift
            + rand_norm() * 0.55
        )
        btc.append(
            0.25 * btc[t - 1]
            - 0.68 * (vix[t - 1] - 0.25 * trend_strength * (t - 1))
            + 0.50 * drift
            + rand_norm() * 0.55
        )
        eth.append(
            0.20 * eth[t - 1]
            + 0.78 * (btc[t - 1] - 0.50 * trend_strength * (t - 1))
            + 0.52 * drift
            + rand_norm() * 0.50
        )
        # Independent asset sharing only the secular macro drift (confounder trap!)
        gold.append(0.25 * gold[t - 1] + 0.65 * drift + rand_norm() * 0.50)

    return {
        "EFFR_SHOCK": effr,
        "VIX": vix,
        "BTC_RET": btc,
        "ETH_RET": eth,
        "GOLD_DRIFT": gold,
    }


def compile_causal_dag(
    state: State,
    graph: CausalGraph,
    inputs: Mapping[str, Var[float]],
) -> dict[str, Incr[float]]:
    """Compile a discovered :class:`CausalGraph` into live ``stabilize.State`` nodes.

    For each variable with discovered causal parents, creates an incremental
    prediction node ``pred:<var>`` combining parent ``Var`` signals via their
    learned causal weights.
    """
    predictions: dict[str, Incr[float]] = {}
    for var_name in graph.variables:
        parents = graph.parents_of(var_name)
        if not parents:
            predictions[var_name] = state.const(0.0, label=f"causal_pred:{var_name}")
            continue
        terms = [
            inputs[edge.source].watch().map(
                lambda x, w=edge.weight: x * w,  # type: ignore[misc]
                label=f"causal_edge:{edge.source}->{var_name}(t-{edge.lag})",
            )
            for edge in parents
            if edge.source in inputs
        ]
        if not terms:
            predictions[var_name] = state.const(0.0, label=f"causal_pred:{var_name}")
        else:
            predictions[var_name] = state.unordered_array_fold(
                terms,
                init=0.0,
                add=lambda acc, x: acc + x,
                remove=lambda acc, x: acc - x,
                label=f"causal_pred:{var_name}",
            )
    return predictions


__all__ = [
    "CausalEdge",
    "CausalGraph",
    "compile_causal_dag",
    "discover_causal_graph",
    "generate_quant_causal_dataset",
]
