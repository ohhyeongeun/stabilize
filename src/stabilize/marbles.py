"""Contextual, human-readable assertion & invariant diagnostics (``twosigma/marbles`` style).

Treats assertion and invariant failures as structured documentation: attaches
domain rationale (``note``), named local context bindings, expected vs actual
comparisons, and automatic Patience Diffs when multi-line values diverge.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from stabilize.engine import State
from stabilize.patdiff import format_patdiff


class MarbleAssertionError(AssertionError):
    """Rich contextual assertion failure inspired by ``twosigma/marbles``."""

    def __init__(
        self,
        message: str,
        *,
        note: str,
        expected: Any = None,
        actual: Any = None,
        context: Mapping[str, Any] | None = None,
    ) -> None:
        self.note = note
        self.expected = expected
        self.actual = actual
        self.context = dict(context or {})
        super().__init__(message)


def format_marble_failure(
    *,
    note: str,
    expected: Any = None,
    actual: Any = None,
    context: Mapping[str, Any] | None = None,
) -> str:
    """Format a structured, readable diagnostic failure message."""
    lines = ["MarbleAssertionError"]
    if expected is not None or actual is not None:
        lines.append(f"  Expected : {expected!r}")
        lines.append(f"  Actual   : {actual!r}")
    if context:
        lines.append("  Context  :")
        for k, v in context.items():
            lines.append(f"    {k} = {v!r}")
    if (
        isinstance(expected, str)
        and isinstance(actual, str)
        and ("\n" in expected or "\n" in actual)
    ):
        diff = format_patdiff(expected, actual, old_label="expected", new_label="actual")
        if diff:
            lines.append("  Diff     :")
            for dl in diff.splitlines():
                lines.append(f"    {dl}")
    lines.append(f"  Note     : {note}")
    return "\n".join(lines)


def assert_marble(
    condition: bool,
    *,
    note: str,
    expected: Any = None,
    actual: Any = None,
    context: Mapping[str, Any] | None = None,
) -> None:
    """Assert ``condition`` with Two Sigma ``marbles``-style contextual diagnostics."""
    if condition:
        return
    msg = format_marble_failure(note=note, expected=expected, actual=actual, context=context)
    raise MarbleAssertionError(
        msg, note=note, expected=expected, actual=actual, context=context
    )


def assert_dag_invariant(state: State, *, note: str = "Incremental DAG height invariants") -> None:
    """Run ``state.check_invariants()`` and wrap any violation with full DAG context."""
    try:
        state.check_invariants()
    except Exception as exc:
        st = state.stats
        ctx = {
            "stabilization_num": state.stabilization_num,
            "necessary_nodes": len(state.necessary_nodes()),
            "num_nodes_recomputed": st.num_nodes_recomputed,
            "num_nodes_cutoff": st.num_nodes_cutoff,
            "num_height_adjustments": st.num_height_adjustments,
            "underlying_error": repr(exc),
        }
        msg = format_marble_failure(
            note=note,
            expected="all topological & scope invariants valid",
            actual=str(exc),
            context=ctx,
        )
        raise MarbleAssertionError(
            msg, note=note, expected="valid DAG", actual=str(exc), context=ctx
        ) from exc


__all__ = [
    "MarbleAssertionError",
    "assert_dag_invariant",
    "assert_marble",
    "format_marble_failure",
]
