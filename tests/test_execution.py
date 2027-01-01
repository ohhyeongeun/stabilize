"""Tests for Millennium-inspired algorithmic execution, impact, TCA & A/B module."""

from __future__ import annotations

import math

import pytest

from stabilize.execution import (
    ArmConfig,
    IntradayAlphaModel,
    MarketImpactModel,
    Side,
    Strategy,
    TcaMonitor,
    build_schedule,
    intraday_volume_profile,
    run_ab_experiment,
    simulate_execution,
    welch_t_test,
)


def test_volume_profile_is_u_shaped_and_normalised() -> None:
    prof = intraday_volume_profile(13)
    assert len(prof) == 13
    assert math.isclose(sum(prof), 1.0, rel_tol=1e-9)
    # Open and close buckets exceed midday bucket
    assert prof[0] > prof[6]
    assert prof[-1] > prof[6]


def test_schedules_conservation_and_urgency() -> None:
    vols = [100_000.0 * w for w in intraday_volume_profile(13)]
    for strat in (Strategy.TWAP, Strategy.VWAP, Strategy.IS):
        plan = build_schedule(strat, 10_000.0, vols)
        assert math.isclose(sum(plan), 10_000.0, rel_tol=1e-9)
    # Higher urgency front-loads IS trajectory
    calm = build_schedule(Strategy.IS, 10_000.0, vols, urgency=0.2)
    urgent = build_schedule(Strategy.IS, 10_000.0, vols, urgency=4.0)
    assert urgent[0] > calm[0]
    # POV caps at pov_rate * volume so a huge order leaves unfilled shares
    pov = build_schedule(Strategy.POV, 50_000.0, vols, pov_rate=0.10)
    assert math.isclose(sum(pov), 10_000.0, rel_tol=1e-9)


def test_execution_tca_attribution_exact_and_dark_savings() -> None:
    res_dark = simulate_execution(
        strategy=Strategy.VWAP, side=Side.BUY, qty=200_000.0, use_dark=True, seed=19
    )
    res_lit = simulate_execution(
        strategy=Strategy.VWAP, side=Side.BUY, qty=200_000.0, use_dark=False, seed=19
    )
    assert math.isclose(sum(res_dark.attribution.values()), res_dark.is_bps, abs_tol=1e-9)
    assert math.isclose(sum(res_lit.attribution.values()), res_lit.is_bps, abs_tol=1e-9)
    # Dark pool fills save half-spread + temporary impact + leakage
    assert res_dark.adjusted_is_bps < res_lit.adjusted_is_bps
    assert any(v["kind"] == "DARK" for v in res_dark.venues)
    assert all(v["kind"] in ("INTERNAL", "LIT") for v in res_lit.venues)


def test_intraday_alpha_dag_and_drift_decay() -> None:
    alpha = IntradayAlphaModel()
    alpha.set_signals(ofi_1m=6.0, reversion_5m=-2.0, momentum_30m=5.0)
    # 6*0.5 + (-2)*0.3 + 5*0.8 = 3.0 - 0.6 + 4.0 = 6.4 bps
    assert math.isclose(alpha.blended_bps, 6.4, abs_tol=1e-9)
    path = alpha.drift_path_bps(13, 7.5)
    assert len(path) == 13
    # Most drift arrives early and decays monotonically for positive contributions
    assert path[0] > path[-1]
    assert alpha.urgency_tilt(Side.BUY) > 0
    assert alpha.urgency_tilt(Side.SELL) < 0


def test_welch_t_test_and_cluster_ab_experiment() -> None:
    same = welch_t_test([1.0, 2.0, 3.0, 4.0], [1.0, 2.0, 3.0, 4.0])
    assert math.isclose(same["t"], 0.0, abs_tol=1e-12)
    assert math.isclose(same["p"], 1.0, abs_tol=1e-12)

    diff = welch_t_test([10.0, 11.0, 10.5, 10.2], [1.0, 1.5, 1.2, 0.8])
    assert diff["p"] < 1e-4

    ab = run_ab_experiment(
        ArmConfig("VWAP-lit", Strategy.VWAP, use_dark=False),
        ArmConfig("IS-dark", Strategy.IS, urgency=1.0, use_dark=True),
        n_orders=48,
        cluster_size=4,
        seed=23,
        metric="adjusted",
    )
    assert ab.winner == "IS-dark"
    assert ab.cluster_test["p"] < 0.05
    # Cluster df is much smaller than naive order-level df
    assert ab.cluster_test["df"] < ab.naive_test["df"]


def test_tca_monitor_incremental_blotter() -> None:
    mon = TcaMonitor(capacity=4)
    for i, strat in enumerate(
        (Strategy.TWAP, Strategy.VWAP, Strategy.IS, Strategy.VWAP, Strategy.POV)
    ):
        res = simulate_execution(strategy=strat, side=Side.BUY, qty=100_000.0, seed=100 + i)
        mon.record(res)
    snap = mon.snapshot()
    # Capacity 4 evicted the earliest TWAP order
    assert snap["orders"] == 4
    strats = {row["strategy"] for row in snap["by_strategy"]}
    assert "TWAP" not in strats
    assert {"VWAP", "IS", "POV"} <= strats
    mon.state.check_invariants()


def test_market_impact_validation() -> None:
    model = MarketImpactModel()
    assert model.temporary_bps(0.0) == 0.0
    assert model.square_root_bps(model.adv_shares) == pytest.approx(model.daily_vol_bps)
    with pytest.raises(ValueError):
        build_schedule(Strategy.POV, 1000.0, [10_000.0], pov_rate=0.9)
