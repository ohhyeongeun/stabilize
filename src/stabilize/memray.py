"""Memory profiling, leak detection & budget assertions inspired by Bloomberg's Memray.

Models key observability workflows from ``github.com/bloomberg/memray`` and
``github.com/bloomberg/pytest-memray`` in zero-dependency pure Python using the
standard library ``tracemalloc`` engine:

* **High-Watermark & Retained Delta Tracking**: captures exact peak memory
  (high-watermark) and post-GC net retained bytes (leak signal) across any
  code block or ``State.stabilize()`` cycle.
* **Allocation Size Histogram & Top Hotspots**: buckets allocations logarithmically
  and ranks top allocating ``file:line`` call sites just like ``memray stats``
  and ``pytest-memray``.
* **Memory Budget Assertions** (:func:`assert_memory_limit`): enforces hard
  peak or retained memory caps in tests and CI pipelines, raising a richly
  formatted :class:`MemoryLimitExceededError` with hotspot diagnostics.
"""

from __future__ import annotations

import gc
import os
import threading
import time
import tracemalloc
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, TypeVar

from .engine import State

T = TypeVar("T")

# Serialize tracemalloc start/stop across concurrent web requests cleanly
_TRACEMALLOC_LOCK = threading.Lock()


@dataclass(frozen=True)
class AllocationHotspot:
    """Single top-allocating Python source location."""

    location: str
    size_bytes: int
    count: int
    size_diff_bytes: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "location": self.location,
            "size_bytes": self.size_bytes,
            "size_kib": round(self.size_bytes / 1024.0, 2),
            "count": self.count,
            "size_diff_bytes": self.size_diff_bytes,
            "size_diff_kib": round(self.size_diff_bytes / 1024.0, 2),
        }


@dataclass(frozen=True)
class HistogramBucket:
    """Logarithmic allocation size bucket (``memray stats`` style)."""

    label: str
    min_bytes: int
    max_bytes: int | None
    count: int
    total_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "min_bytes": self.min_bytes,
            "max_bytes": self.max_bytes,
            "count": self.count,
            "total_bytes": self.total_bytes,
            "total_kib": round(self.total_bytes / 1024.0, 2),
        }


@dataclass(frozen=True)
class MemoryReport:
    """Structured memory profiling report produced by :class:`MemoryProfiler`."""

    label: str
    duration_ms: float
    peak_bytes: int
    current_bytes: int
    net_retained_bytes: int
    total_allocations: int
    hotspots: list[AllocationHotspot] = field(default_factory=list)
    histogram: list[HistogramBucket] = field(default_factory=list)
    leak_suspected: bool = False
    budget_bytes: int | None = None
    budget_passed: bool = True

    @property
    def peak_kib(self) -> float:
        return self.peak_bytes / 1024.0

    @property
    def net_retained_kib(self) -> float:
        return self.net_retained_bytes / 1024.0

    def format_summary(self) -> str:
        """Render a ``pytest-memray``-inspired human-readable summary."""
        lines = [
            f"MEMRAY REPORT [{self.label}]",
            f"  Peak high-watermark : {self.peak_kib:.2f} KiB ({self.peak_bytes} B)",
            f"  Net retained delta  : {self.net_retained_kib:+.2f} KiB",
            f"  Tracked allocations : {self.total_allocations}",
            f"  Duration            : {self.duration_ms:.2f} ms",
        ]
        if self.budget_bytes is not None:
            status = "PASS" if self.budget_passed else "EXCEEDED"
            lines.append(
                f"  Memory budget       : {self.budget_bytes / 1024.0:.2f} KiB ({status})"
            )
        if self.hotspots:
            lines.append("  Top allocating hotspots:")
            for spot in self.hotspots[:5]:
                lines.append(
                    f"    - {spot.location} -> {spot.size_bytes / 1024.0:.2f} KiB "
                    f"({spot.count} allocs)"
                )
        return "\n".join(lines)

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "duration_ms": round(self.duration_ms, 3),
            "peak_bytes": self.peak_bytes,
            "peak_kib": round(self.peak_kib, 2),
            "current_bytes": self.current_bytes,
            "current_kib": round(self.current_bytes / 1024.0, 2),
            "net_retained_bytes": self.net_retained_bytes,
            "net_retained_kib": round(self.net_retained_kib, 2),
            "total_allocations": self.total_allocations,
            "hotspots": [h.to_dict() for h in self.hotspots],
            "histogram": [b.to_dict() for b in self.histogram],
            "leak_suspected": self.leak_suspected,
            "budget_bytes": self.budget_bytes,
            "budget_kib": (
                round(self.budget_bytes / 1024.0, 2)
                if self.budget_bytes is not None
                else None
            ),
            "budget_passed": self.budget_passed,
            "summary": self.format_summary(),
        }


class MemoryLimitExceededError(AssertionError):
    """Raised when a workload violates a configured memory budget."""

    def __init__(self, report: MemoryReport) -> None:
        self.report = report
        limit_kib = (report.budget_bytes or 0) / 1024.0
        msg = (
            f"Memory budget exceeded for '{report.label}': "
            f"peak {report.peak_kib:.2f} KiB > limit {limit_kib:.2f} KiB\n"
            f"{report.format_summary()}"
        )
        super().__init__(msg)


_BUCKET_SPECS: tuple[tuple[str, int, int | None], ...] = (
    ("<= 128 B", 0, 128),
    ("129 B - 1 KiB", 129, 1024),
    ("1 - 8 KiB", 1025, 8192),
    ("8 - 64 KiB", 8193, 65536),
    ("> 64 KiB", 65537, None),
)


def _short_location(filename: str, lineno: int) -> str:
    base = os.path.basename(filename)
    parent = os.path.basename(os.path.dirname(filename))
    if parent:
        return f"{parent}/{base}:{lineno}"
    return f"{base}:{lineno}"


def _build_histogram(stats: list[tracemalloc.StatisticDiff]) -> list[HistogramBucket]:
    counts = [0] * len(_BUCKET_SPECS)
    totals = [0] * len(_BUCKET_SPECS)
    for st in stats:
        if st.size_diff <= 0 and st.size <= 0:
            continue
        effective_size = max(st.size_diff, st.size)
        effective_count = max(st.count_diff, st.count, 1)
        avg_size = effective_size // effective_count
        for idx, (_label, lo, hi) in enumerate(_BUCKET_SPECS):
            if avg_size >= lo and (hi is None or avg_size <= hi):
                counts[idx] += effective_count
                totals[idx] += effective_size
                break
    return [
        HistogramBucket(
            label=label,
            min_bytes=lo,
            max_bytes=hi,
            count=counts[i],
            total_bytes=totals[i],
        )
        for i, (label, lo, hi) in enumerate(_BUCKET_SPECS)
    ]


class MemoryProfiler:
    """Context manager measuring peak high-watermark, hotspots, and leaks.

    Thread-safe wrapper over ``tracemalloc`` that preserves any pre-existing
    ``tracemalloc`` session if already running.
    """

    def __init__(
        self,
        label: str = "stabilize",
        *,
        top_n: int = 8,
        budget_bytes: int | None = None,
        leak_threshold_bytes: int = 16 * 1024,
        run_gc: bool = True,
    ) -> None:
        self.label = label
        self.top_n = top_n
        self.budget_bytes = budget_bytes
        self.leak_threshold_bytes = leak_threshold_bytes
        self.run_gc = run_gc

        self._started_here: bool = False
        self._start_time: float = 0.0
        self._before_snapshot: tracemalloc.Snapshot | None = None
        self._before_current: int = 0
        self.report: MemoryReport | None = None

    def __enter__(self) -> MemoryProfiler:
        _TRACEMALLOC_LOCK.acquire()
        try:
            if self.run_gc:
                gc.collect()
            self._started_here = not tracemalloc.is_tracing()
            if self._started_here:
                tracemalloc.start(8)
            else:
                tracemalloc.reset_peak()
            self._before_current, _ = tracemalloc.get_traced_memory()
            self._before_snapshot = tracemalloc.take_snapshot()
            self._start_time = time.perf_counter()
        except Exception:
            _TRACEMALLOC_LOCK.release()
            raise
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        try:
            duration_ms = (time.perf_counter() - self._start_time) * 1000.0
            current_before_gc, peak_bytes = tracemalloc.get_traced_memory()
            after_peak_snap = tracemalloc.take_snapshot()

            if self.run_gc:
                gc.collect()
            current_after_gc, _ = tracemalloc.get_traced_memory()
            after_gc_snap = tracemalloc.take_snapshot()

            assert self._before_snapshot is not None
            peak_diffs = after_peak_snap.compare_to(self._before_snapshot, "lineno")
            retained_diffs = after_gc_snap.compare_to(self._before_snapshot, "lineno")
            retained_by_loc: dict[str, int] = {}
            for st in retained_diffs:
                frame = st.traceback[0]
                retained_by_loc[_short_location(frame.filename, frame.lineno)] = (
                    st.size_diff
                )

            positive_diffs = [s for s in peak_diffs if s.size_diff > 0]
            ranked = sorted(
                positive_diffs if positive_diffs else peak_diffs,
                key=lambda s: max(s.size_diff, s.size),
                reverse=True,
            )

            hotspots: list[AllocationHotspot] = []
            for st in ranked[: self.top_n]:
                frame = st.traceback[0]
                loc = _short_location(frame.filename, frame.lineno)
                hotspots.append(
                    AllocationHotspot(
                        location=loc,
                        size_bytes=max(st.size_diff, st.size),
                        count=max(st.count_diff, st.count, 0),
                        size_diff_bytes=retained_by_loc.get(loc, st.size_diff),
                    )
                )

            total_allocs = sum(max(s.count_diff, 0) for s in peak_diffs)
            net_retained = max(0, current_after_gc - self._before_current)
            peak_delta = max(
                0,
                peak_bytes - self._before_current,
                current_before_gc - self._before_current,
            )
            budget_passed = (
                True
                if self.budget_bytes is None
                else peak_delta <= self.budget_bytes
            )

            self.report = MemoryReport(
                label=self.label,
                duration_ms=duration_ms,
                peak_bytes=peak_delta,
                current_bytes=max(0, current_after_gc - self._before_current),
                net_retained_bytes=net_retained,
                total_allocations=total_allocs,
                hotspots=hotspots,
                histogram=_build_histogram(peak_diffs),
                leak_suspected=net_retained >= self.leak_threshold_bytes,
                budget_bytes=self.budget_bytes,
                budget_passed=budget_passed,
            )
        finally:
            if self._started_here:
                tracemalloc.stop()
            _TRACEMALLOC_LOCK.release()


def profile_stabilize(
    state: State,
    *,
    label: str = "state.stabilize",
    budget_bytes: int | None = None,
) -> MemoryReport:
    """Profile a single ``state.stabilize()`` execution with :class:`MemoryProfiler`."""
    with MemoryProfiler(label=label, budget_bytes=budget_bytes) as prof:
        state.stabilize()
    assert prof.report is not None
    return prof.report


def assert_memory_limit(
    max_bytes: int,
    fn: Callable[[], T],
    *,
    label: str = "memory_budget",
) -> tuple[T, MemoryReport]:
    """Execute ``fn`` and raise :class:`MemoryLimitExceededError` if peak exceeds ``max_bytes``.

    Zero-dependency equivalent of ``bloomberg/pytest-memray``'s
    ``@pytest.mark.limit_memory(...)``.
    """
    with MemoryProfiler(label=label, budget_bytes=max_bytes) as prof:
        result = fn()
    assert prof.report is not None
    if not prof.report.budget_passed:
        raise MemoryLimitExceededError(prof.report)
    return result, prof.report


__all__ = [
    "AllocationHotspot",
    "HistogramBucket",
    "MemoryLimitExceededError",
    "MemoryProfiler",
    "MemoryReport",
    "assert_memory_limit",
    "profile_stabilize",
]
