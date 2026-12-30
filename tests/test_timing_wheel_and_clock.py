"""Tests for hierarchical ``TimingWheel`` and incremental virtual ``Clock``."""

from __future__ import annotations

import random

import pytest

from stabilize import BeforeOrAfter, Clock, State, TimingWheel


def test_timing_wheel_multi_level_cascade_and_cancel() -> None:
    wheel: TimingWheel[str] = TimingWheel(start_tick=0, level_bits=(4, 4, 4))
    a1 = wheel.add(5, "early")
    a2 = wheel.add(20, "level1_a")
    a3 = wheel.add(300, "level2")
    a4 = wheel.add(5000, "overflow")
    a_cancel = wheel.add(20, "cancelled")

    assert len(wheel) == 5
    assert wheel.remove(a_cancel) is True
    assert wheel.remove(a_cancel) is False
    assert len(wheel) == 4
    wheel.check_invariant()

    fired_vals: list[tuple[int, str]] = []
    wheel.advance_clock_to(10, handle_fired=lambda a: fired_vals.append((a.at_tick, a.value)))
    assert fired_vals == [(5, "early")]
    assert a1.is_fired
    assert len(wheel) == 3
    wheel.check_invariant()

    wheel.advance_clock_to(6000, handle_fired=lambda a: fired_vals.append((a.at_tick, a.value)))
    assert fired_vals == [
        (5, "early"),
        (20, "level1_a"),
        (300, "level2"),
        (5000, "overflow"),
    ]
    assert a2.is_fired and a3.is_fired and a4.is_fired
    assert len(wheel) == 0
    wheel.check_invariant()

    with pytest.raises(ValueError):
        wheel.advance_clock_to(100)


def test_timing_wheel_randomized_firing_order() -> None:
    rng = random.Random(777)
    wheel: TimingWheel[int] = TimingWheel(start_tick=0, level_bits=(5, 4, 4))
    expected: list[tuple[int, int]] = []
    alarms = []

    for i in range(400):
        tick = rng.randint(0, 2000)
        alarm = wheel.add(tick, i)
        alarms.append((tick, i, alarm))

    # Randomly cancel ~25% of alarms
    for tick, i, alarm in alarms:
        if rng.random() < 0.25:
            wheel.remove(alarm)
        else:
            expected.append((tick, i))
    wheel.check_invariant()

    fired: list[tuple[int, int]] = []
    cur = 0
    while cur < 2200:
        cur += rng.randint(1, 200)
        wheel.advance_clock_to(cur, handle_fired=lambda a: fired.append((a.at_tick, a.value)))
        wheel.check_invariant()

    assert len(fired) == len(expected)
    # Ticks must be strictly non-decreasing
    assert [t for t, _ in fired] == sorted(t for t, _ in expected)
    assert set(fired) == set(expected)


def test_clock_at_after_intervals_step_function_and_snapshot() -> None:
    s = State()
    clock = Clock(s, start=0.0, tick_duration=0.01)

    gate = clock.at(1.0)
    after_half = clock.after(0.5)
    ticks = clock.at_intervals(0.25, max_ticks=4)
    regime = clock.step_function(
        "PRE_OPEN",
        [(0.5, "OPEN"), (1.0, "MIDDAY"), (2.0, "CLOSE")],
    )
    price = s.var(100.0)
    snap_evals = 0

    def _read_price(p: float) -> float:
        nonlocal snap_evals
        snap_evals += 1
        return p * 1.0

    snap = clock.snapshot(price.watch().map(_read_price), at=1.0)

    o_gate = s.observe(gate)
    o_after = s.observe(after_half)
    o_ticks = s.observe(ticks)
    o_regime = s.observe(regime)
    o_snap = s.observe(snap)

    s.stabilize()
    assert o_gate.value() is BeforeOrAfter.BEFORE
    assert o_after.value() is BeforeOrAfter.BEFORE
    assert o_ticks.value() == 0
    assert o_regime.value() == "PRE_OPEN"
    assert o_snap.value() is None
    # Before snapshot time, price.map wasn't even necessary!
    assert snap_evals == 0

    price.set(105.0)
    clock.advance_clock_to(0.5)
    s.stabilize()
    assert o_after.value() is BeforeOrAfter.AFTER
    assert o_gate.value() is BeforeOrAfter.BEFORE
    assert o_ticks.value() == 2
    assert o_regime.value() == "OPEN"
    assert o_snap.value() is None
    assert snap_evals == 0

    # At t=1.0 snapshot captures 105.0 once and freezes permanently
    clock.advance_clock_to(1.0)
    s.stabilize()
    assert o_gate.value() is BeforeOrAfter.AFTER
    assert o_ticks.value() == 4
    assert o_regime.value() == "MIDDAY"
    assert o_snap.value() == 105.0
    assert snap_evals == 1

    # Subsequent price mutations do NOT re-evaluate snapshot or change captured value
    price.set(999.0)
    clock.advance_clock_to(2.5)
    s.stabilize()
    assert o_regime.value() == "CLOSE"
    assert o_ticks.value() == 4  # respected max_ticks=4
    assert o_snap.value() == 105.0
    assert snap_evals == 1
    s.check_invariants()
