"""Deterministic incremental virtual Clock backed by a hierarchical ``TimingWheel``.

Modeled after Jane Street's ``Incremental.Clock``: time-dependent nodes
(``at``, ``after``, ``at_intervals``, ``step_function``, ``snapshot``) update
in $O(1)$ amortized when ``advance_clock_to`` or ``advance_clock_by`` is called,
without polling or waking unrelated nodes.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from enum import Enum
from typing import TypeVar

from stabilize.cutoff import Cutoff
from stabilize.engine import Incr, State, Var
from stabilize.timing_wheel import Alarm, TimingWheel

T = TypeVar("T")


class BeforeOrAfter(Enum):
    """Result of ``Clock.at(t)`` / ``Clock.after(dt)``."""

    BEFORE = "before"
    AFTER = "after"


class Clock:
    """Discrete-time incremental clock integrated with an engine ``State``.

    Time is measured in floating-point seconds (or abstract units) quantized
    to integer ticks of size ``tick_duration`` (default ``0.001`` = 1 ms).
    """

    def __init__(
        self,
        state: State,
        *,
        start: float = 0.0,
        tick_duration: float = 0.001,
        level_bits: tuple[int, ...] = (8, 6, 6, 6),
    ) -> None:
        if tick_duration <= 0:
            raise ValueError(f"tick_duration must be positive, got {tick_duration}")
        self._state: State = state
        self._start: float = start
        self._now: float = start
        self._tick_duration: float = tick_duration
        self._wheel: TimingWheel[Callable[[], None]] = TimingWheel(
            start_tick=0,
            level_bits=level_bits,
        )
        self._now_var: Var[float] = state.var(
            start, cutoff=Cutoff.equal(), label="clock:now"
        )

    @property
    def state(self) -> State:
        return self._state

    @property
    def now(self) -> float:
        return self._now

    @property
    def tick_duration(self) -> float:
        return self._tick_duration

    @property
    def wheel(self) -> TimingWheel[Callable[[], None]]:
        return self._wheel

    def watch_now(self) -> Incr[float]:
        """Incremental node reflecting the current clock time."""
        return self._now_var.watch()

    def _time_to_tick(self, t: float) -> int:
        if t <= self._start:
            return 0
        return round((t - self._start) / self._tick_duration)

    def advance_clock_to(self, to: float) -> int:
        """Advance virtual time to ``to`` and trigger all due alarms.

        Returns the number of alarms fired. Call ``state.stabilize()`` afterward
        to propagate triggered updates through the incremental DAG.
        """
        if to < self._now:
            raise ValueError(f"Cannot move Clock backwards: to={to} < now={self._now}")
        self._now = to
        self._now_var.set(to)
        target_tick = self._time_to_tick(to)
        fired = self._wheel.advance_clock_to(
            target_tick,
            handle_fired=lambda alarm: alarm.value(),
        )
        return len(fired)

    def advance_clock_by(self, dt: float) -> int:
        """Advance virtual time forward by ``dt`` units."""
        if dt < 0:
            raise ValueError(f"dt must be non-negative, got {dt}")
        return self.advance_clock_to(self._now + dt)

    def at(self, t: float, *, label: str = "") -> Incr[BeforeOrAfter]:
        """Return an incremental node that is ``BEFORE`` until ``now >= t``, then ``AFTER``."""
        if t <= self._now:
            return self._state.const(BeforeOrAfter.AFTER, label=label or f"at({t:g})")
        var = self._state.var(
            BeforeOrAfter.BEFORE,
            cutoff=Cutoff.identity(),
            label=label or f"at({t:g})",
        )
        self._wheel.add(self._time_to_tick(t), lambda: var.set(BeforeOrAfter.AFTER))
        return var.watch()

    def after(self, dt: float, *, label: str = "") -> Incr[BeforeOrAfter]:
        """Return an incremental node that transitions to ``AFTER`` once ``dt`` elapses."""
        if dt < 0:
            raise ValueError(f"dt must be non-negative, got {dt}")
        return self.at(self._now + dt, label=label or f"after({dt:g})")

    def at_intervals(
        self,
        interval: float,
        *,
        max_ticks: int | None = None,
        label: str = "",
    ) -> Incr[int]:
        """Incremental tick counter incrementing by 1 every ``interval`` time units."""
        if interval <= 0:
            raise ValueError(f"interval must be positive, got {interval}")
        interval_ticks = max(1, round(interval / self._tick_duration))
        var = self._state.var(0, cutoff=Cutoff.equal(), label=label or f"every({interval:g})")
        count = 0
        next_tick = self._wheel.now_tick + interval_ticks

        def _on_tick() -> None:
            nonlocal count, next_tick
            count += 1
            var.set(count)
            if max_ticks is None or count < max_ticks:
                next_tick += interval_ticks
                self._wheel.add(next_tick, _on_tick)

        self._wheel.add(next_tick, _on_tick)
        return var.watch()

    def step_function(
        self,
        init: T,
        steps: Sequence[tuple[float, T]],
        *,
        cutoff: Cutoff[T] | None = None,
        label: str = "",
    ) -> Incr[T]:
        """Piecewise-constant time function transitioning through sorted ``(time, value)`` steps.

        Only a single alarm is scheduled in the timing wheel at any moment; as
        each transition fires, the next step is scheduled in $O(1)$.
        """
        ordered = sorted(steps, key=lambda pair: pair[0])
        current = init
        idx = 0
        while idx < len(ordered) and ordered[idx][0] <= self._now:
            current = ordered[idx][1]
            idx += 1

        var = self._state.var(current, cutoff=cutoff, label=label or "step_function")
        if idx >= len(ordered):
            return var.watch()

        def _schedule(i: int) -> None:
            t_i, val_i = ordered[i]

            def _fire() -> None:
                var.set(val_i)
                if i + 1 < len(ordered):
                    _schedule(i + 1)

            self._wheel.add(self._time_to_tick(t_i), _fire)

        _schedule(idx)
        return var.watch()

    def snapshot(
        self,
        node: Incr[T],
        *,
        at: float,
        label: str = "",
    ) -> Incr[T | None]:
        """Capture ``node``'s value once at time ``at`` (``None`` before ``at``).

        Before ``at``, ``node`` is not even necessary; once ``now >= at``, ``node``
        evaluates once, freezes permanently, and detaches from upstream updates.
        """
        if at <= self._now:
            return self._state.freeze(node, label=label or f"snapshot({at:g})").map(
                lambda v: v
            )
        gate = self.at(at, label=f"snapshot_gate({at:g})")

        def _branch(status: BeforeOrAfter) -> Incr[T | None]:
            if status is BeforeOrAfter.BEFORE:
                return self._state.const(None)
            return self._state.freeze(node, label=label or f"snapshot({at:g})").map(
                lambda v: v
            )

        return self._state.bind(gate, _branch, label=label or f"snapshot({at:g})")

    def schedule_callback(self, at: float, fn: Callable[[], None]) -> Alarm[Callable[[], None]]:
        """Schedule a low-level callback directly on the underlying timing wheel."""
        return self._wheel.add(self._time_to_tick(at), fn)


__all__ = ["BeforeOrAfter", "Clock"]
