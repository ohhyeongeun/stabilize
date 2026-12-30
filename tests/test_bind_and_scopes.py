"""Tests for dynamic ``bind``, lexical scopes, phantom-recompute prevention, and height repair."""

from __future__ import annotations

import pytest

from stabilize import CycleError, Incr, ObserverError, State, Update, UpdateKind


def test_bind_prevents_phantom_recomputation_on_simultaneous_change() -> None:
    """Classic Jane Street Incremental invariant test:

    When ``denom`` drops to 0 AND ``safe_mode`` flips to False in the SAME
    stabilization cycle, the old ``1 / denom`` node created inside ``bind`` MUST
    be invalidated BEFORE it can recompute and raise ZeroDivisionError!
    """
    s = State()
    denom = s.var(2.0, label="denom")
    use_inv = s.var(True, label="use_inv")

    def _compute(flag: bool) -> Incr[float]:
        if not flag:
            return s.const(0.0, label="fallback")
        # Created inside bind scope -> height strictly > bind.lhs_change.height!
        return denom.watch().map(lambda d: 1.0 / d, label="inv_denom")

    result = s.bind(use_inv.watch(), _compute, label="safe_div")
    obs = s.observe(result)

    s.stabilize()
    assert obs.value() == 0.5
    s.check_invariants()

    # Simultaneously set denom=0 and disable inverse branch
    denom.set(0.0)
    use_inv.set(False)
    s.stabilize()
    assert obs.value() == 0.0
    assert s.stats.num_nodes_invalidated >= 1
    s.check_invariants()


def test_nested_bind_and_dynamic_height_adjustment() -> None:
    """Dynamic bind returning a deep pre-existing outer chain triggers AdjustHeightsHeap."""
    s = State()
    mode = s.var(0, label="mode")
    x = s.var(1, label="x")

    # Build a deep chain of height 8 outside the bind
    deep: Incr[int] = x.watch()
    for i in range(8):
        deep = deep.map(lambda v: v + 1, label=f"deep_{i}")

    def _outer(m: int) -> Incr[int]:
        if m == 0:
            return x.watch().map(lambda v: v * 2, label="shallow")
        if m == 1:
            return deep
        # Nested bind returning deep chain
        return s.bind(
            x.watch(),
            lambda v: deep.map(lambda d: d + v, label="nested_rhs"),
            label="inner_bind",
        )

    bound = s.bind(mode.watch(), _outer, label="outer_bind")
    final = bound.map(lambda v: v * 10, label="final")
    obs = s.observe(final)

    s.stabilize()
    assert obs.value() == 20
    s.check_invariants()

    # Switch to deep outer node (height 8 > initial bind height)
    mode.set(1)
    s.stabilize()
    assert obs.value() == 90
    assert s.stats.num_height_adjustments >= 1
    s.check_invariants()

    # Switch to nested bind
    mode.set(2)
    x.set(5)
    s.stabilize()
    assert obs.value() == ((5 + 8) + 5) * 10
    s.check_invariants()

    # Switch back to mode 0 -> invalidates inner bind and all nested RHS nodes cleanly
    mode.set(0)
    x.set(3)
    s.stabilize()
    assert obs.value() == 60
    s.check_invariants()


def test_bind_preserves_shared_external_subgraph() -> None:
    """Switching bind RHS while reusing a shared outer node avoids tearing it down."""
    s = State()
    choice = s.var("a")
    base = s.var(10)
    shared_evals = 0

    def _expensive(v: int) -> int:
        nonlocal shared_evals
        shared_evals += 1
        return v * v

    shared = base.watch().map(_expensive, label="shared")

    out = s.bind(
        choice.watch(),
        lambda c: shared.map(lambda v: v + 1) if c == "a" else shared.map(lambda v: v + 2),
    )
    obs = s.observe(out)
    s.stabilize()
    assert obs.value() == 101
    assert shared_evals == 1

    # Switching branch keeps `shared` necessary throughout -> ZERO recompute of `shared`!
    choice.set("b")
    s.stabilize()
    assert obs.value() == 102
    assert shared_evals == 1
    s.check_invariants()


def test_observer_on_invalidated_bind_node() -> None:
    s = State()
    flag = s.var(True)
    x = s.var(10)
    leaked: list[Incr[int]] = []

    def _make(f: bool) -> Incr[int]:
        node = x.watch().map(lambda v: v + (1 if f else 2))
        leaked.append(node)
        return node

    out = s.bind(flag.watch(), _make)
    obs_main = s.observe(out)
    s.stabilize()
    assert obs_main.value() == 11

    obs_leaked = s.observe(leaked[0])
    events: list[Update[int]] = []
    obs_leaked.on_update(events.append)
    s.stabilize()
    assert obs_leaked.value() == 11

    # Flip flag -> leaked[0] is invalidated -> obs_leaked receives INVALIDATED
    flag.set(False)
    s.stabilize()
    assert obs_main.value() == 12
    assert obs_leaked.is_invalidated
    assert events[-1].kind is UpdateKind.INVALIDATED
    with pytest.raises(ObserverError):
        obs_leaked.value()
    s.check_invariants()


def test_cycle_detection_in_dynamic_bind() -> None:
    s = State()
    trigger = s.var(False)
    holder: list[Incr[int]] = []

    def _cyclic(flag: bool) -> Incr[int]:
        if not flag:
            return s.const(1)
        return holder[0]  # Direct self-cycle!

    b = s.bind(trigger.watch(), _cyclic, label="cyclic_bind")
    holder.append(b)
    s.observe(b)
    s.stabilize()

    trigger.set(True)
    with pytest.raises(CycleError):
        s.stabilize()
