"""Expect-test helper powered by Patience Diff.

Inspired by Jane Street's ``ppx_expect`` + ``patdiff`` testing workflow:
capture deterministic output transcripts from incremental DAG runs and assert
exact matches with crisp Patience Diff diagnostics on failure (or optionally
emit ``.corrected`` files for review/promotion).
"""

from __future__ import annotations

import textwrap
from pathlib import Path
from typing import Any

from stabilize.patdiff import format_patdiff


class ExpectMismatchError(AssertionError):
    """Raised when an expect-test transcript does not match its expected block."""

    def __init__(self, expected: str, actual: str, diff: str) -> None:
        self.expected = expected
        self.actual = actual
        self.diff = diff
        super().__init__(f"Expectation mismatch:\n{diff}")


class ExpectBuffer:
    """Line buffer for writing Cram / ``ppx_expect``-style transcript tests."""

    def __init__(self) -> None:
        self._lines: list[str] = []

    def print(self, *args: Any, sep: str = " ") -> None:
        """Append a formatted line to the expect buffer."""
        self._lines.append(sep.join(str(a) for a in args))

    def output(self) -> str:
        """Return accumulated output without clearing."""
        return "\n".join(self._lines)

    def reset(self) -> str:
        """Return accumulated output and clear the buffer."""
        text = self.output()
        self._lines.clear()
        return text

    def expect(
        self,
        expected: str,
        *,
        dedent: bool = True,
        color: bool = False,
        label: str = "expect",
    ) -> None:
        """Assert the buffer matches ``expected`` (clears buffer on check)."""
        actual = self.reset().strip("\n")
        exp = textwrap.dedent(expected).strip("\n") if dedent else expected.strip("\n")
        if actual != exp:
            diff = format_patdiff(
                exp,
                actual,
                old_label=f"{label}.expected",
                new_label=f"{label}.actual",
                color=color,
            )
            raise ExpectMismatchError(expected=exp, actual=actual, diff=diff)


def assert_expect(
    actual: str,
    expected: str,
    *,
    dedent: bool = True,
    color: bool = False,
    label: str = "expect",
    corrected_path: Path | None = None,
) -> None:
    """Assert ``actual`` matches ``expected``, showing a Patience Diff on mismatch.

    If ``corrected_path`` is provided and the check fails, writes ``actual`` to
    ``<corrected_path>.corrected`` (mirroring Jane Street's ``.ml.corrected`` flow).
    """
    act = actual.strip("\n")
    exp = textwrap.dedent(expected).strip("\n") if dedent else expected.strip("\n")
    if act != exp:
        if corrected_path is not None:
            out_path = Path(f"{corrected_path}.corrected")
            out_path.write_text(act + "\n", encoding="utf-8")
        diff = format_patdiff(
            exp,
            act,
            old_label=f"{label}.expected",
            new_label=f"{label}.actual",
            color=color,
        )
        raise ExpectMismatchError(expected=exp, actual=act, diff=diff)


__all__ = ["ExpectBuffer", "ExpectMismatchError", "assert_expect"]
