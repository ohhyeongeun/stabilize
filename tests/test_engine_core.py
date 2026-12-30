"""Core tests for State, Var, Incr, Observer, Cutoff, Freeze, If, and UnorderedArrayFold."""

from __future__ import annotations

import math

import pytest

from stabilize import (
    Cutoff,
    HeightExceededError,
    ObserverError,
    StabilizationError,
    StabilizationInProgressError,
    State,
    Update,
    UpdateKind,
)


def test_glitch_freedom_on_deep_diamond() -> None:
    """Every node in a multi-level diamond recomputes AT MOST ONCE per stabilization."""
    s = State()
    x = s.var(1, label="x")
    eval_log: list[tuple[str, int]] = []

    def _track(name: str, val: int) -> int:
        eval_log.append((name, val))
        return val

    a = x.watch().map(lambda v: _track("a", v + 1))
    b = x.watch().map(lambda v: _track("b", v * 10))
    # Asymmetric depths: left path has height 4, right path has height 2
    a2 = a.map(lambda v: _track("a2", v * 2))
    a3 = a2.map(lambda v: _track("a3", v + 3))
    join = s.map2(a3, b, lambda l_val, r_val: _track("join", l_val + r_val))

    obs = s.observe(join)
    s.stabilize()
    s.check_invariants()
    assert obs.value() == ((1 + 1) * 2 + 3) + 10
    assert [n for n, _ in eval_log].count("join") == 1

    eval_log.clear()
    x.set(5)
    s.stabilize()
    s.check_invariants()
    assert obs.value() == ((5 + 1) * 2 + 3) + 50
    # Strict glitch-freedom: join must run ONCE, AFTER both a3 and b!
    names = [n for n, _ in eval_log]
    assert names.count("join") == 1
    assert names.index("a3") < names.index("join")
    assert names.index("b") < names.index("join")


def test_var_coalescing_and_deferred_set_during_stabilization() -> None:
    s = State()
    x = s.var(1)
    y = s.var(10)
    total = x.watch() + y.watch()
    obs = s.observe(total)

    updates: list[Update[int]] = []

    def _on_upd(ev: Update[int]) -> None:
        updates.append(ev)
        if ev.kind is UpdateKind.CHANGED and ev.new_value == 20:
            # Queue a variable change during stabilization -> takes effect NEXT cycle
            y.set(100)

    obs.on_update(_on_upd)
    s.stabilize()
    assert obs.value() == 11
    assert updates == [Update(kind=UpdateKind.INITIALIZED, new_value=11)]

    # Coalesce multiple sets before stabilize
    x.set(5)
    x.set(10)
    assert x.value == 10
    s.stabilize()
    assert obs.value() == 20
    # Deferred y.set(100) must NOT corrupt current cycle's value, takes effect next cycle
    assert y.value == 100
    assert y.stabilized_value == 10

    s.stabilize()
    assert obs.value() == 110
    s.check_invariants()


def test_reentrant_stabilize_raises() -> None:
    s = State()
    x = s.var(1)

    def _reenter(v: int) -> int:
        s.stabilize()
        return v

    node = x.watch().map(_reenter)
    s.observe(node)
    with pytest.raises(StabilizationInProgressError):
        s.stabilize()


def test_necessity_and_observer_lifecycle() -> None:
    s = State()
    calls = 0
    x = s.var(1)

    def _expensive(v: int) -> int:
        nonlocal calls
        calls += 1
        return v * 2

    y = x.watch().map(_expensive)

    # Unobserved graph does ZERO work
    s.stabilize()
    x.set(2)
    s.stabilize()
    assert calls == 0
    assert y.is_necessary is False
    s.check_invariants()

    with s.observe(y) as obs:
        with pytest.raises(ObserverError):
            obs.value()
        s.stabilize()
        assert obs.value() == 4
        assert calls == 1
        assert bool(y.is_necessary) is True
        s.check_invariants()

    # After context exit, observer is disposed and subgraph becomes unnecessary
    assert bool(y.is_necessary) is False
    x.set(3)
    s.stabilize()
    assert calls == 1
    s.check_invariants()

    # Re-observing picks up the latest Var value cleanly
    obs2 = s.observe(y)
    s.stabilize()
    assert obs2.value() == 6
    assert calls == 2
    obs2.disallow_future_use()
    with pytest.raises(ObserverError):
        obs2.value()
    s.check_invariants()


def test_cutoff_policies() -> None:
    s = State()
    x = s.var(100.0, cutoff=Cutoff.abs_tol(0.5))
    downstream_runs = 0

    def _calc(v: float) -> float:
        nonlocal downstream_runs
        downstream_runs += 1
        return v * 2.0

    y = x.watch().map(_calc)
    obs = s.observe(y)
    s.stabilize()
    assert obs.value() == 200.0
    assert downstream_runs == 1

    # Small perturbation within abs_tol(0.5) -> pruned!
    x.set(100.4)
    s.stabilize()
    assert obs.value() == 200.0
    assert downstream_runs == 1

    # Material move -> propagates!
    x.set(101.0)
    s.stabilize()
    assert obs.value() == 202.0
    assert downstream_runs == 2

    # NaN-safe equal cutoff & rel_tol & always & never & key
    assert Cutoff.equal().should_cutoff(float("nan"), float("nan"))
    assert Cutoff.abs_tol(0.1).should_cutoff(float("nan"), float("nan"))
    assert not Cutoff.abs_tol(0.1).should_cutoff(float("nan"), 1.0)
    assert Cutoff.rel_tol(1e-2).should_cutoff(100.0, 100.5)
    assert not Cutoff.rel_tol(1e-2).should_cutoff(100.0, 105.0)
    assert Cutoff.always().should_cutoff(1, 999)
    assert not Cutoff.never().should_cutoff(1, 1)
    key_cutoff: Cutoff[tuple[str, int]] = Cutoff.key(lambda t: t[0])
    assert key_cutoff.should_cutoff(("a", 1), ("a", 2))
    s.check_invariants()


def test_freeze_detaches_upstream() -> None:
    s = State()
    x = s.var(1)
    f = s.freeze(x.watch(), when=lambda v: v >= 10)
    obs = s.observe(f)

    s.stabilize()
    assert obs.value() == 1
    assert x.watch().is_necessary

    x.set(5)
    s.stabilize()
    assert obs.value() == 5
    assert x.watch().is_necessary

    # Trigger freeze at 12 -> detaches x permanently!
    x.set(12)
    s.stabilize()
    assert obs.value() == 12
    assert not x.watch().is_necessary

    x.set(999)
    s.stabilize()
    assert obs.value() == 12
    s.check_invariants()


def test_if_only_activates_selected_branch() -> None:
    s = State()
    cond = s.var(True)
    a = s.var(10)
    b = s.var(20)
    a_evals = 0
    b_evals = 0

    def _fa(v: int) -> int:
        nonlocal a_evals
        a_evals += 1
        return v + 1

    def _fb(v: int) -> int:
        nonlocal b_evals
        b_evals += 1
        return v + 100

    res = s.if_(cond.watch(), a.watch().map(_fa), b.watch().map(_fb))
    obs = s.observe(res)
    s.stabilize()
    assert obs.value() == 11
    assert a_evals == 1
    assert b_evals == 0

    # Mutating inactive branch does ZERO work
    b.set(30)
    s.stabilize()
    assert obs.value() == 11
    assert b_evals == 0

    # Flip condition -> b becomes active, a becomes unnecessary
    cond.set(False)
    s.stabilize()
    assert obs.value() == 130
    assert b_evals == 1

    a.set(999)
    s.stabilize()
    assert a_evals == 1
    s.check_invariants()


def test_unordered_array_fold_o1_and_drift_reset() -> None:
    s = State()
    items = [s.var(float(i)) for i in range(50)]
    add_calls = 0
    rem_calls = 0

    def _add(acc: float, v: float) -> float:
        nonlocal add_calls
        add_calls += 1
        return acc + v

    def _rem(acc: float, v: float) -> float:
        nonlocal rem_calls
        rem_calls += 1
        return acc - v

    total = s.unordered_array_fold(
        [v.watch() for v in items],
        init=0.0,
        add=_add,
        remove=_rem,
        full_compute_every_n_changes=5,
    )
    obs = s.observe(total)
    s.stabilize()
    assert math.isclose(obs.value(), sum(range(50)))
    assert add_calls == 50
    assert rem_calls == 0

    # Single child mutation performs O(1) work (1 remove + 1 add)!
    add_calls = 0
    rem_calls = 0
    items[7].set(107.0)
    s.stabilize()
    assert math.isclose(obs.value(), sum(range(50)) + 100.0)
    assert add_calls == 1
    assert rem_calls == 1

    # Duplicate child in fold updates both slots accurately
    dup_v = s.var(3)
    dup_fold = s.unordered_array_fold(
        [dup_v.watch(), dup_v.watch()],
        init=0,
        add=lambda a, b: a + b,
        remove=lambda a, b: a - b,
    )
    dup_obs = s.observe(dup_fold)
    s.stabilize()
    assert dup_obs.value() == 6
    dup_v.set(10)
    s.stabilize()
    assert dup_obs.value() == 20
    s.check_invariants()


def test_operators_none_values_and_errors() -> None:
    s = State()
    s2 = State()
    a = s.var(10)
    b = s.var(4)
    expr = abs(-(a.watch() * 2 + b.watch() - 6) / 2)
    obs = s.observe(expr)
    s.stabilize()
    assert obs.value() == 9.0

    # Nodes can legitimately hold None as a value
    opt: State = State()
    n_var = opt.var(None)
    n_obs = opt.observe(n_var.watch())
    opt.stabilize()
    assert n_obs.value() is None

    # Cross-state mixing raises StabilizationError
    with pytest.raises(StabilizationError):
        s.map2(a.watch(), s2.var(1).watch(), lambda x, y: x + y)

    # max_height_allowed enforcement
    tiny = State(max_height_allowed=2)
    v = tiny.var(0)
    chain = v.watch().map(lambda x: x + 1).map(lambda x: x + 1).map(lambda x: x + 1)
    with pytest.raises(HeightExceededError):
        tiny.observe(chain)
