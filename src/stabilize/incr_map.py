"""Diff-propagating incremental maps modeled after Jane Street's ``incr_map``.

Instead of recomputing or copying entire dictionaries on every stabilization
($O(N)$), ``MapVar`` and ``IncrMap`` track dirty keys in $O(1)$ and propagate
compact ``MapDiff`` deltas (``added``, ``removed``, ``updated``) through
derived maps, joins, subranges, secondary indices, and folds in $O(|\\Delta|)$
time while preserving 100% glitch-freedom via the underlying ``State`` DAG.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Generic, TypeVar, cast

from stabilize.cutoff import Cutoff
from stabilize.engine import Incr, Observer, State, Var

K = TypeVar("K")
K2 = TypeVar("K2")
V = TypeVar("V")
V2 = TypeVar("V2")
W = TypeVar("W")
Acc = TypeVar("Acc")


class _MissingType:
    pass


_MISSING: Any = _MissingType()


@dataclass(frozen=True, slots=True)
class MapDiff(Generic[K, V]):
    """Exact delta between two consecutive map versions."""

    added: dict[K, V]
    removed: dict[K, V]
    updated: dict[K, tuple[V, V]]  # key -> (old_value, new_value)

    @property
    def is_empty(self) -> bool:
        return not self.added and not self.removed and not self.updated

    @property
    def change_count(self) -> int:
        return len(self.added) + len(self.removed) + len(self.updated)


@dataclass(frozen=True, slots=True)
class _MapEnvelope(Generic[K, V]):
    """Internal versioned map reference + last-step diff carried through an ``Incr`` node."""

    version: int
    data: Mapping[K, V]
    diff: MapDiff[K, V]


def _empty_diff() -> MapDiff[Any, Any]:
    return MapDiff(added={}, removed={}, updated={})


def _full_diff(data: Mapping[K, V]) -> MapDiff[K, V]:
    return MapDiff(added=dict(data), removed={}, updated={})


class MapVar(Generic[K, V]):
    """Mutable map variable that coalesces key mutations into true $O(|\\Delta|)$ diffs.

    Each ``set()`` / ``remove()`` / ``update()`` operates in $O(1)$ per touched
    key with zero full-map copies; during ``state.stabilize()``, only the keys
    touched since the previous stabilization are inspected to produce a single
    coalesced ``MapDiff``.
    """

    def __init__(
        self,
        state: State,
        initial: Mapping[K, V] | None = None,
        *,
        label: str = "",
    ) -> None:
        self._state: State = state
        self._data: dict[K, V] = dict(initial) if initial is not None else {}
        self._proxy: Mapping[K, V] = MappingProxyType(self._data)
        self._dirty_keys: dict[K, Any] = {}
        self._gen: int = 0
        self._scheduled_bump: bool = False
        self._committed_version: int = 0
        self._last_envelope: _MapEnvelope[K, V] | None = None

        self._gen_var: Var[int] = state.var(
            0,
            cutoff=Cutoff.equal(),
            label=f"{label}:gen" if label else "MapVar:gen",
        )

        def _commit(_gen: int) -> _MapEnvelope[K, V]:
            self._scheduled_bump = False
            if self._committed_version == 0:
                self._dirty_keys.clear()
                self._committed_version = 1
                env = _MapEnvelope(
                    version=1,
                    data=self._proxy,
                    diff=_full_diff(self._data),
                )
                self._last_envelope = env
                return env

            added: dict[K, V] = {}
            removed: dict[K, V] = {}
            updated: dict[K, tuple[V, V]] = {}
            dirty = self._dirty_keys
            data = self._data

            for k, orig in dirty.items():
                in_now = k in data
                if orig is _MISSING and in_now:
                    added[k] = data[k]
                elif orig is not _MISSING and not in_now:
                    removed[k] = orig
                elif orig is not _MISSING and in_now:
                    new_v = data[k]
                    if orig != new_v:
                        updated[k] = (orig, new_v)
            dirty.clear()

            diff = MapDiff(added=added, removed=removed, updated=updated)
            if diff.is_empty and self._last_envelope is not None:
                return self._last_envelope

            self._committed_version += 1
            env = _MapEnvelope(
                version=self._committed_version,
                data=self._proxy,
                diff=diff,
            )
            self._last_envelope = env
            return env

        envelope_node = state.map(
            self._gen_var.watch(),
            _commit,
            cutoff=Cutoff.of_equal(lambda a, b: a.version == b.version, name="map_version"),
            label=label or "MapVar",
        )
        self._incr_map: IncrMap[K, V] = IncrMap(state, envelope_node)

    @property
    def state(self) -> State:
        return self._state

    @property
    def data(self) -> Mapping[K, V]:
        """Read-only view of the current map contents."""
        return self._proxy

    def __len__(self) -> int:
        return len(self._data)

    def __contains__(self, key: K) -> bool:
        return key in self._data

    def __getitem__(self, key: K) -> V:
        return self._data[key]

    def get(self, key: K, default: V | None = None) -> V | None:
        return self._data.get(key, default)

    def watch(self) -> IncrMap[K, V]:
        """Return the ``IncrMap[K, V]`` view of this mutable map."""
        return self._incr_map

    def _bump(self) -> None:
        if not self._scheduled_bump:
            self._scheduled_bump = True
            self._gen += 1
            self._gen_var.set(self._gen)

    def set(self, key: K, value: V) -> None:
        """Insert or update ``key`` to ``value`` in $O(1)$."""
        if key not in self._dirty_keys:
            self._dirty_keys[key] = self._data.get(key, _MISSING)
        self._data[key] = value
        self._bump()

    def remove(self, key: K) -> bool:
        """Delete ``key`` if present in $O(1)$; returns ``True`` if removed."""
        if key not in self._data:
            return False
        if key not in self._dirty_keys:
            self._dirty_keys[key] = self._data[key]
        del self._data[key]
        self._bump()
        return True

    def update(self, items: Mapping[K, V]) -> None:
        """Batch-insert or update multiple keys in $O(|\\Delta|)$."""
        if not items:
            return
        dirty = self._dirty_keys
        data = self._data
        for k, v in items.items():
            if k not in dirty:
                dirty[k] = data.get(k, _MISSING)
            data[k] = v
        self._bump()

    def clear(self) -> None:
        """Remove all keys from the map."""
        if not self._data:
            return
        dirty = self._dirty_keys
        for k, v in self._data.items():
            if k not in dirty:
                dirty[k] = v
        self._data.clear()
        self._bump()


class IncrMap(Generic[K, V]):
    """Incremental mapping supporting $O(|\\Delta|)$ derived transformations and folds."""

    __slots__ = ("_envelope", "_state")

    def __init__(self, state: State, envelope: Incr[_MapEnvelope[K, V]]) -> None:
        self._state: State = state
        self._envelope: Incr[_MapEnvelope[K, V]] = envelope

    @property
    def state(self) -> State:
        return self._state

    def as_incr(self, *, label: str = "") -> Incr[dict[K, V]]:
        """Expose a materialized dictionary copy as a regular ``Incr[dict[K, V]]``."""
        return self._state.map(
            self._envelope,
            lambda env: dict(env.data),
            cutoff=Cutoff.never(),
            label=label or "IncrMap.as_incr",
        )

    def observe(self) -> Observer[dict[K, V]]:
        """Observe the materialized dictionary snapshot of this ``IncrMap``."""
        return self.as_incr().observe()

    def diff_incr(self, *, label: str = "") -> Incr[MapDiff[K, V]]:
        """Expose the last-cycle ``MapDiff[K, V]`` as an ``Incr`` node."""
        return self._state.map(
            self._envelope,
            lambda env: env.diff,
            cutoff=Cutoff.identity(),
            label=label or "IncrMap.diff",
        )

    def length(self, *, label: str = "") -> Incr[int]:
        """Incremental map cardinality maintained in $O(1)$."""
        return self._state.map(
            self._envelope,
            lambda env: len(env.data),
            cutoff=Cutoff.equal(),
            label=label or "IncrMap.length",
        )

    def keys(self, *, label: str = "") -> Incr[frozenset[K]]:
        """Incremental key set, cutting off downstream work when only values change."""
        last_version = -1
        current_keys: set[K] = set()
        current_frozen: frozenset[K] = frozenset()

        def _step(env: _MapEnvelope[K, V]) -> frozenset[K]:
            nonlocal last_version, current_keys, current_frozen
            if last_version != -1 and env.version == last_version + 1:
                if not env.diff.added and not env.diff.removed:
                    last_version = env.version
                    return current_frozen
                current_keys.difference_update(env.diff.removed)
                current_keys.update(env.diff.added)
                current_frozen = frozenset(current_keys)
            else:
                current_keys = set(env.data)
                current_frozen = frozenset(current_keys)
            last_version = env.version
            return current_frozen

        return self._state.map(
            self._envelope,
            _step,
            cutoff=Cutoff.identity(),
            label=label or "IncrMap.keys",
        )

    def lookup(
        self,
        key: K,
        *,
        default: V | None = None,
        cutoff: Cutoff[V | None] | None = None,
        label: str = "",
    ) -> Incr[V | None]:
        """Watch a single ``key`` in $O(1)$ per stabilization without scanning the map."""
        return self._state.map(
            self._envelope,
            lambda env: env.data.get(key, default),
            cutoff=cutoff if cutoff is not None else Cutoff.equal(),
            label=label or f"IncrMap.lookup({key!r})",
        )

    def map_values(
        self,
        fn: Callable[[K, V], V2],
        *,
        label: str = "",
    ) -> IncrMap[K, V2]:
        """Transform map values in $O(|\\Delta|)$, invoking ``fn`` only for changed keys."""
        last_in_version = -1
        out_version = 0
        out_data: dict[K, V2] = {}
        out_proxy: Mapping[K, V2] = MappingProxyType(out_data)

        def _step(env: _MapEnvelope[K, V]) -> _MapEnvelope[K, V2]:
            nonlocal last_in_version, out_version, out_data, out_proxy
            added: dict[K, V2] = {}
            removed: dict[K, V2] = {}
            updated: dict[K, tuple[V2, V2]] = {}

            if last_in_version != -1 and env.version == last_in_version + 1:
                d = env.diff
                for k in d.removed:
                    if k in out_data:
                        removed[k] = out_data.pop(k)
                for k, v in d.added.items():
                    nv = fn(k, v)
                    out_data[k] = nv
                    added[k] = nv
                for k, (_ov, nv_in) in d.updated.items():
                    old_out = out_data[k]
                    new_out = fn(k, nv_in)
                    if new_out != old_out:
                        out_data[k] = new_out
                        updated[k] = (old_out, new_out)
            else:
                out_data = {k: fn(k, v) for k, v in env.data.items()}
                out_proxy = MappingProxyType(out_data)
                added = dict(out_data)

            last_in_version = env.version
            diff = MapDiff(added=added, removed=removed, updated=updated)
            if diff.is_empty and out_version > 0:
                return _MapEnvelope(version=out_version, data=out_proxy, diff=_empty_diff())
            out_version += 1
            return _MapEnvelope(version=out_version, data=out_proxy, diff=diff)

        node = self._state.map(
            self._envelope,
            _step,
            cutoff=Cutoff.of_equal(lambda a, b: a.version == b.version, name="map_version"),
            label=label or "IncrMap.map_values",
        )
        return IncrMap(self._state, node)

    def filter_map(
        self,
        fn: Callable[[K, V], V2 | None],
        *,
        label: str = "",
    ) -> IncrMap[K, V2]:
        """Filter and transform entries in $O(|\\Delta|)$; returning ``None`` excludes a key."""
        last_in_version = -1
        out_version = 0
        out_data: dict[K, V2] = {}
        out_proxy: Mapping[K, V2] = MappingProxyType(out_data)

        def _step(env: _MapEnvelope[K, V]) -> _MapEnvelope[K, V2]:
            nonlocal last_in_version, out_version, out_data, out_proxy
            added: dict[K, V2] = {}
            removed: dict[K, V2] = {}
            updated: dict[K, tuple[V2, V2]] = {}

            if last_in_version != -1 and env.version == last_in_version + 1:
                d = env.diff
                for k in d.removed:
                    if k in out_data:
                        removed[k] = out_data.pop(k)
                for k, v in d.added.items():
                    mapped = fn(k, v)
                    if mapped is not None:
                        out_data[k] = mapped
                        added[k] = mapped
                for k, (_ov, nv_in) in d.updated.items():
                    mapped = fn(k, nv_in)
                    had_old = k in out_data
                    if had_old and mapped is None:
                        removed[k] = out_data.pop(k)
                    elif not had_old and mapped is not None:
                        out_data[k] = mapped
                        added[k] = mapped
                    elif had_old and mapped is not None:
                        old_out = out_data[k]
                        if mapped != old_out:
                            out_data[k] = mapped
                            updated[k] = (old_out, mapped)
            else:
                out_data = {}
                for k, v in env.data.items():
                    mapped = fn(k, v)
                    if mapped is not None:
                        out_data[k] = mapped
                out_proxy = MappingProxyType(out_data)
                added = dict(out_data)

            last_in_version = env.version
            diff = MapDiff(added=added, removed=removed, updated=updated)
            if diff.is_empty and out_version > 0:
                return _MapEnvelope(version=out_version, data=out_proxy, diff=_empty_diff())
            out_version += 1
            return _MapEnvelope(version=out_version, data=out_proxy, diff=diff)

        node = self._state.map(
            self._envelope,
            _step,
            cutoff=Cutoff.of_equal(lambda a, b: a.version == b.version, name="map_version"),
            label=label or "IncrMap.filter_map",
        )
        return IncrMap(self._state, node)

    def merge(
        self,
        other: IncrMap[K, V2],
        fn: Callable[[K, V | None, V2 | None], W | None],
        *,
        label: str = "",
    ) -> IncrMap[K, W]:
        """Incrementally merge two maps in $O(|\\Delta_L| + |\\Delta_R|)$.

        ``fn(key, left_opt, right_opt)`` returns the merged value or ``None`` to omit.
        """
        if other._state is not self._state:
            raise ValueError("Cannot merge IncrMaps from different State instances")
        last_l = -1
        last_r = -1
        out_version = 0
        out_data: dict[K, W] = {}
        out_proxy: Mapping[K, W] = MappingProxyType(out_data)

        def _step(
            left: _MapEnvelope[K, V], right: _MapEnvelope[K, V2]
        ) -> _MapEnvelope[K, W]:
            nonlocal last_l, last_r, out_version, out_data, out_proxy
            added: dict[K, W] = {}
            removed: dict[K, W] = {}
            updated: dict[K, tuple[W, W]] = {}

            l_inc = last_l != -1 and (
                left.version == last_l or left.version == last_l + 1
            )
            r_inc = last_r != -1 and (
                right.version == last_r or right.version == last_r + 1
            )

            if l_inc and r_inc:
                touched: set[K] = set()
                if left.version == last_l + 1:
                    touched.update(left.diff.added)
                    touched.update(left.diff.removed)
                    touched.update(left.diff.updated)
                if right.version == last_r + 1:
                    touched.update(right.diff.added)
                    touched.update(right.diff.removed)
                    touched.update(right.diff.updated)
                for k in touched:
                    lv = left.data.get(k)
                    rv = right.data.get(k)
                    merged = None if (lv is None and rv is None) else fn(k, lv, rv)
                    had_old = k in out_data
                    if had_old and merged is None:
                        removed[k] = out_data.pop(k)
                    elif not had_old and merged is not None:
                        out_data[k] = merged
                        added[k] = merged
                    elif had_old and merged is not None:
                        old_out = out_data[k]
                        if merged != old_out:
                            out_data[k] = merged
                            updated[k] = (old_out, merged)
            else:
                out_data = {}
                all_keys = set(left.data) | set(right.data)
                for k in all_keys:
                    merged = fn(k, left.data.get(k), right.data.get(k))
                    if merged is not None:
                        out_data[k] = merged
                out_proxy = MappingProxyType(out_data)
                added = dict(out_data)

            last_l = left.version
            last_r = right.version
            diff = MapDiff(added=added, removed=removed, updated=updated)
            if diff.is_empty and out_version > 0:
                return _MapEnvelope(version=out_version, data=out_proxy, diff=_empty_diff())
            out_version += 1
            return _MapEnvelope(version=out_version, data=out_proxy, diff=diff)

        node = self._state.map2(
            self._envelope,
            other._envelope,
            _step,
            cutoff=Cutoff.of_equal(lambda a, b: a.version == b.version, name="map_version"),
            label=label or "IncrMap.merge",
        )
        return IncrMap(self._state, node)

    def unordered_fold(
        self,
        *,
        init: Acc,
        add: Callable[[Acc, K, V], Acc],
        remove: Callable[[Acc, K, V], Acc],
        update: Callable[[Acc, K, V, V], Acc] | None = None,
        full_compute_every_n_changes: int | None = None,
        cutoff: Cutoff[Acc] | None = None,
        label: str = "",
    ) -> Incr[Acc]:
        """Incrementally aggregate map entries in $O(|\\Delta|)$ time.

        Supports optional ``full_compute_every_n_changes`` to periodically reset
        accumulated floating-point rounding drift.
        """
        last_version = -1
        acc: Acc = init
        changes_since_full = 0

        def _step(env: _MapEnvelope[K, V]) -> Acc:
            nonlocal last_version, acc, changes_since_full
            can_inc = last_version != -1 and env.version == last_version + 1
            if can_inc:
                d = env.diff
                changes_since_full += d.change_count
                if (
                    full_compute_every_n_changes is not None
                    and changes_since_full >= full_compute_every_n_changes
                ):
                    can_inc = False

            if can_inc:
                d = env.diff
                for k, old_v in d.removed.items():
                    acc = remove(acc, k, old_v)
                for k, new_v in d.added.items():
                    acc = add(acc, k, new_v)
                for k, (old_v, new_v) in d.updated.items():
                    if update is not None:
                        acc = update(acc, k, old_v, new_v)
                    else:
                        acc = add(remove(acc, k, old_v), k, new_v)
            else:
                acc = init
                for k, v in env.data.items():
                    acc = add(acc, k, v)
                changes_since_full = 0

            last_version = env.version
            return acc

        return self._state.map(
            self._envelope,
            _step,
            cutoff=cutoff if cutoff is not None else Cutoff.equal(),
            label=label or "IncrMap.unordered_fold",
        )

    def subrange(
        self,
        bounds: Incr[tuple[K | None, K | None]] | Incr[tuple[K, K]],
        *,
        label: str = "",
    ) -> IncrMap[K, V]:
        """Incrementally maintain the slice of keys ``lo <= k <= hi`` (for comparable keys)."""
        sorted_keys: list[Any] = []
        last_map_version = -1
        out_version = 0
        out_data: dict[K, V] = {}
        out_proxy: Mapping[K, V] = MappingProxyType(out_data)

        def _step(
            env: _MapEnvelope[K, V], bnd: tuple[K | None, K | None] | tuple[K, K]
        ) -> _MapEnvelope[K, V]:
            nonlocal sorted_keys, last_map_version, out_version, out_data, out_proxy
            lo, hi = bnd
            added: dict[K, V] = {}
            removed: dict[K, V] = {}
            updated: dict[K, tuple[V, V]] = {}

            if last_map_version != -1 and env.version == last_map_version + 1:
                for k in env.diff.removed:
                    idx = bisect_left(sorted_keys, cast(Any, k))
                    if idx < len(sorted_keys) and sorted_keys[idx] == k:
                        sorted_keys.pop(idx)
                for k in env.diff.added:
                    idx = bisect_left(sorted_keys, cast(Any, k))
                    sorted_keys.insert(idx, k)
            elif env.version != last_map_version:
                sorted_keys = sorted(cast(Any, env.data.keys()))

            start = 0 if lo is None else bisect_left(sorted_keys, cast(Any, lo))
            end = len(sorted_keys) if hi is None else bisect_right(sorted_keys, cast(Any, hi))
            desired_keys = sorted_keys[start:end]
            desired_set = set(desired_keys)

            for k in list(out_data):
                if k not in desired_set:
                    removed[k] = out_data.pop(k)
            for k in desired_keys:
                v = env.data[k]
                if k not in out_data:
                    out_data[k] = v
                    added[k] = v
                elif out_data[k] != v:
                    old_v = out_data[k]
                    out_data[k] = v
                    updated[k] = (old_v, v)

            last_map_version = env.version
            diff = MapDiff(added=added, removed=removed, updated=updated)
            if diff.is_empty and out_version > 0:
                return _MapEnvelope(version=out_version, data=out_proxy, diff=_empty_diff())
            out_version += 1
            return _MapEnvelope(version=out_version, data=out_proxy, diff=diff)

        bounds_node: Incr[tuple[K | None, K | None]] = bounds  # type: ignore[assignment]
        node = self._state.map2(
            self._envelope,
            bounds_node,
            _step,
            cutoff=Cutoff.of_equal(lambda a, b: a.version == b.version, name="map_version"),
            label=label or "IncrMap.subrange",
        )
        return IncrMap(self._state, node)

    def index_by(
        self,
        key_fn: Callable[[K, V], K2],
        *,
        label: str = "",
    ) -> IncrMap[K2, dict[K, V]]:
        """Incrementally maintain a secondary index grouping entries by ``key_fn(k, v)``."""
        last_in_version = -1
        out_version = 0
        key_to_group: dict[K, K2] = {}
        groups: dict[K2, dict[K, V]] = {}
        out_snapshots: dict[K2, dict[K, V]] = {}
        out_proxy: Mapping[K2, dict[K, V]] = MappingProxyType(out_snapshots)

        def _step(env: _MapEnvelope[K, V]) -> _MapEnvelope[K2, dict[K, V]]:
            nonlocal last_in_version, out_version, key_to_group, groups, out_snapshots, out_proxy
            touched_groups: set[K2] = set()

            if last_in_version != -1 and env.version == last_in_version + 1:
                d = env.diff
                for k in d.removed:
                    old_g = key_to_group.pop(k, None)
                    if old_g is not None:
                        touched_groups.add(old_g)
                        groups[old_g].pop(k, None)
                        if not groups[old_g]:
                            del groups[old_g]
                for k, v in d.added.items():
                    g = key_fn(k, v)
                    touched_groups.add(g)
                    key_to_group[k] = g
                    groups.setdefault(g, {})[k] = v
                for k, (_ov, nv) in d.updated.items():
                    old_g = key_to_group[k]
                    new_g = key_fn(k, nv)
                    if old_g != new_g:
                        touched_groups.add(old_g)
                        touched_groups.add(new_g)
                        groups[old_g].pop(k, None)
                        if not groups[old_g]:
                            del groups[old_g]
                        key_to_group[k] = new_g
                        groups.setdefault(new_g, {})[k] = nv
                    else:
                        touched_groups.add(old_g)
                        groups[old_g][k] = nv

                added: dict[K2, dict[K, V]] = {}
                removed: dict[K2, dict[K, V]] = {}
                updated: dict[K2, tuple[dict[K, V], dict[K, V]]] = {}
                for g in touched_groups:
                    before = out_snapshots.get(g)
                    after = dict(groups[g]) if g in groups else None
                    if before is None and after is not None:
                        out_snapshots[g] = after
                        added[g] = after
                    elif before is not None and after is None:
                        removed[g] = out_snapshots.pop(g)
                    elif before is not None and after is not None and before != after:
                        out_snapshots[g] = after
                        updated[g] = (before, after)
            else:
                key_to_group = {}
                groups = {}
                for k, v in env.data.items():
                    g = key_fn(k, v)
                    key_to_group[k] = g
                    groups.setdefault(g, {})[k] = v
                out_snapshots = {g: dict(bucket) for g, bucket in groups.items()}
                out_proxy = MappingProxyType(out_snapshots)
                added = dict(out_snapshots)
                removed = {}
                updated = {}

            last_in_version = env.version
            diff = MapDiff(added=added, removed=removed, updated=updated)
            if diff.is_empty and out_version > 0:
                return _MapEnvelope(version=out_version, data=out_proxy, diff=_empty_diff())
            out_version += 1
            return _MapEnvelope(version=out_version, data=out_proxy, diff=diff)

        node = self._state.map(
            self._envelope,
            _step,
            cutoff=Cutoff.of_equal(lambda a, b: a.version == b.version, name="map_version"),
            label=label or "IncrMap.index_by",
        )
        return IncrMap(self._state, node)


__all__ = ["IncrMap", "MapDiff", "MapVar"]
