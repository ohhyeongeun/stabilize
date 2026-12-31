"""Content-addressed provenance memoization & checkpoint/restore for ``stabilize``.

Inspired by Two Sigma's open-source Python & systems architecture:
- ``twosigma/memento`` & ``twosigma/uberjob``: disciplined incremental data
  transformations with deterministic SHA-256 content-addressed caching and
  cryptographic input-to-output provenance tracking.
- ``twosigma/fastfreeze``: deterministic checkpoint/restore of live running
  computation state, allowing instant time-travel rewind across DAG snapshots
  with Patience Diff verification.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from stabilize.clock import Clock
from stabilize.cutoff import Cutoff
from stabilize.engine import Incr, State, Var
from stabilize.patdiff import format_patdiff

T = TypeVar("T")
U = TypeVar("U")
V = TypeVar("V")


def _canonical_json(obj: Any) -> str:
    """Serialize inputs deterministically for cryptographic provenance hashing."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=repr)


def compute_digest(
    fn_name: str,
    version: str,
    inputs: Any,
    parent_digests: tuple[str, ...] = (),
) -> str:
    """Compute a deterministic SHA-256 content address for a transform evaluation."""
    payload = _canonical_json(
        {
            "fn": fn_name,
            "version": version,
            "inputs": inputs,
            "parents": list(parent_digests),
        }
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class ProvenanceRecord:
    """Immutable Two Sigma Memento-style lineage record for one evaluation."""

    digest: str
    fn_name: str
    version: str
    inputs_summary: str
    parent_digests: tuple[str, ...]
    created_at: str
    duration_us: float
    cache_hit: bool
    value_summary: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "digest": self.digest,
            "fn_name": self.fn_name,
            "version": self.version,
            "inputs_summary": self.inputs_summary,
            "parent_digests": list(self.parent_digests),
            "created_at": self.created_at,
            "duration_us": round(self.duration_us, 2),
            "cache_hit": self.cache_hit,
            "value_summary": self.value_summary,
        }


class MementoStore:
    """Content-addressed memoization & cryptographic provenance store.

    Supports both in-memory caching (default) and optional JSON persistence on
    disk (matching ``twosigma/memento`` storage backends).
    """

    def __init__(self, *, backing_file: Path | None = None, max_history: int = 128) -> None:
        self._cache: dict[str, tuple[Any, ProvenanceRecord]] = {}
        self._history: list[ProvenanceRecord] = []
        self._max_history = max(8, max_history)
        self._backing_file = backing_file
        self.hits = 0
        self.misses = 0
        if backing_file is not None and backing_file.is_file():
            self._load_disk()

    @property
    def hit_rate_pct(self) -> float:
        total = self.hits + self.misses
        return round((self.hits / total) * 100.0, 1) if total > 0 else 0.0

    @property
    def history(self) -> list[ProvenanceRecord]:
        return list(self._history)

    def __len__(self) -> int:
        return len(self._cache)

    def _record_event(self, rec: ProvenanceRecord) -> None:
        self._history.append(rec)
        if len(self._history) > self._max_history:
            del self._history[: len(self._history) - self._max_history]

    def _save_disk(self) -> None:
        if self._backing_file is None:
            return
        serializable = {
            k: {"value": v, "record": rec.to_dict()} for k, (v, rec) in self._cache.items()
        }
        self._backing_file.parent.mkdir(parents=True, exist_ok=True)
        self._backing_file.write_text(
            json.dumps(serializable, indent=2, default=repr), encoding="utf-8"
        )

    def _load_disk(self) -> None:
        if self._backing_file is None or not self._backing_file.is_file():
            return
        raw = json.loads(self._backing_file.read_text(encoding="utf-8"))
        for digest, item in raw.items():
            r = item["record"]
            rec = ProvenanceRecord(
                digest=str(r["digest"]),
                fn_name=str(r["fn_name"]),
                version=str(r["version"]),
                inputs_summary=str(r["inputs_summary"]),
                parent_digests=tuple(str(p) for p in r.get("parent_digests", [])),
                created_at=str(r["created_at"]),
                duration_us=float(r["duration_us"]),
                cache_hit=False,
                value_summary=str(r["value_summary"]),
            )
            self._cache[str(digest)] = (item["value"], rec)

    def eval_cached(
        self,
        fn_name: str,
        fn: Callable[[], T],
        *,
        inputs: Any,
        version: str = "v1",
        parent_digests: tuple[str, ...] = (),
    ) -> tuple[T, ProvenanceRecord]:
        """Evaluate ``fn`` with SHA-256 content-addressed memoization & provenance."""
        digest = compute_digest(fn_name, version, inputs, parent_digests)
        cached = self._cache.get(digest)
        now_iso = dt.datetime.now(dt.timezone.utc).isoformat()
        if cached is not None:
            val, orig = cached
            self.hits += 1
            hit_rec = ProvenanceRecord(
                digest=digest,
                fn_name=fn_name,
                version=version,
                inputs_summary=orig.inputs_summary,
                parent_digests=parent_digests,
                created_at=now_iso,
                duration_us=0.0,
                cache_hit=True,
                value_summary=orig.value_summary,
            )
            self._record_event(hit_rec)
            return val, hit_rec

        t0 = time.perf_counter_ns()
        result = fn()
        dur_us = (time.perf_counter_ns() - t0) / 1000.0
        self.misses += 1
        rec = ProvenanceRecord(
            digest=digest,
            fn_name=fn_name,
            version=version,
            inputs_summary=_canonical_json(inputs)[:64],
            parent_digests=parent_digests,
            created_at=now_iso,
            duration_us=dur_us,
            cache_hit=False,
            value_summary=repr(result)[:64],
        )
        self._cache[digest] = (result, rec)
        self._record_event(rec)
        if self._backing_file is not None:
            self._save_disk()
        return result, rec

    def clear(self) -> None:
        self._cache.clear()
        self._history.clear()
        self.hits = 0
        self.misses = 0


def memento_map(
    state: State,
    store: MementoStore,
    child: Incr[T],
    fn: Callable[[T], U],
    *,
    name: str,
    version: str = "v1",
    cutoff: Cutoff[U] | None = None,
) -> Incr[U]:
    """Lift a unary transform into a ``stabilize`` node backed by :class:`MementoStore`."""

    def _wrapped(x: T) -> U:
        val, _rec = store.eval_cached(name, lambda: fn(x), inputs=[x], version=version)
        return val

    return state.map(child, _wrapped, cutoff=cutoff, label=f"memento:{name}@{version}")


def memento_map2(
    state: State,
    store: MementoStore,
    left: Incr[T],
    right: Incr[U],
    fn: Callable[[T, U], V],
    *,
    name: str,
    version: str = "v1",
    cutoff: Cutoff[V] | None = None,
) -> Incr[V]:
    """Lift a binary transform into a ``stabilize`` node backed by :class:`MementoStore`."""

    def _wrapped(a: T, b: U) -> V:
        val, _rec = store.eval_cached(name, lambda: fn(a, b), inputs=[a, b], version=version)
        return val

    return state.map2(left, right, _wrapped, cutoff=cutoff, label=f"memento:{name}@{version}")


# ---------------------------------------------------------------------------
# FastFreeze-Inspired Deterministic Checkpoint & Time-Travel Restore
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FastFreezeCheckpoint:
    """Cryptographically sealed snapshot of live ``stabilize`` input state."""

    checkpoint_id: str
    label: str
    created_at: str
    stabilization_num: int
    clock_now: float | None
    vars_snapshot: dict[str, Any]
    digest: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "label": self.label,
            "created_at": self.created_at,
            "stabilization_num": self.stabilization_num,
            "clock_now": self.clock_now,
            "vars_snapshot": dict(self.vars_snapshot),
            "digest": self.digest,
            "metadata": dict(self.metadata),
        }


class CheckpointManager:
    """Deterministic checkpoint/restore controller inspired by ``twosigma/fastfreeze``."""

    def __init__(
        self,
        state: State,
        tracked_vars: Mapping[str, Var[Any]],
        *,
        clock: Clock | None = None,
    ) -> None:
        self._state = state
        self._vars: dict[str, Var[Any]] = dict(tracked_vars)
        self._clock = clock
        self._checkpoints: dict[str, FastFreezeCheckpoint] = {}
        self._order: list[str] = []
        self._seq = 0

    @property
    def checkpoints(self) -> list[FastFreezeCheckpoint]:
        return [self._checkpoints[cid] for cid in self._order]

    def freeze(
        self,
        label: str = "checkpoint",
        *,
        metadata: dict[str, Any] | None = None,
    ) -> FastFreezeCheckpoint:
        """Seal the current ``Var`` and optional ``Clock`` state into an immutable checkpoint."""
        self._seq += 1
        cid = f"ff-{self._seq:03d}"
        snap = {k: v.value for k, v in self._vars.items()}
        clk_now = self._clock.now if self._clock is not None else None
        digest = compute_digest(
            "fastfreeze",
            "v1",
            {"vars": snap, "clock": clk_now, "stab": self._state.stabilization_num},
        )
        cp = FastFreezeCheckpoint(
            checkpoint_id=cid,
            label=label.strip()[:40] or cid,
            created_at=dt.datetime.now(dt.timezone.utc).isoformat(),
            stabilization_num=self._state.stabilization_num,
            clock_now=clk_now,
            vars_snapshot=snap,
            digest=digest,
            metadata=dict(metadata or {}),
        )
        self._checkpoints[cid] = cp
        self._order.append(cid)
        return cp

    def _format_vars(self, vars_map: Mapping[str, Any]) -> str:
        return "\n".join(f"{k}: {vars_map[k]}" for k in sorted(vars_map.keys()))

    def restore(self, checkpoint_id: str) -> tuple[FastFreezeCheckpoint, str]:
        """Restore tracked ``Var`` values from ``checkpoint_id``, stabilize, and return diff."""
        cp = self._checkpoints.get(checkpoint_id)
        if cp is None:
            raise KeyError(f"Unknown checkpoint_id: {checkpoint_id!r}")
        before_text = self._format_vars({k: v.value for k, v in self._vars.items()})
        for name, val in cp.vars_snapshot.items():
            if name in self._vars:
                self._vars[name].set(val)
        self._state.stabilize()
        self._state.check_invariants()
        after_text = self._format_vars({k: v.value for k, v in self._vars.items()})
        diff = format_patdiff(
            before_text,
            after_text,
            old_label="pre-restore",
            new_label=f"restored:{cp.checkpoint_id}",
        )
        return cp, diff

    def diff_checkpoints(self, old_id: str, new_id: str) -> str:
        """Compute a Patience Diff between two sealed FastFreeze checkpoints."""
        old_cp = self._checkpoints.get(old_id)
        new_cp = self._checkpoints.get(new_id)
        if old_cp is None or new_cp is None:
            raise KeyError("Both checkpoint IDs must exist")
        return format_patdiff(
            self._format_vars(old_cp.vars_snapshot),
            self._format_vars(new_cp.vars_snapshot),
            old_label=old_cp.checkpoint_id,
            new_label=new_cp.checkpoint_id,
        )


__all__ = [
    "CheckpointManager",
    "FastFreezeCheckpoint",
    "MementoStore",
    "ProvenanceRecord",
    "compute_digest",
    "memento_map",
    "memento_map2",
]
