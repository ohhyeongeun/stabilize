"""Tests for Patience Diff and Expect-Test helpers."""

from __future__ import annotations

from pathlib import Path

import pytest

from stabilize import (
    DiffOp,
    ExpectBuffer,
    ExpectMismatchError,
    assert_expect,
    format_patdiff,
    patience_diff,
)
from stabilize.patdiff import refine_words


def test_patience_diff_reconstructs_exact_old_and_new() -> None:
    """Round-trip invariant: EQUAL+DELETE == old, EQUAL+INSERT == new."""
    old = [
        "def alpha():",
        "    return 1",
        "",
        "def beta():",
        "    x = 10",
        "    return x",
        "",
        "def gamma():",
        "    return 3",
    ]
    new = [
        "def alpha():",
        "    return 1",
        "",
        "def inserted():",
        "    return 0",
        "",
        "def beta():",
        "    x = 20",
        "    return x",
        "",
        "def gamma():",
        "    return 3",
    ]
    ops = patience_diff(old, new)
    reconstructed_old = [d.text for d in ops if d.op in (DiffOp.EQUAL, DiffOp.DELETE)]
    reconstructed_new = [d.text for d in ops if d.op in (DiffOp.EQUAL, DiffOp.INSERT)]
    assert reconstructed_old == old
    assert reconstructed_new == new
    # Patience Diff anchors on unique `def beta():` cleanly without misaligning blank lines
    assert DiffOp.EQUAL in {d.op for d in ops if d.text == "def beta():"}


def test_word_level_refinement_and_formatting() -> None:
    old_spans, new_spans = refine_words("net_delta: +12.500", "net_delta: +18.750")
    assert "".join(s.text for s in old_spans) == "net_delta: +12.500"
    assert "".join(s.text for s in new_spans) == "net_delta: +18.750"
    assert any(s.op is DiffOp.DELETE and s.text == "12" for s in old_spans)
    assert any(s.op is DiffOp.INSERT and s.text == "18" for s in new_spans)

    plain = format_patdiff("a\nb\nc\n", "a\nB\nc\n", old_label="v1", new_label="v2")
    assert "------ v1" in plain
    assert "++++++ v2" in plain
    assert "-|b" in plain
    assert "+|B" in plain
    assert format_patdiff("same\n", "same\n") == ""

    colored = format_patdiff("hello world", "hello python", color=True)
    assert "\033[" in colored


def test_expect_buffer_and_corrected_file(tmp_path: Path) -> None:
    buf = ExpectBuffer()
    buf.print("step 1:", 42)
    buf.print("step 2:", "OK")
    buf.expect(
        """
        step 1: 42
        step 2: OK
        """
    )

    corrected_base = tmp_path / "sample.txt"
    with pytest.raises(ExpectMismatchError) as exc_info:
        assert_expect("actual line\n", "expected line\n", corrected_path=corrected_base)
    assert "-|expected line" in exc_info.value.diff
    assert "+|actual line" in exc_info.value.diff
    corrected_file = tmp_path / "sample.txt.corrected"
    assert corrected_file.exists()
    assert corrected_file.read_text(encoding="utf-8") == "actual line\n"
