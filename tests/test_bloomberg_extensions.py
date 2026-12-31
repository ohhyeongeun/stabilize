"""Tests for Bloomberg-inspired modules: BlazingMQ, Memray, and Causal-TS."""

from __future__ import annotations

import pytest

from stabilize import (
    BlazingQueue,
    MemoryLimitExceededError,
    MemoryProfiler,
    MessageStatus,
    RoutingMode,
    State,
    assert_memory_limit,
    compile_causal_dag,
    discover_causal_graph,
    generate_quant_causal_dataset,
    profile_stabilize,
)


def test_blazingmq_priority_failover_dedup_poison_and_dag_metrics() -> None:
    state = State()
    queue = BlazingQueue(
        "bmq://quant/test",
        mode=RoutingMode.PRIORITY,
        max_delivery_attempts=2,
        high_watermark=3,
        low_watermark=1,
    )
    obs = state.observe(queue.attach_state(state))
    queue.register_consumer("primary", app_id="risk", priority=100)
    queue.register_consumer("backup", app_id="risk", priority=50)

    # Deduplication suppresses repeated key
    first = queue.publish({"px": 100.0}, dedup_key="tick-1")
    dup = queue.publish({"px": 100.0}, dedup_key="tick-1")
    assert len(first) == 1
    assert dup == []

    # High-watermark backpressure triggers when depth reaches 3
    queue.publish({"px": 101.0})
    queue.publish({"px": 102.0}, poison=True)
    state.stabilize()
    assert obs.value().depth == 3
    assert obs.value().backpressure_active is True

    # Dispatch routes strictly to highest-priority consumer
    dispatched = queue.dispatch()
    assert len(dispatched) == 3
    assert all(m.delivered_to == "primary" for m in dispatched)

    # Failover when primary goes offline re-queues inflight messages to backup
    requeued = queue.set_consumer_online("primary", False)
    assert requeued == 3
    dispatched_backup = queue.dispatch()
    assert all(m.delivered_to == "backup" for m in dispatched_backup)

    # Poison message hits max_delivery_attempts (2) and quarantines cleanly
    res = queue.process_inflight()
    assert res["confirmed"] == 2
    assert res["quarantined"] == 1
    assert len(queue.dead_letters) == 1
    assert queue.dead_letters[0].status is MessageStatus.POISON_PILL

    state.stabilize()
    state.check_invariants()
    assert obs.value().confirmed == 2
    assert obs.value().poison_pills == 1
    assert obs.value().backpressure_active is False


def test_blazingmq_fanout_and_broadcast_modes() -> None:
    # FANOUT delivers independent copies per app_id
    fan = BlazingQueue("bmq://quant/fanout", mode=RoutingMode.FANOUT)
    fan.register_consumer("risk-1", app_id="risk", priority=10)
    fan.register_consumer("audit-1", app_id="audit", priority=10)
    created = fan.publish({"event": "fill"})
    assert len(created) == 2
    dispatched = fan.dispatch()
    assert len(dispatched) == 2
    assert {m.delivered_to for m in dispatched} == {"risk-1", "audit-1"}
    res = fan.process_inflight()
    assert res["confirmed"] == 2

    # BROADCAST delivers immediately without retention
    bcast = BlazingQueue("bmq://quant/bcast", mode=RoutingMode.BROADCAST)
    bcast.register_consumer("ui-1", app_id="ui", online=True)
    bcast.register_consumer("ui-2", app_id="ui", online=True)
    bcast.register_consumer("ui-off", app_id="ui", online=False)
    bcast.publish({"banner": "market-open"})
    assert bcast.depth() == 0
    assert bcast.metrics().confirmed == 2


def test_memray_profiler_and_assert_memory_limit() -> None:
    state = State()
    x = state.var(10.0, label="x")
    y = x.watch().map(lambda v: v * 3.0 + 1.0, label="y")
    obs = state.observe(y)

    report = profile_stabilize(state, label="basic_stab", budget_bytes=2 * 1024 * 1024)
    assert obs.value() == 31.0
    assert report.budget_passed is True
    assert report.peak_bytes >= 0
    assert "MEMRAY REPORT [basic_stab]" in report.format_summary()

    # Budget assertion succeeds on small allocation
    val, rep_ok = assert_memory_limit(
        512 * 1024,
        lambda: sum(range(200)),
        label="tiny_sum",
    )
    assert val == sum(range(200))
    assert rep_ok.budget_passed is True

    # Budget assertion raises MemoryLimitExceededError on large allocation
    sink: list[bytes] = []
    with pytest.raises(MemoryLimitExceededError) as exc_info:
        assert_memory_limit(
            8 * 1024,
            lambda: sink.append(bytes(64 * 1024)),
            label="over_budget",
        )
    assert "Memory budget exceeded" in str(exc_info.value)
    assert exc_info.value.report.budget_passed is False

    # Direct MemoryProfiler detects intentional retained bytes as leak signal
    retained: list[bytes] = []
    with MemoryProfiler(
        label="leak_check",
        leak_threshold_bytes=16 * 1024,
    ) as prof:
        retained.append(bytes(48 * 1024))
    assert prof.report is not None
    assert prof.report.leak_suspected is True
    assert prof.report.net_retained_bytes >= 32 * 1024


def test_causal_ts_discovery_cdnots_deconfounding_and_live_dag() -> None:
    dataset = generate_quant_causal_dataset(n_samples=140, trend_strength=0.10, seed=42)

    graph_cdnots = discover_causal_graph(
        dataset,
        max_lag=2,
        alpha=0.02,
        include_time_index=True,
    )
    edge_pairs = {(e.source, e.target) for e in graph_cdnots.edges}

    # True causal chain must be recovered: EFFR_SHOCK -> VIX -> BTC_RET -> ETH_RET
    assert ("EFFR_SHOCK", "VIX") in edge_pairs
    assert ("VIX", "BTC_RET") in edge_pairs
    assert ("BTC_RET", "ETH_RET") in edge_pairs

    # Shared-trend confounder GOLD_DRIFT must NOT causally predict BTC_RET or ETH_RET under CDNOTS
    assert ("GOLD_DRIFT", "BTC_RET") not in edge_pairs
    assert ("GOLD_DRIFT", "ETH_RET") not in edge_pairs
    assert graph_cdnots.spurious_suppressed >= 1

    # Naive discovery without time-index conditioning picks up spurious drift links
    graph_naive = discover_causal_graph(
        dataset,
        max_lag=2,
        alpha=0.02,
        include_time_index=False,
    )
    assert len(graph_naive.edges) > len(graph_cdnots.edges)

    # Compile discovered causal graph into a live stabilize.State DAG
    state = State()
    inputs = {name: state.var(0.0, label=f"in:{name}") for name in graph_cdnots.variables}
    preds = compile_causal_dag(state, graph_cdnots, inputs)
    obs_vix = state.observe(preds["VIX"])
    obs_gold = state.observe(preds["GOLD_DRIFT"])
    state.stabilize()
    assert obs_vix.value() == 0.0

    # Injecting an EFFR shock propagates directly to VIX prediction, not GOLD_DRIFT
    inputs["EFFR_SHOCK"].set(2.0)
    state.stabilize()
    state.check_invariants()
    assert obs_vix.value() > 0.5
    assert obs_gold.value() == 0.0
