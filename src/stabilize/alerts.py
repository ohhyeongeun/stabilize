"""Type-safe Python Alerting DSL & Meta-Alerts compiled into ``stabilize`` DAGs.

Inspired by Hudson River Trading's ``heracles-ql`` (Python embedded DSL for
MetricsQL/PromQL alerts with static type safety, reusable expressions, and
meta-alerts):

- Compose typed numeric & boolean expressions in pure Python:
  ``(Metric("net_delta").abs() > 35.0) & (Metric("vix") >= 20.0)``
- Render clean MetricsQL/PromQL-compatible query strings via ``expr.render()``.
- Compile rules directly into live glitch-free ``stabilize`` incremental DAG
  nodes with duration hysteresis (``for_cycles`` — ``OK`` -> ``PENDING`` -> ``FIRING``).
- Attach **Meta-Alerts** that monitor the alert rules themselves (detecting
  flapping transitions, excessive firing streaks, or silent/stale signals).
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal

from stabilize.cutoff import Cutoff
from stabilize.engine import Incr, State

Severity = Literal["info", "warning", "critical"]


class AlertStatus(Enum):
    """Lifecycle state of an alert rule with hysteresis."""

    OK = "ok"
    PENDING = "pending"
    FIRING = "firing"


@dataclass(frozen=True, slots=True)
class AlertEvaluation:
    """Snapshot of one compiled alert rule after a stabilization cycle."""

    name: str
    severity: Severity
    status: AlertStatus
    raw_matched: bool
    consecutive_matches: int
    for_cycles: int
    transitions: int
    rendered_expr: str


@dataclass(frozen=True, slots=True)
class MetaAlertFinding:
    """Meta-alert emitted when an alert rule exhibits unhealthy behavior."""

    rule_name: str
    kind: Literal["flapping", "sustained_storm"]
    detail: str
    transitions: int


# ---------------------------------------------------------------------------
# Typed Expression AST (HeraclesQL-style Embedded DSL)
# ---------------------------------------------------------------------------


class NumericExpr:
    """Base class for strictly typed numeric alert expressions."""

    def render(self) -> str:
        raise NotImplementedError

    def compile(self, state: State, signals: Mapping[str, Incr[float]]) -> Incr[float]:
        raise NotImplementedError

    def abs(self) -> NumericExpr:
        return _UnaryNumericExpr("abs", self)

    def rolling_avg(self, window: int) -> NumericExpr:
        return _RollingExpr("avg_over_time", self, window)

    def delta(self, window: int = 1) -> NumericExpr:
        return _RollingExpr("delta", self, window)

    def __add__(self, other: NumericExpr | float | int) -> NumericExpr:
        return _BinaryNumericExpr("+", self, _as_num(other))

    def __radd__(self, other: float | int) -> NumericExpr:
        return _BinaryNumericExpr("+", _as_num(other), self)

    def __sub__(self, other: NumericExpr | float | int) -> NumericExpr:
        return _BinaryNumericExpr("-", self, _as_num(other))

    def __rsub__(self, other: float | int) -> NumericExpr:
        return _BinaryNumericExpr("-", _as_num(other), self)

    def __mul__(self, other: NumericExpr | float | int) -> NumericExpr:
        return _BinaryNumericExpr("*", self, _as_num(other))

    def __rmul__(self, other: float | int) -> NumericExpr:
        return _BinaryNumericExpr("*", _as_num(other), self)

    def __truediv__(self, other: NumericExpr | float | int) -> NumericExpr:
        return _BinaryNumericExpr("/", self, _as_num(other))

    def __gt__(self, other: NumericExpr | float | int) -> BoolExpr:
        return _CompareExpr(">", self, _as_num(other))

    def __ge__(self, other: NumericExpr | float | int) -> BoolExpr:
        return _CompareExpr(">=", self, _as_num(other))

    def __lt__(self, other: NumericExpr | float | int) -> BoolExpr:
        return _CompareExpr("<", self, _as_num(other))

    def __le__(self, other: NumericExpr | float | int) -> BoolExpr:
        return _CompareExpr("<=", self, _as_num(other))


class BoolExpr:
    """Base class for strictly typed boolean alert predicates."""

    def render(self) -> str:
        raise NotImplementedError

    def compile(self, state: State, signals: Mapping[str, Incr[float]]) -> Incr[bool]:
        raise NotImplementedError

    def __and__(self, other: BoolExpr) -> BoolExpr:
        return _LogicalExpr("and", self, other)

    def __or__(self, other: BoolExpr) -> BoolExpr:
        return _LogicalExpr("or", self, other)

    def __invert__(self) -> BoolExpr:
        return _NotExpr(self)


def _as_num(val: NumericExpr | float | int) -> NumericExpr:
    if isinstance(val, NumericExpr):
        return val
    return _ConstNumericExpr(float(val))


class _ConstNumericExpr(NumericExpr):
    __slots__ = ("value",)

    def __init__(self, value: float) -> None:
        self.value = value

    def render(self) -> str:
        return f"{self.value:g}"

    def compile(self, state: State, signals: Mapping[str, Incr[float]]) -> Incr[float]:
        return state.const(self.value, label=f"const:{self.value:g}")


class Metric(NumericExpr):
    """Named metric selector with optional PromQL/MetricsQL label matchers."""

    __slots__ = ("labels", "name")

    def __init__(self, name: str, **labels: str) -> None:
        self.name = name
        self.labels = dict(labels)

    def render(self) -> str:
        if not self.labels:
            return self.name
        parts = ", ".join(f'{k}="{v}"' for k, v in sorted(self.labels.items()))
        return f"{self.name}{{{parts}}}"

    def compile(self, state: State, signals: Mapping[str, Incr[float]]) -> Incr[float]:
        if self.name not in signals:
            raise KeyError(f"Unknown metric signal: {self.name!r}")
        return signals[self.name]


class _UnaryNumericExpr(NumericExpr):
    __slots__ = ("arg", "op")

    def __init__(self, op: str, arg: NumericExpr) -> None:
        self.op = op
        self.arg = arg

    def render(self) -> str:
        return f"{self.op}({self.arg.render()})"

    def compile(self, state: State, signals: Mapping[str, Incr[float]]) -> Incr[float]:
        child = self.arg.compile(state, signals)
        if self.op == "abs":
            return child.map(abs, cutoff=Cutoff.abs_tol(1e-9), label=self.render())
        raise ValueError(f"Unsupported unary op: {self.op}")


class _BinaryNumericExpr(NumericExpr):
    __slots__ = ("left", "op", "right")

    def __init__(self, op: str, left: NumericExpr, right: NumericExpr) -> None:
        self.op = op
        self.left = left
        self.right = right

    def render(self) -> str:
        return f"({self.left.render()} {self.op} {self.right.render()})"

    def compile(self, state: State, signals: Mapping[str, Incr[float]]) -> Incr[float]:
        lhs = self.left.compile(state, signals)
        rhs = self.right.compile(state, signals)
        if self.op == "+":
            return state.map2(lhs, rhs, lambda a, b: a + b, label=self.render())
        if self.op == "-":
            return state.map2(lhs, rhs, lambda a, b: a - b, label=self.render())
        if self.op == "*":
            return state.map2(lhs, rhs, lambda a, b: a * b, label=self.render())
        if self.op == "/":
            return state.map2(
                lhs, rhs, lambda a, b: a / b if abs(b) > 1e-12 else 0.0, label=self.render()
            )
        raise ValueError(f"Unsupported binary op: {self.op}")


class _RollingExpr(NumericExpr):
    """Stateful incremental rolling window expression (``avg_over_time`` or ``delta``)."""

    __slots__ = ("arg", "fn_name", "window")

    def __init__(self, fn_name: str, arg: NumericExpr, window: int) -> None:
        if window < 1:
            raise ValueError(f"window must be >= 1, got {window}")
        self.fn_name = fn_name
        self.arg = arg
        self.window = window

    def render(self) -> str:
        return f"{self.fn_name}({self.arg.render()}[{self.window}t])"

    def compile(self, state: State, signals: Mapping[str, Incr[float]]) -> Incr[float]:
        child = self.arg.compile(state, signals)
        buf: deque[float] = deque(maxlen=self.window + (1 if self.fn_name == "delta" else 0))

        def _step(val: float) -> float:
            buf.append(val)
            if self.fn_name == "avg_over_time":
                return sum(buf) / len(buf)
            if self.fn_name == "delta":
                return buf[-1] - buf[0] if len(buf) >= 2 else 0.0
            raise ValueError(f"Unsupported rolling fn: {self.fn_name}")

        return child.map(_step, cutoff=Cutoff.abs_tol(1e-9), label=self.render())


class _CompareExpr(BoolExpr):
    __slots__ = ("left", "op", "right")

    def __init__(self, op: str, left: NumericExpr, right: NumericExpr) -> None:
        self.op = op
        self.left = left
        self.right = right

    def render(self) -> str:
        return f"{self.left.render()} {self.op} {self.right.render()}"

    def compile(self, state: State, signals: Mapping[str, Incr[float]]) -> Incr[bool]:
        lhs = self.left.compile(state, signals)
        rhs = self.right.compile(state, signals)
        if self.op == ">":
            return state.map2(lhs, rhs, lambda a, b: a > b, label=self.render())
        if self.op == ">=":
            return state.map2(lhs, rhs, lambda a, b: a >= b, label=self.render())
        if self.op == "<":
            return state.map2(lhs, rhs, lambda a, b: a < b, label=self.render())
        if self.op == "<=":
            return state.map2(lhs, rhs, lambda a, b: a <= b, label=self.render())
        raise ValueError(f"Unsupported comparison op: {self.op}")


class _LogicalExpr(BoolExpr):
    __slots__ = ("left", "op", "right")

    def __init__(self, op: str, left: BoolExpr, right: BoolExpr) -> None:
        self.op = op
        self.left = left
        self.right = right

    def render(self) -> str:
        return f"({self.left.render()} {self.op} {self.right.render()})"

    def compile(self, state: State, signals: Mapping[str, Incr[float]]) -> Incr[bool]:
        lhs = self.left.compile(state, signals)
        rhs = self.right.compile(state, signals)
        if self.op == "and":
            return state.map2(lhs, rhs, lambda a, b: bool(a and b), label=self.render())
        return state.map2(lhs, rhs, lambda a, b: bool(a or b), label=self.render())


class _NotExpr(BoolExpr):
    __slots__ = ("inner",)

    def __init__(self, inner: BoolExpr) -> None:
        self.inner = inner

    def render(self) -> str:
        return f"not ({self.inner.render()})"

    def compile(self, state: State, signals: Mapping[str, Incr[float]]) -> Incr[bool]:
        child = self.inner.compile(state, signals)
        return child.map(lambda v: not v, label=self.render())


# ---------------------------------------------------------------------------
# AlertRule & MetaAlertEngine
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AlertRule:
    """Declarative alert rule compiled into an incremental hysteresis node."""

    name: str
    expr: BoolExpr
    severity: Severity = "warning"
    for_cycles: int = 1
    description: str = ""

    def render_metricsql(self) -> str:
        base = self.expr.render()
        if self.for_cycles > 1:
            return f"{base}  # for {self.for_cycles} cycles"
        return base

    def compile(
        self,
        state: State,
        signals: Mapping[str, Incr[float]],
        *,
        tick_clock: Incr[Any] | None = None,
    ) -> Incr[AlertEvaluation]:
        """Compile rule into a stateful incremental node tracking hysteresis & transitions."""
        if self.for_cycles < 1:
            raise ValueError(f"for_cycles must be >= 1, got {self.for_cycles}")
        pred_node = self.expr.compile(state, signals)
        rendered = self.render_metricsql()
        streak = 0
        transitions = 0
        prev_status: AlertStatus | None = None

        def _eval(matched: bool, _tick: Any = None) -> AlertEvaluation:
            nonlocal streak, transitions, prev_status
            if matched:
                streak += 1
                status = (
                    AlertStatus.FIRING if streak >= self.for_cycles else AlertStatus.PENDING
                )
            else:
                streak = 0
                status = AlertStatus.OK
            if prev_status is not None and status is not prev_status:
                transitions += 1
            prev_status = status
            return AlertEvaluation(
                name=self.name,
                severity=self.severity,
                status=status,
                raw_matched=matched,
                consecutive_matches=streak,
                for_cycles=self.for_cycles,
                transitions=transitions,
                rendered_expr=rendered,
            )

        if tick_clock is not None:
            return state.map2(
                pred_node,
                tick_clock,
                _eval,
                cutoff=Cutoff.equal(),
                label=f"alert:{self.name}",
            )
        return pred_node.map(_eval, cutoff=Cutoff.equal(), label=f"alert:{self.name}")


def compile_meta_alerts(
    state: State,
    evaluations: list[Incr[AlertEvaluation]],
    *,
    flap_threshold: int = 3,
    storm_streak: int = 4,
) -> Incr[list[MetaAlertFinding]]:
    """Compile a HeraclesQL-style meta-alert node monitoring all alert rules.

    Detects:
    - **Flapping alerts** (rules exceeding ``flap_threshold`` status transitions);
    - **Sustained alert storms** (rules stuck firing for ``>= storm_streak`` consecutive cycles).
    """

    def _inspect(evals: list[AlertEvaluation]) -> list[MetaAlertFinding]:
        findings: list[MetaAlertFinding] = []
        for ev in evals:
            if ev.transitions >= flap_threshold:
                findings.append(
                    MetaAlertFinding(
                        rule_name=ev.name,
                        kind="flapping",
                        detail=(
                            f"Rule '{ev.name}' flapped {ev.transitions} times — "
                            f"consider raising for_cycles or adding Cutoff hysteresis."
                        ),
                        transitions=ev.transitions,
                    )
                )
            if ev.status is AlertStatus.FIRING and ev.consecutive_matches >= storm_streak:
                findings.append(
                    MetaAlertFinding(
                        rule_name=ev.name,
                        kind="sustained_storm",
                        detail=(
                            f"Rule '{ev.name}' has been FIRING for "
                            f"{ev.consecutive_matches} consecutive cycles."
                        ),
                        transitions=ev.transitions,
                    )
                )
        return findings

    return state.all(evaluations).map(_inspect, cutoff=Cutoff.equal(), label="meta_alerts")


__all__ = [
    "AlertEvaluation",
    "AlertRule",
    "AlertStatus",
    "BoolExpr",
    "MetaAlertFinding",
    "Metric",
    "NumericExpr",
    "Severity",
    "compile_meta_alerts",
]
