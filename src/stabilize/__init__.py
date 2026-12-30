"""stabilize — Glitch-free self-adjusting computation for Python.

Inspired by Jane Street's open-source ecosystem (``incremental``, ``incr_map``,
``core`` Timing_wheel, ``magic-trace``, ``patdiff``, and ``ppx_expect``).
"""

from __future__ import annotations

from stabilize.clock import BeforeOrAfter, Clock
from stabilize.cutoff import Cutoff
from stabilize.engine import (
    CycleError,
    EngineStats,
    HeightExceededError,
    Incr,
    Node,
    Observer,
    ObserverError,
    StabilizationError,
    StabilizationInProgressError,
    State,
    Update,
    UpdateKind,
    Var,
)
from stabilize.expect import ExpectBuffer, ExpectMismatchError, assert_expect
from stabilize.incr_map import IncrMap, MapDiff, MapVar
from stabilize.patdiff import DiffLine, DiffOp, Hunk, format_patdiff, patience_diff
from stabilize.timing_wheel import Alarm, TimingWheel
from stabilize.trace import (
    NodeTraceEvent,
    StabilizationRecord,
    Tracer,
    export_chrome_trace,
    export_dot,
    export_html_report,
)

__version__ = "0.1.0"

__all__ = [
    "Alarm",
    "BeforeOrAfter",
    "Clock",
    "Cutoff",
    "CycleError",
    "DiffLine",
    "DiffOp",
    "EngineStats",
    "ExpectBuffer",
    "ExpectMismatchError",
    "HeightExceededError",
    "Hunk",
    "Incr",
    "IncrMap",
    "MapDiff",
    "MapVar",
    "Node",
    "NodeTraceEvent",
    "Observer",
    "ObserverError",
    "StabilizationError",
    "StabilizationInProgressError",
    "StabilizationRecord",
    "State",
    "TimingWheel",
    "Tracer",
    "Update",
    "UpdateKind",
    "Var",
    "__version__",
    "assert_expect",
    "export_chrome_trace",
    "export_dot",
    "export_html_report",
    "format_patdiff",
    "patience_diff",
]
