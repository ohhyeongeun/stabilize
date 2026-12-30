"""Patience Diff algorithm with word-level inline refinement.

Inspired by Jane Street's ``patdiff`` (Bram Cohen's Patience Diff algorithm):
1. Identify lines occurring **exactly once** in both ``old`` and ``new``.
2. Compute the Longest Increasing Subsequence (LIS) of those unique anchors
   in $O(k \\log k)$ using Patience Sorting with binary search + backpointers.
3. Recursively apply Patience Diff to the regions between anchors, falling back
   to Myers/SequenceMatcher only when a sub-region contains no unique common lines.
4. Refine adjacent replace blocks at the word/token level for human-readable diffs.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import Enum


class DiffOp(Enum):
    """Line-level or token-level diff operation."""

    EQUAL = "equal"
    DELETE = "delete"
    INSERT = "insert"


@dataclass(frozen=True, slots=True)
class DiffLine:
    """Single line in a Patience Diff output."""

    op: DiffOp
    text: str
    old_lineno: int | None = None
    new_lineno: int | None = None


@dataclass(frozen=True, slots=True)
class WordSpan:
    """Word-level span inside a refined replace block."""

    op: DiffOp
    text: str


@dataclass(frozen=True, slots=True)
class Hunk:
    """Contiguous diff hunk with surrounding context lines."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: tuple[DiffLine, ...]


_TOKEN_RE = re.compile(r"\w+|\s+|[^\w\s]+")


def _patience_lis(pairs: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Compute Longest Increasing Subsequence over ``b_idx`` in ``(a_idx, b_idx)`` pairs.

    ``pairs`` are already ordered by strictly increasing ``a_idx``.
    Uses Patience Sorting piles + backpointers in $O(k \\log k)$.
    """
    if not pairs:
        return []
    pile_tops: list[int] = []  # b_idx at top of each pile
    pile_indices: list[int] = []  # index into pairs for top of each pile
    prev_link: list[int] = [-1] * len(pairs)

    for idx, (_a_pos, b_pos) in enumerate(pairs):
        pile = bisect_left(pile_tops, b_pos)
        if pile == len(pile_tops):
            pile_tops.append(b_pos)
            pile_indices.append(idx)
        else:
            pile_tops[pile] = b_pos
            pile_indices[pile] = idx
        if pile > 0:
            prev_link[idx] = pile_indices[pile - 1]

    lis: list[tuple[int, int]] = []
    cur = pile_indices[-1]
    while cur != -1:
        lis.append(pairs[cur])
        cur = prev_link[cur]
    lis.reverse()
    return lis


def _unique_anchors(
    old: Sequence[str],
    old_lo: int,
    old_hi: int,
    new: Sequence[str],
    new_lo: int,
    new_hi: int,
) -> list[tuple[int, int]]:
    """Find ordered Patience anchors ``(old_idx, new_idx)`` in the given slice."""
    old_counts: Counter[str] = Counter(old[old_lo:old_hi])
    new_counts: Counter[str] = Counter(new[new_lo:new_hi])

    new_unique_pos: dict[str, int] = {}
    for j in range(new_lo, new_hi):
        line = new[j]
        if new_counts[line] == 1 and old_counts[line] == 1:
            new_unique_pos[line] = j

    if not new_unique_pos:
        return []

    candidates: list[tuple[int, int]] = []
    for i in range(old_lo, old_hi):
        line = old[i]
        j_opt = new_unique_pos.get(line)
        if j_opt is not None:
            candidates.append((i, j_opt))

    return _patience_lis(candidates)


def _diff_slice(
    old: Sequence[str],
    old_lo: int,
    old_hi: int,
    new: Sequence[str],
    new_lo: int,
    new_hi: int,
    out: list[DiffLine],
) -> None:
    # Trim matching prefix and suffix greedily (preserves exact line alignment)
    while old_lo < old_hi and new_lo < new_hi and old[old_lo] == new[new_lo]:
        out.append(DiffLine(DiffOp.EQUAL, old[old_lo], old_lo + 1, new_lo + 1))
        old_lo += 1
        new_lo += 1

    suffix: list[DiffLine] = []
    while old_lo < old_hi and new_lo < new_hi and old[old_hi - 1] == new[new_hi - 1]:
        old_hi -= 1
        new_hi -= 1
        suffix.append(DiffLine(DiffOp.EQUAL, old[old_hi], old_hi + 1, new_hi + 1))
    suffix.reverse()

    if old_lo == old_hi:
        for j in range(new_lo, new_hi):
            out.append(DiffLine(DiffOp.INSERT, new[j], None, j + 1))
        out.extend(suffix)
        return

    if new_lo == new_hi:
        for i in range(old_lo, old_hi):
            out.append(DiffLine(DiffOp.DELETE, old[i], i + 1, None))
        out.extend(suffix)
        return

    anchors = _unique_anchors(old, old_lo, old_hi, new, new_lo, new_hi)
    if not anchors:
        # No unique common lines remain in this sub-slice: fall back to SequenceMatcher
        matcher = SequenceMatcher(None, old[old_lo:old_hi], new[new_lo:new_hi], autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for k in range(i2 - i1):
                    out.append(
                        DiffLine(
                            DiffOp.EQUAL,
                            old[old_lo + i1 + k],
                            old_lo + i1 + k + 1,
                            new_lo + j1 + k + 1,
                        )
                    )
            elif tag in ("delete", "replace"):
                for i in range(old_lo + i1, old_lo + i2):
                    out.append(DiffLine(DiffOp.DELETE, old[i], i + 1, None))
                if tag == "replace":
                    for j in range(new_lo + j1, new_lo + j2):
                        out.append(DiffLine(DiffOp.INSERT, new[j], None, j + 1))
            elif tag == "insert":
                for j in range(new_lo + j1, new_lo + j2):
                    out.append(DiffLine(DiffOp.INSERT, new[j], None, j + 1))
        out.extend(suffix)
        return

    cur_old = old_lo
    cur_new = new_lo
    for a_idx, b_idx in anchors:
        _diff_slice(old, cur_old, a_idx, new, cur_new, b_idx, out)
        out.append(DiffLine(DiffOp.EQUAL, old[a_idx], a_idx + 1, b_idx + 1))
        cur_old = a_idx + 1
        cur_new = b_idx + 1
    _diff_slice(old, cur_old, old_hi, new, cur_new, new_hi, out)
    out.extend(suffix)


def patience_diff(old_lines: Sequence[str], new_lines: Sequence[str]) -> list[DiffLine]:
    """Compute a line-by-line Patience Diff between ``old_lines`` and ``new_lines``."""
    out: list[DiffLine] = []
    _diff_slice(old_lines, 0, len(old_lines), new_lines, 0, len(new_lines), out)
    return out


def refine_words(old_line: str, new_line: str) -> tuple[list[WordSpan], list[WordSpan]]:
    """Compute word-level Patience Diff spans for a pair of modified lines."""
    old_tokens = _TOKEN_RE.findall(old_line)
    new_tokens = _TOKEN_RE.findall(new_line)
    token_diff = patience_diff(old_tokens, new_tokens)
    old_spans: list[WordSpan] = []
    new_spans: list[WordSpan] = []
    for d in token_diff:
        if d.op is DiffOp.EQUAL:
            old_spans.append(WordSpan(DiffOp.EQUAL, d.text))
            new_spans.append(WordSpan(DiffOp.EQUAL, d.text))
        elif d.op is DiffOp.DELETE:
            old_spans.append(WordSpan(DiffOp.DELETE, d.text))
        else:
            new_spans.append(WordSpan(DiffOp.INSERT, d.text))
    return old_spans, new_spans


def group_hunks(diff_lines: Sequence[DiffLine], *, context: int = 3) -> list[Hunk]:
    """Group changed ``DiffLine``s into unified hunks with ``context`` lines."""
    changed_indices = [i for i, d in enumerate(diff_lines) if d.op is not DiffOp.EQUAL]
    if not changed_indices:
        return []

    ranges: list[tuple[int, int]] = []
    start = max(0, changed_indices[0] - context)
    end = min(len(diff_lines), changed_indices[0] + context + 1)
    for idx in changed_indices[1:]:
        lo = max(0, idx - context)
        hi = min(len(diff_lines), idx + context + 1)
        if lo <= end:
            end = max(end, hi)
        else:
            ranges.append((start, end))
            start, end = lo, hi
    ranges.append((start, end))

    hunks: list[Hunk] = []
    for lo, hi in ranges:
        slice_lines = tuple(diff_lines[lo:hi])
        old_nos = [d.old_lineno for d in slice_lines if d.old_lineno is not None]
        new_nos = [d.new_lineno for d in slice_lines if d.new_lineno is not None]
        old_start = old_nos[0] if old_nos else 0
        new_start = new_nos[0] if new_nos else 0
        hunks.append(
            Hunk(
                old_start=old_start,
                old_count=len(old_nos),
                new_start=new_start,
                new_count=len(new_nos),
                lines=slice_lines,
            )
        )
    return hunks


def format_patdiff(
    old_text: str,
    new_text: str,
    *,
    old_label: str = "old",
    new_label: str = "new",
    context: int = 3,
    color: bool = False,
    word_refine: bool = True,
) -> str:
    """Format a human-readable Patience Diff between ``old_text`` and ``new_text``."""
    old_lines = old_text.splitlines()
    new_lines = new_text.splitlines()
    diff_lines = patience_diff(old_lines, new_lines)
    hunks = group_hunks(diff_lines, context=context)
    if not hunks:
        return ""

    rst = "\033[0m" if color else ""
    red = "\033[31m" if color else ""
    red_bg = "\033[41;97m" if color else ""
    grn = "\033[32m" if color else ""
    grn_bg = "\033[42;30m" if color else ""
    cyn = "\033[36m" if color else ""
    dim = "\033[2m" if color else ""

    out: list[str] = [
        f"{red}------ {old_label}{rst}",
        f"{grn}++++++ {new_label}{rst}",
    ]

    for hunk in hunks:
        out.append(
            f"{cyn}@|-{hunk.old_start},{hunk.old_count} "
            f"+{hunk.new_start},{hunk.new_count} |@{rst}"
        )
        i = 0
        n = len(hunk.lines)
        while i < n:
            line = hunk.lines[i]
            if line.op is DiffOp.EQUAL:
                out.append(f"{dim} |{rst}{line.text}")
                i += 1
                continue

            # Collect adjacent delete + insert run for optional word-level refinement
            dels: list[DiffLine] = []
            while i < n and hunk.lines[i].op is DiffOp.DELETE:
                dels.append(hunk.lines[i])
                i += 1
            ins: list[DiffLine] = []
            while i < n and hunk.lines[i].op is DiffOp.INSERT:
                ins.append(hunk.lines[i])
                i += 1

            if word_refine and len(dels) == len(ins) and len(dels) > 0:
                for d_line, i_line in zip(dels, ins, strict=True):
                    o_spans, n_spans = refine_words(d_line.text, i_line.text)
                    if color:
                        o_str = "".join(
                            f"{red_bg}{s.text}{rst}{red}" if s.op is DiffOp.DELETE else s.text
                            for s in o_spans
                        )
                        n_str = "".join(
                            f"{grn_bg}{s.text}{rst}{grn}" if s.op is DiffOp.INSERT else s.text
                            for s in n_spans
                        )
                    else:
                        o_str = d_line.text
                        n_str = i_line.text
                    out.append(f"{red}-|{o_str}{rst}")
                    out.append(f"{grn}+|{n_str}{rst}")
            else:
                for d_line in dels:
                    out.append(f"{red}-|{d_line.text}{rst}")
                for i_line in ins:
                    out.append(f"{grn}+|{i_line.text}{rst}")

    return "\n".join(out)


__all__ = [
    "DiffLine",
    "DiffOp",
    "Hunk",
    "WordSpan",
    "format_patdiff",
    "group_hunks",
    "patience_diff",
    "refine_words",
]
