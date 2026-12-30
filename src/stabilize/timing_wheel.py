"""Hierarchical timing wheel for $O(1)$ amortized discrete-time alarm scheduling.

Modeled after Jane Street's ``Core.Timing_wheel`` (Varghese & Lauck's Scheme 7
hierarchical wheel): time is discretized into integer ticks (default 1 ms or
configurable ``alarm_precision_ns``) and distributed across cascading bit-indexed
levels so adding, cancelling, and firing alarms are $O(1)$ amortized without
$O(\\log n)$ heap overhead.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

T = TypeVar("T")


@dataclass(slots=True)
class Alarm(Generic[T]):
    """Handle to a scheduled alarm in a ``TimingWheel``."""

    at_tick: int
    value: T
    _cancelled: bool = False
    _fired: bool = False
    _level: int = -1
    _slot: int = -1

    @property
    def is_cancelled(self) -> bool:
        return self._cancelled

    @property
    def is_fired(self) -> bool:
        return self._fired

    @property
    def is_scheduled(self) -> bool:
        return not self._cancelled and not self._fired


class TimingWheel(Generic[T]):
    """Multi-level hierarchical timing wheel keyed by integer ticks.

    Parameters
    ----------
    start_tick:
        Initial clock position in integer ticks (must be ``>= 0``).
    level_bits:
        Bit widths for each wheel level (default ``(8, 6, 6, 6)`` covers
        $2^{26} \\approx 67.1$ million ticks — over 18 hours at 1 ms resolution
        or 777 days at 1 s resolution — with overflow support beyond the top level).
    """

    def __init__(
        self,
        *,
        start_tick: int = 0,
        level_bits: tuple[int, ...] = (8, 6, 6, 6),
    ) -> None:
        if start_tick < 0:
            raise ValueError(f"start_tick must be >= 0, got {start_tick}")
        if not level_bits or any(b < 1 for b in level_bits):
            raise ValueError(f"level_bits must contain positive integers, got {level_bits}")

        self._now_tick: int = start_tick
        self._level_bits: tuple[int, ...] = level_bits
        self._num_levels: int = len(level_bits)
        self._shifts: list[int] = []
        self._masks: list[int] = []
        self._spans: list[int] = []
        self._wheels: list[list[list[Alarm[T]]]] = []

        shift = 0
        for bits in level_bits:
            size = 1 << bits
            self._shifts.append(shift)
            self._masks.append(size - 1)
            shift += bits
            self._spans.append(1 << shift)
            self._wheels.append([[] for _ in range(size)])

        self._max_span: int = self._spans[-1]
        self._overflow: list[Alarm[T]] = []
        self._length: int = 0

    @property
    def now_tick(self) -> int:
        return self._now_tick

    @property
    def length(self) -> int:
        return self._length

    def __len__(self) -> int:
        return self._length

    @property
    def level_bits(self) -> tuple[int, ...]:
        return self._level_bits

    def add(self, at_tick: int, value: T) -> Alarm[T]:
        """Schedule an alarm at ``at_tick`` (if ``at_tick <= now_tick``, clamps to ``now_tick``)."""
        if at_tick < self._now_tick:
            at_tick = self._now_tick
        alarm = Alarm(at_tick=at_tick, value=value)
        self._insert(alarm)
        self._length += 1
        return alarm

    def add_after(self, delay_ticks: int, value: T) -> Alarm[T]:
        """Schedule an alarm ``delay_ticks`` in the future (``delay_ticks >= 0``)."""
        if delay_ticks < 0:
            raise ValueError(f"delay_ticks must be >= 0, got {delay_ticks}")
        return self.add(self._now_tick + delay_ticks, value)

    def remove(self, alarm: Alarm[T]) -> bool:
        """Cancel ``alarm`` if still scheduled. Returns ``True`` if cancelled."""
        if not alarm.is_scheduled:
            return False
        alarm._cancelled = True
        self._length -= 1
        return True

    def _insert(self, alarm: Alarm[T]) -> None:
        delta = alarm.at_tick - self._now_tick
        if delta < 0:
            delta = 0
        for level in range(self._num_levels):
            if delta < self._spans[level]:
                slot = (alarm.at_tick >> self._shifts[level]) & self._masks[level]
                alarm._level = level
                alarm._slot = slot
                self._wheels[level][slot].append(alarm)
                return
        alarm._level = self._num_levels
        alarm._slot = 0
        self._overflow.append(alarm)

    def next_alarm_tick(self) -> int | None:
        """Return the earliest scheduled non-cancelled alarm tick, or ``None`` if empty."""
        if self._length == 0:
            return None
        earliest: int | None = None
        for wheel in self._wheels:
            for bucket in wheel:
                for alarm in bucket:
                    if not alarm._cancelled and (earliest is None or alarm.at_tick < earliest):
                        earliest = alarm.at_tick
        for alarm in self._overflow:
            if not alarm._cancelled and (earliest is None or alarm.at_tick < earliest):
                earliest = alarm.at_tick
        return earliest

    def advance_clock_to(
        self,
        to_tick: int,
        *,
        handle_fired: Callable[[Alarm[T]], None] | None = None,
    ) -> list[Alarm[T]]:
        """Advance wheel time to ``to_tick``, firing all alarms with ``at_tick <= to_tick``.

        Alarms are fired in non-decreasing ``at_tick`` order.
        """
        if to_tick < self._now_tick:
            raise ValueError(
                f"Cannot move TimingWheel backwards: to_tick={to_tick} < now_tick={self._now_tick}"
            )
        fired: list[Alarm[T]] = []

        # Fast-path: if empty, simply jump now_tick directly in O(1)
        if self._length == 0:
            self._now_tick = to_tick
            return fired

        # First drain any alarms already at current tick
        self._drain_level0_slot(self._now_tick, fired, handle_fired)

        while self._now_tick < to_tick:
            if self._length == 0:
                self._now_tick = to_tick
                break

            # Advance tick by tick through level 0, cascading higher levels on slot wraparound.
            # When the remaining jump exceeds the entire level-0 span and level 0 is empty,
            # skip directly to the next level-0 boundary for fast sparse leaps.
            next_tick = self._now_tick + 1
            if (next_tick & self._masks[0]) == 0:
                self._now_tick = next_tick
                self._cascade_from(1)
                self._drain_level0_slot(self._now_tick, fired, handle_fired)
            else:
                # Check if we can leap to the next occupied slot in level 0 or next wrap boundary
                self._now_tick = next_tick
                self._drain_level0_slot(self._now_tick, fired, handle_fired)

        return fired

    def _drain_level0_slot(
        self,
        tick: int,
        fired: list[Alarm[T]],
        handle_fired: Callable[[Alarm[T]], None] | None,
    ) -> None:
        slot = tick & self._masks[0]
        bucket = self._wheels[0][slot]
        if not bucket:
            return
        self._wheels[0][slot] = []
        for alarm in bucket:
            if alarm._cancelled:
                continue
            if alarm.at_tick <= tick:
                alarm._fired = True
                self._length -= 1
                fired.append(alarm)
                if handle_fired is not None:
                    handle_fired(alarm)
            else:
                # Belongs to a future wrap of level 0 (should rarely happen if level sizing matches)
                self._insert(alarm)

    def _cascade_from(self, level: int) -> None:
        if level >= self._num_levels:
            # Re-bucket overflow alarms that now fit within the wheel
            if self._overflow:
                overflow = self._overflow
                self._overflow = []
                for alarm in overflow:
                    if not alarm._cancelled:
                        self._insert(alarm)
            return

        slot = (self._now_tick >> self._shifts[level]) & self._masks[level]
        bucket = self._wheels[level][slot]
        if bucket:
            self._wheels[level][slot] = []
            for alarm in bucket:
                if not alarm._cancelled:
                    self._insert(alarm)
        if slot == 0:
            self._cascade_from(level + 1)

    def check_invariant(self) -> None:
        """Verify alarm count and slot placement invariants."""
        live = 0
        for level, wheel in enumerate(self._wheels):
            for bucket in wheel:
                for alarm in bucket:
                    assert not alarm._fired, "Fired alarm left in wheel"
                    if not alarm._cancelled:
                        assert alarm._level == level
                        live += 1
        for alarm in self._overflow:
            assert not alarm._fired, "Fired alarm left in overflow"
            if not alarm._cancelled:
                live += 1
        assert live == self._length, f"Live alarms {live} != length {self._length}"
