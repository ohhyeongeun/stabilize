"""stabilize — Glitch-free self-adjusting computation for Python.

Inspired by Jane Street's open-source ecosystem (``incremental``, ``incr_map``,
``core`` Timing_wheel, ``magic-trace``, ``patdiff``, ``ppx_expect``) and
Hudson River Trading's open-source systems (``corral``, ``heracles-ql``,
``chronon``, ``wavetools``, and ``wwhrt-bookbuilder-workshop``).
"""

from __future__ import annotations

from stabilize.alerts import (
    AlertEvaluation,
    AlertRule,
    AlertStatus,
    BoolExpr,
    MetaAlertFinding,
    Metric,
    NumericExpr,
    compile_meta_alerts,
)
from stabilize.bookbuilder import BookEvent, BookEventKind, L3BookBuilder, Order
from stabilize.clock import BeforeOrAfter, Clock
from stabilize.corral import (
    CancelledError,
    Scheduler,
    TaskSpan,
    all_of,
    any_of,
    most_of,
    simulate_gateway_race,
    sleep_for,
)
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
    export_speedscope,
    export_vcd,
)

__version__ = "0.2.0"

__all__ = [
    "Alarm",
    "AlertEvaluation",
    "AlertRule",
    "AlertStatus",
    "BeforeOrAfter",
    "BookEvent",
    "BookEventKind",
    "BoolExpr",
    "CancelledError",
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
    "L3BookBuilder",
    "MapDiff",
    "MapVar",
    "MetaAlertFinding",
    "Metric",
    "Node",
    "NodeTraceEvent",
    "NumericExpr",
    "Observer",
    "ObserverError",
    "Order",
    "Scheduler",
    "StabilizationError",
    "StabilizationInProgressError",
    "StabilizationRecord",
    "State",
    "TaskSpan",
    "TimingWheel",
    "Tracer",
    "Update",
    "UpdateKind",
    "Var",
    "__version__",
    "all_of",
    "any_of",
    "assert_expect",
    "compile_meta_alerts",
    "export_chrome_trace",
    "export_dot",
    "export_html_report",
    "export_speedscope",
    "export_vcd",
    "format_patdiff",
    "most_of",
    "patience_diff",
    "simulate_gateway_race",
    "sleep_for",
]
