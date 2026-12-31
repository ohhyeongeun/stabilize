"""Tests for Two Sigma-inspired modules: Memento, FastFreeze, Cook DRF, and Marbles."""

from __future__ import annotations

from pathlib import Path

import pytest

from stabilize import (
    CheckpointManager,
    CookScheduler,
    JobStatus,
    MarbleAssertionError,
    MementoStore,
    ResourcePool,
    State,
    assert_dag_invariant,
    assert_marble,
    memento_map,
    memento_map2,
)


def test_memento_content_addressed_provenance_and_disk_persistence(tmp_path: Path) -> None:
    backing = tmp_path / "memento_cache.json"
    store = MementoStore(backing_file=backing)
    state = State()
    x = state.var(10, label="x")
    y = state.var(5, label="y")

    calls = 0

    def _expensive(a: int, b: int) -> int:
        nonlocal calls
        calls += 1
        return a * a + b

    sq_plus = memento_map2(state, store, x.watch(), y.watch(), _expensive, name="sq_plus")
    doubled = memento_map(state, store, sq_plus, lambda v: v * 2, name="double")
    obs = state.observe(doubled)

    state.stabilize()
    assert obs.value() == 210
    assert calls == 1 and store.misses == 2 and store.hits == 0

    # Move to B -> cache miss
    x.set(12)
    state.stabilize()
    assert obs.value() == 298
    assert calls == 2

    # Return to A -> instant SHA-256 Memento cache HIT (expensive fn NOT called!)
    x.set(10)
    state.stabilize()
    assert obs.value() == 210
    assert calls == 2
    assert store.hits >= 2
    assert store.hit_rate_pct > 0.0

    # Verify disk persistence reloads cached entries cleanly
    reloaded = MementoStore(backing_file=backing)
    assert len(reloaded) == len(store)
    val, rec = reloaded.eval_cached("sq_plus", lambda: -1, inputs=[10, 5], version="v1")
    assert val == 105 and rec.cache_hit is True


def test_fastfreeze_checkpoint_restore_and_patdiff() -> None:
    state = State()
    spot = state.var(100.0, label="spot")
    vol = state.var(0.20, label="vol")
    pv = state.map2(spot.watch(), vol.watch(), lambda s, v: round(s * (1.0 + v), 2))
    obs = state.observe(pv)
    state.stabilize()
    assert obs.value() == 120.0

    mgr = CheckpointManager(state, {"spot": spot, "vol": vol})
    cp1 = mgr.freeze("baseline")
    assert cp1.checkpoint_id == "ff-001" and len(cp1.digest) == 16

    spot.set(135.0)
    vol.set(0.35)
    state.stabilize()
    assert obs.value() == 182.25
    cp2 = mgr.freeze("shock")

    pair_diff = mgr.diff_checkpoints(cp1.checkpoint_id, cp2.checkpoint_id)
    assert "spot: 100.0" in pair_diff and "spot: 135.0" in pair_diff

    restored_cp, restore_diff = mgr.restore(cp1.checkpoint_id)
    assert restored_cp.checkpoint_id == "ff-001"
    assert obs.value() == 120.0
    assert "restored:ff-001" in restore_diff
    assert_dag_invariant(state, note="DAG invariants hold after FastFreeze restore")


def test_cook_drf_fair_scheduling_and_intelligent_preemption() -> None:
    sched = CookScheduler(ResourcePool(cpus=32.0, mem_gb=128.0, gpus=8))
    j1 = sched.submit(
        user="quant-alpha", name="backtest-a", cpus=16.0, mem_gb=64.0, gpus=4, priority=40
    )
    j2 = sched.submit(
        user="quant-alpha", name="backtest-b", cpus=16.0, mem_gb=64.0, gpus=4, priority=30
    )
    def _status(jid: str) -> JobStatus:
        return next(j.status for j in sched.jobs if j.job_id == jid)

    assert _status(j1.job_id) is JobStatus.RUNNING
    assert _status(j2.job_id) is JobStatus.RUNNING
    assert sched.dominant_share("quant-alpha") == 1.0
    assert sched.dominant_share("risk-desk") == 0.0

    # Under-share user submits urgent risk job -> DRF preempts lower-priority j2
    j3 = sched.submit(
        user="risk-desk",
        name="intraday-var",
        cpus=8.0,
        mem_gb=32.0,
        gpus=2,
        priority=95,
        duration_ticks=2,
    )
    assert _status(j3.job_id) is JobStatus.RUNNING
    assert _status(j2.job_id) is JobStatus.PREEMPTED and j2.preempt_count == 1
    assert len(sched.preemptions) == 1
    assert sched.preemptions[0].preempted_job_id == j2.job_id
    assert sched.preemptions[0].incoming_job_id == j3.job_id

    # Advance 2 ticks -> j3 completes and preempted j2 automatically resumes
    completed = sched.step(2)
    assert completed == 1 and _status(j3.job_id) is JobStatus.COMPLETED
    assert _status(j2.job_id) is JobStatus.RUNNING


def test_marbles_contextual_assertion_formatting() -> None:
    assert_marble(True, note="never fails when condition holds")

    with pytest.raises(MarbleAssertionError) as exc_info:
        assert_marble(
            False,
            note="Net delta breached hedging desk limit during VIX spike",
            expected="regime: NORMAL\ndelta: 10.0",
            actual="regime: STRESS\ndelta: 48.5",
            context={"desk": "options-mm", "vix": 31.2},
        )

    rendered = str(exc_info.value)
    assert "MarbleAssertionError" in rendered
    assert "desk = 'options-mm'" in rendered
    assert "Net delta breached hedging desk limit" in rendered
    assert "Diff" in rendered
