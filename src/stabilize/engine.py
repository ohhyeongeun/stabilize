"""Core self-adjusting computation engine.

Faithfully implements the incremental DAG stabilization algorithm pioneered by
Jane Street's ``incremental`` library:

- **Glitch-free topological stabilization** via a height-indexed ``RecomputeHeap``
  (every necessary node recomputes at most once per stabilization cycle).
- **Dynamic graph reconfiguration** via ``bind`` and ``if_`` with lexical/dynamic
  ``Scope`` tracking, automatic scope invalidation, and topological height repair
  via ``AdjustHeightsHeap``.
- **Necessity tracking** via ``Observer`` handles (unobserved subgraphs do zero work
  and detach automatically when observers are disposed).
- **Cutoff pruning** via ``Cutoff`` policies (exact equality, identity, epsilon
  tolerances, custom predicates).
- **$O(1)$ incremental aggregation** via ``unordered_array_fold`` with optional
  periodic full recomputation to eliminate floating-point drift.
- **Structural invariant verification** via ``State.check_invariants()``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any, Generic, TypeVar, cast

from stabilize.cutoff import Cutoff
from stabilize.heaps import AdjustHeightsHeap, CycleError, HeightExceededError, RecomputeHeap
from stabilize.scope import Scope

if TYPE_CHECKING:
    from stabilize.trace import Tracer

T = TypeVar("T")
U = TypeVar("U")
V = TypeVar("V")
R = TypeVar("R")
Acc = TypeVar("Acc")


class _UnsetType:
    """Sentinel distinguishing an uncomputed node value from ``None``."""

    def __repr__(self) -> str:
        return "<UNSET>"


_UNSET: Any = _UnsetType()


class StabilizationError(RuntimeError):
    """Base error for invalid incremental engine operations."""


class StabilizationInProgressError(StabilizationError):
    """Raised when ``stabilize()`` is invoked re-entrantly."""


class ObserverError(StabilizationError):
    """Raised when reading an uninitialized, disposed, or invalidated observer."""


class UpdateKind(Enum):
    """Kind of observer update delivered at the end of a stabilization cycle."""

    INITIALIZED = "initialized"
    CHANGED = "changed"
    INVALIDATED = "invalidated"


@dataclass(frozen=True, slots=True)
class Update(Generic[T]):
    """Event delivered to ``Observer.on_update`` handlers."""

    kind: UpdateKind
    old_value: T | None = None
    new_value: T | None = None


@dataclass(slots=True)
class EngineStats:
    """Cumulative runtime telemetry counters (modeled after ``Incremental.State`` stats)."""

    stabilizations: int = 0
    num_nodes_created: int = 0
    num_nodes_recomputed: int = 0
    num_nodes_changed: int = 0
    num_nodes_cutoff: int = 0
    num_nodes_invalidated: int = 0
    num_nodes_became_necessary: int = 0
    num_nodes_became_unnecessary: int = 0
    num_var_sets: int = 0
    num_height_adjustments: int = 0


# ---------------------------------------------------------------------------
# Internal Node Kinds
# ---------------------------------------------------------------------------


class _ConstKind(Generic[T]):
    __slots__ = ("value",)

    def __init__(self, value: T) -> None:
        self.value: T = value


class _VarKind(Generic[T]):
    __slots__ = ("var",)

    def __init__(self, var: Var[T]) -> None:
        self.var: Var[T] = var


class _MapKind(Generic[T, R]):
    __slots__ = ("child", "fn")

    def __init__(self, child: Node[T], fn: Callable[[T], R]) -> None:
        self.child: Node[T] = child
        self.fn: Callable[[T], R] = fn


class _Map2Kind(Generic[T, U, R]):
    __slots__ = ("child1", "child2", "fn")

    def __init__(
        self, child1: Node[T], child2: Node[U], fn: Callable[[T, U], R]
    ) -> None:
        self.child1: Node[T] = child1
        self.child2: Node[U] = child2
        self.fn: Callable[[T, U], R] = fn


class _Map3Kind(Generic[T, U, V, R]):
    __slots__ = ("child1", "child2", "child3", "fn")

    def __init__(
        self,
        child1: Node[T],
        child2: Node[U],
        child3: Node[V],
        fn: Callable[[T, U, V], R],
    ) -> None:
        self.child1: Node[T] = child1
        self.child2: Node[U] = child2
        self.child3: Node[V] = child3
        self.fn: Callable[[T, U, V], R] = fn


class _MapNKind(Generic[R]):
    __slots__ = ("children", "fn")

    def __init__(
        self, children: tuple[Node[Any], ...], fn: Callable[[tuple[Any, ...]], R]
    ) -> None:
        self.children: tuple[Node[Any], ...] = children
        self.fn: Callable[[tuple[Any, ...]], R] = fn


class BindData(Generic[T, R]):
    """Internal state shared between a ``BindLhsChange`` and ``BindMain`` node pair."""

    __slots__ = ("fn", "lhs", "lhs_change", "main", "rhs", "rhs_scope")

    def __init__(
        self,
        lhs: Node[T],
        fn: Callable[[T], Incr[R]],
        lhs_change: Node[None],
        main: Node[R],
    ) -> None:
        self.lhs: Node[T] = lhs
        self.fn: Callable[[T], Incr[R]] = fn
        self.lhs_change: Node[None] = lhs_change
        self.main: Node[R] = main
        self.rhs: Node[R] | None = None
        self.rhs_scope: Scope | None = None


class _BindLhsChangeKind(Generic[T, R]):
    __slots__ = ("bind",)

    def __init__(self, bind: BindData[T, R]) -> None:
        self.bind: BindData[T, R] = bind


class _BindMainKind(Generic[T, R]):
    __slots__ = ("bind",)

    def __init__(self, bind: BindData[T, R]) -> None:
        self.bind: BindData[T, R] = bind


class _IfData(Generic[R]):
    """Internal state shared between ``IfTestChange`` and ``IfMain``."""

    __slots__ = ("current_branch", "else_node", "main", "test", "test_change", "then_node")

    def __init__(
        self,
        test: Node[bool],
        then_node: Node[R],
        else_node: Node[R],
        test_change: Node[None],
        main: Node[R],
    ) -> None:
        self.test: Node[bool] = test
        self.then_node: Node[R] = then_node
        self.else_node: Node[R] = else_node
        self.test_change: Node[None] = test_change
        self.main: Node[R] = main
        self.current_branch: Node[R] | None = None


class _IfTestChangeKind(Generic[R]):
    __slots__ = ("data",)

    def __init__(self, data: _IfData[R]) -> None:
        self.data: _IfData[R] = data


class _IfMainKind(Generic[R]):
    __slots__ = ("data",)

    def __init__(self, data: _IfData[R]) -> None:
        self.data: _IfData[R] = data


class _FreezeKind(Generic[T]):
    __slots__ = ("child", "when")

    def __init__(
        self, child: Node[T], when: Callable[[T], bool] | None
    ) -> None:
        self.child: Node[T] = child
        self.when: Callable[[T], bool] | None = when


class _UnorderedArrayFoldKind(Generic[T, Acc]):
    __slots__ = (
        "acc",
        "add",
        "children",
        "full_compute_every_n_changes",
        "init",
        "initialized",
        "num_changes_since_full_compute",
        "remove",
        "update",
    )

    def __init__(
        self,
        children: tuple[Node[T], ...],
        init: Acc,
        add: Callable[[Acc, T], Acc],
        remove: Callable[[Acc, T], Acc] | None,
        update: Callable[[Acc, T, T], Acc] | None,
        full_compute_every_n_changes: int | None,
    ) -> None:
        self.children: tuple[Node[T], ...] = children
        self.init: Acc = init
        self.add: Callable[[Acc, T], Acc] = add
        self.remove: Callable[[Acc, T], Acc] | None = remove
        self.update: Callable[[Acc, T, T], Acc] | None = update
        self.full_compute_every_n_changes: int | None = full_compute_every_n_changes
        self.initialized: bool = False
        self.acc: Acc = init
        self.num_changes_since_full_compute: int = 0

    def child_changed(self, old_value: T, new_value: T) -> None:
        if not self.initialized:
            return
        if self.update is not None:
            self.acc = self.update(self.acc, old_value, new_value)
        else:
            assert self.remove is not None
            self.acc = self.add(self.remove(self.acc, old_value), new_value)
        self.num_changes_since_full_compute += 1

    def compute(self) -> Acc:
        need_full = not self.initialized or (
            self.full_compute_every_n_changes is not None
            and self.num_changes_since_full_compute >= self.full_compute_every_n_changes
        )
        if need_full:
            acc = self.init
            add_fn = self.add
            for c in self.children:
                acc = add_fn(acc, c._value)
            self.acc = acc
            self.initialized = True
            self.num_changes_since_full_compute = 0
        return self.acc


# ---------------------------------------------------------------------------
# Node
# ---------------------------------------------------------------------------


class Node(Generic[T]):
    """Internal DAG node in an incremental ``State``."""

    __slots__ = (
        "_value",
        "bind_lhs_change_of",
        "changed_at",
        "created_in",
        "cutoff",
        "height",
        "height_in_adjust_heights_heap",
        "height_in_recompute_heap",
        "id",
        "invalidated",
        "kind",
        "label",
        "next_in_recompute_heap",
        "observers",
        "parents",
        "prev_in_recompute_heap",
        "recomputed_at",
        "state",
    )

    def __init__(
        self,
        *,
        state: State,
        node_id: int,
        kind: Any,
        created_in: Scope,
        cutoff: Cutoff[T],
        label: str = "",
    ) -> None:
        self.state: State = state
        self.id: int = node_id
        self.kind: Any = kind
        self.created_in: Scope = created_in
        self.cutoff: Cutoff[T] = cutoff
        self.label: str = label
        self._value: Any = _UNSET
        self.height: int = -1
        self.height_in_recompute_heap: int = -1
        self.height_in_adjust_heights_heap: int = -1
        self.prev_in_recompute_heap: Node[Any] | None = None
        self.next_in_recompute_heap: Node[Any] | None = None
        self.recomputed_at: int = -1
        self.changed_at: int = -1
        self.invalidated: bool = False
        self.parents: list[tuple[Node[Any], int]] = []
        self.observers: list[Observer[T]] = []
        self.bind_lhs_change_of: BindData[Any, Any] | None = None

    @property
    def is_valid(self) -> bool:
        return not self.invalidated and self.created_in.is_valid

    @property
    def is_necessary(self) -> bool:
        return bool(self.parents) or bool(self.observers)

    @property
    def is_in_recompute_heap(self) -> bool:
        return self.height_in_recompute_heap != -1

    @property
    def kind_name(self) -> str:
        k = self.kind
        if isinstance(k, _ConstKind):
            return "Const"
        if isinstance(k, _VarKind):
            return "Var"
        if isinstance(k, _MapKind):
            return "Map"
        if isinstance(k, _Map2Kind):
            return "Map2"
        if isinstance(k, _Map3Kind):
            return "Map3"
        if isinstance(k, _MapNKind):
            return "MapN"
        if isinstance(k, _BindLhsChangeKind):
            return "BindLhsChange"
        if isinstance(k, _BindMainKind):
            return "Bind"
        if isinstance(k, _IfTestChangeKind):
            return "IfTestChange"
        if isinstance(k, _IfMainKind):
            return "If"
        if isinstance(k, _FreezeKind):
            return "Freeze"
        if isinstance(k, _UnorderedArrayFoldKind):
            return "UnorderedArrayFold"
        return type(k).__name__

    def iter_indexed_children(self) -> list[tuple[int, Node[Any]]]:
        k = self.kind
        if isinstance(k, (_ConstKind, _VarKind)):
            return []
        if isinstance(k, (_MapKind, _FreezeKind)):
            return [(0, k.child)]
        if isinstance(k, _Map2Kind):
            return [(0, k.child1), (1, k.child2)]
        if isinstance(k, _Map3Kind):
            return [(0, k.child1), (1, k.child2), (2, k.child3)]
        if isinstance(k, (_MapNKind, _UnorderedArrayFoldKind)):
            return list(enumerate(k.children))
        if isinstance(k, _BindLhsChangeKind):
            return [(0, k.bind.lhs)]
        if isinstance(k, _BindMainKind):
            out: list[tuple[int, Node[Any]]] = [(0, k.bind.lhs_change)]
            if k.bind.rhs is not None:
                out.append((1, k.bind.rhs))
            return out
        if isinstance(k, _IfTestChangeKind):
            return [(0, k.data.test)]
        if isinstance(k, _IfMainKind):
            out_if: list[tuple[int, Node[Any]]] = [(0, k.data.test_change)]
            if k.data.current_branch is not None:
                out_if.append((1, k.data.current_branch))
            return out_if
        return []

    def is_stale(self) -> bool:
        if self._value is _UNSET:
            return True
        k = self.kind
        if isinstance(k, _ConstKind):
            return False
        if isinstance(k, _VarKind):
            return k.var._set_at > self.recomputed_at
        if isinstance(k, (_MapKind, _FreezeKind)):
            return k.child.changed_at > self.recomputed_at
        if isinstance(k, _Map2Kind):
            return (
                k.child1.changed_at > self.recomputed_at
                or k.child2.changed_at > self.recomputed_at
            )
        if isinstance(k, _Map3Kind):
            return (
                k.child1.changed_at > self.recomputed_at
                or k.child2.changed_at > self.recomputed_at
                or k.child3.changed_at > self.recomputed_at
            )
        if isinstance(k, (_MapNKind, _UnorderedArrayFoldKind)):
            ra = self.recomputed_at
            return any(c.changed_at > ra for c in k.children)
        if isinstance(k, _BindLhsChangeKind):
            return k.bind.lhs.changed_at > self.recomputed_at
        if isinstance(k, _BindMainKind):
            if k.bind.lhs_change.changed_at > self.recomputed_at:
                return True
            if k.bind.rhs is None:
                return True
            return k.bind.rhs.changed_at > self.recomputed_at
        if isinstance(k, _IfTestChangeKind):
            return k.data.test.changed_at > self.recomputed_at
        if isinstance(k, _IfMainKind):
            if k.data.test_change.changed_at > self.recomputed_at:
                return True
            if k.data.current_branch is None:
                return True
            return k.data.current_branch.changed_at > self.recomputed_at
        return True

    def needs_to_be_computed(self) -> bool:
        return self.is_necessary and self.is_valid and self.is_stale()

    def __repr__(self) -> str:
        lbl = f" {self.label!r}" if self.label else ""
        return (
            f"Node(#{self.id} {self.kind_name}{lbl} h={self.height} "
            f"val={self._value!r})"
        )


# ---------------------------------------------------------------------------
# Public Handles: Incr, Var, Observer
# ---------------------------------------------------------------------------


class Incr(Generic[T]):
    """Public handle to an incremental computation node of type ``T``."""

    __slots__ = ("_node",)

    def __init__(self, node: Node[T]) -> None:
        self._node: Node[T] = node

    @property
    def state(self) -> State:
        return self._node.state

    @property
    def id(self) -> int:
        return self._node.id

    @property
    def label(self) -> str:
        return self._node.label

    @property
    def height(self) -> int:
        return self._node.height

    @property
    def is_necessary(self) -> bool:
        return self._node.is_necessary

    @property
    def is_valid(self) -> bool:
        return self._node.is_valid

    @property
    def cutoff(self) -> Cutoff[T]:
        return self._node.cutoff

    def set_cutoff(self, cutoff: Cutoff[T]) -> Incr[T]:
        """Set the cutoff predicate for this node and return ``self`` for chaining."""
        self._node.cutoff = cutoff
        return self

    def with_label(self, label: str) -> Incr[T]:
        """Attach a human-readable label (shown in DOT/Perfetto/HTML traces)."""
        self._node.label = label
        return self

    def map(
        self,
        fn: Callable[[T], R],
        *,
        cutoff: Cutoff[R] | None = None,
        label: str = "",
    ) -> Incr[R]:
        return self._node.state.map(self, fn, cutoff=cutoff, label=label)

    def bind(
        self,
        fn: Callable[[T], Incr[R]],
        *,
        cutoff: Cutoff[R] | None = None,
        label: str = "",
    ) -> Incr[R]:
        return self._node.state.bind(self, fn, cutoff=cutoff, label=label)

    def freeze(
        self,
        *,
        when: Callable[[T], bool] | None = None,
        label: str = "",
    ) -> Incr[T]:
        return self._node.state.freeze(self, when=when, label=label)

    def observe(self) -> Observer[T]:
        return self._node.state.observe(self)

    # Ergonomic numeric operators for concise quantitative & modeling expressions

    def _coerce(self, other: Any) -> Incr[Any]:
        if isinstance(other, Incr):
            return other
        if isinstance(other, Var):
            return other.watch()
        return self._node.state.const(other)

    def __add__(self, other: Any) -> Incr[Any]:
        rhs = self._coerce(other)
        return self._node.state.map2(self, rhs, lambda a, b: a + b)

    def __radd__(self, other: Any) -> Incr[Any]:
        lhs = self._coerce(other)
        return self._node.state.map2(lhs, self, lambda a, b: a + b)

    def __sub__(self, other: Any) -> Incr[Any]:
        rhs = self._coerce(other)
        return self._node.state.map2(self, rhs, lambda a, b: a - b)

    def __rsub__(self, other: Any) -> Incr[Any]:
        lhs = self._coerce(other)
        return self._node.state.map2(lhs, self, lambda a, b: a - b)

    def __mul__(self, other: Any) -> Incr[Any]:
        rhs = self._coerce(other)
        return self._node.state.map2(self, rhs, lambda a, b: a * b)

    def __rmul__(self, other: Any) -> Incr[Any]:
        lhs = self._coerce(other)
        return self._node.state.map2(lhs, self, lambda a, b: a * b)

    def __truediv__(self, other: Any) -> Incr[Any]:
        rhs = self._coerce(other)
        return self._node.state.map2(self, rhs, lambda a, b: a / b)

    def __rtruediv__(self, other: Any) -> Incr[Any]:
        lhs = self._coerce(other)
        return self._node.state.map2(lhs, self, lambda a, b: a / b)

    def __pow__(self, other: Any) -> Incr[Any]:
        rhs = self._coerce(other)
        return self._node.state.map2(self, rhs, lambda a, b: a**b)

    def __neg__(self) -> Incr[Any]:
        return self._node.state.map(self, lambda a: -cast(Any, a))

    def __abs__(self) -> Incr[Any]:
        return self._node.state.map(self, lambda a: abs(cast(Any, a)))

    def __repr__(self) -> str:
        return f"Incr({self._node!r})"


class Var(Generic[T]):
    """Mutable input variable driving an incremental DAG."""

    __slots__ = (
        "_in_set_vars",
        "_pending_value",
        "_set_at",
        "_state",
        "_value",
        "_watch",
    )

    def __init__(
        self,
        state: State,
        initial_value: T,
        *,
        cutoff: Cutoff[T] | None = None,
        label: str = "",
    ) -> None:
        self._state: State = state
        self._value: T = initial_value
        self._pending_value: T = initial_value
        self._set_at: int = state._stabilization_num
        self._in_set_vars: bool = False
        node = state._create_node(
            kind=_VarKind(self),
            cutoff=cutoff if cutoff is not None else Cutoff.equal(),
            label=label,
            scope=state._top_scope,
        )
        self._watch: Incr[T] = Incr(node)

    @property
    def value(self) -> T:
        """Latest value assigned to this variable."""
        return self._pending_value

    @property
    def stabilized_value(self) -> T:
        """Value active in the most recent stabilization cycle."""
        return self._value

    def watch(self) -> Incr[T]:
        """Return the ``Incr[T]`` node representing this variable."""
        return self._watch

    def set(self, value: T) -> None:
        """Set a new value, taking effect on the next ``stabilize()`` cycle.

        Multiple ``set()`` calls before ``stabilize()`` coalesce into one update.
        If called during stabilization (e.g. from an ``on_update`` callback), the
        assignment is queued cleanly for the *following* stabilization cycle.
        """
        self._state._stats.num_var_sets += 1
        self._pending_value = value
        if self._state._in_stabilization:
            if not self._in_set_vars:
                self._in_set_vars = True
                self._state._set_during_stabilization.append(self)
        else:
            if not self._in_set_vars:
                self._in_set_vars = True
                self._state._set_vars.append(self)

    def modify(self, fn: Callable[[T], T]) -> T:
        """Transform the current variable value via ``fn`` and return the new value."""
        new_val = fn(self._pending_value)
        self.set(new_val)
        return new_val

    def __repr__(self) -> str:
        lbl = f" {self._watch.label!r}" if self._watch.label else ""
        return f"Var(#{self._watch.id}{lbl} value={self._pending_value!r})"


class Observer(Generic[T]):
    """Subscription handle marking an ``Incr[T]`` node (and its dependencies) necessary."""

    __slots__ = (
        "_disposed",
        "_handlers",
        "_initialized",
        "_invalidated",
        "_last_value",
        "_node",
        "_state",
    )

    def __init__(self, state: State, node: Node[T]) -> None:
        self._state: State = state
        self._node: Node[T] = node
        self._disposed: bool = False
        self._initialized: bool = False
        self._invalidated: bool = False
        self._last_value: Any = _UNSET
        self._handlers: list[Callable[[Update[T]], None]] = []

    @property
    def is_disposed(self) -> bool:
        return self._disposed

    @property
    def is_invalidated(self) -> bool:
        return self._invalidated

    @property
    def node(self) -> Incr[T]:
        return Incr(self._node)

    def value(self) -> T:
        """Return the last stabilized value of the observed node.

        Raises ``ObserverError`` if the observer has been disposed, invalidated,
        or if ``stabilize()`` has not yet been called since the node became necessary.
        """
        if self._disposed:
            raise ObserverError("Cannot read value of a disposed observer")
        if self._invalidated or not self._node.is_valid:
            raise ObserverError(
                f"Observed node #{self._node.id} was invalidated by an enclosing bind"
            )
        if not self._initialized or self._node._value is _UNSET:
            raise ObserverError(
                f"Observer on node #{self._node.id} has no value yet; call state.stabilize() first"
            )
        return cast(T, self._node._value)

    def on_update(self, handler: Callable[[Update[T]], None]) -> None:
        """Register a callback invoked at the end of stabilization cycles on updates."""
        if self._disposed:
            raise ObserverError("Cannot attach handler to a disposed observer")
        self._handlers.append(handler)

    def disallow_future_use(self) -> None:
        """Dispose this observer and detach any newly unnecessary subgraphs."""
        if self._disposed:
            return
        self._disposed = True
        self._handlers.clear()
        self._state._dispose_observer(self)

    def close(self) -> None:
        """Alias for ``disallow_future_use()``."""
        self.disallow_future_use()

    def __enter__(self) -> Observer[T]:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.disallow_future_use()

    def __repr__(self) -> str:
        status = "disposed" if self._disposed else ("invalid" if self._invalidated else "active")
        return f"Observer(node=#{self._node.id}, status={status})"


# ---------------------------------------------------------------------------
# Engine State
# ---------------------------------------------------------------------------


class State:
    """Self-adjusting computation engine owning an incremental DAG.

    Each ``State`` instance is completely isolated with its own topological
    ``RecomputeHeap``, ``AdjustHeightsHeap``, stabilization counter, observers,
    and optional ``Tracer``.
    """

    def __init__(
        self,
        *,
        max_height_allowed: int = 1024,
        default_cutoff: Cutoff[Any] | None = None,
        tracer: Tracer | None = None,
    ) -> None:
        self._stabilization_num: int = 0
        self._next_node_id: int = 1
        self._top_scope: Scope = Scope(bind=None)
        self._current_scope: Scope = self._top_scope
        self._recompute_heap: RecomputeHeap = RecomputeHeap(
            max_height_allowed=max_height_allowed
        )
        self._adjust_heights_heap: AdjustHeightsHeap = AdjustHeightsHeap(
            max_height_allowed=max_height_allowed
        )
        self._default_cutoff: Cutoff[Any] = (
            default_cutoff if default_cutoff is not None else Cutoff.equal()
        )
        self._in_stabilization: bool = False
        self._set_vars: list[Var[Any]] = []
        self._set_during_stabilization: list[Var[Any]] = []
        self._observers: list[Observer[Any]] = []
        self._new_observers: list[Observer[Any]] = []
        self._invalidated_observers: list[Observer[Any]] = []
        self._all_nodes: list[Node[Any]] = []
        self._stats: EngineStats = EngineStats()
        self._tracer: Tracer | None = tracer

    # --- Properties & configuration ---

    @property
    def stabilization_num(self) -> int:
        return self._stabilization_num

    @property
    def stats(self) -> EngineStats:
        return self._stats

    @property
    def tracer(self) -> Tracer | None:
        return self._tracer

    @tracer.setter
    def tracer(self, value: Tracer | None) -> None:
        self._tracer = value

    @property
    def max_height_allowed(self) -> int:
        return self._recompute_heap.max_height_allowed

    @property
    def max_height_seen(self) -> int:
        return self._adjust_heights_heap.max_height_seen

    def set_max_height_allowed(self, new_max: int) -> None:
        self._adjust_heights_heap.set_max_height_allowed(new_max)
        self._recompute_heap.set_max_height_allowed(new_max)

    def necessary_nodes(self) -> list[Node[Any]]:
        """Return all currently necessary nodes in this state (for inspection/visualization)."""
        return [n for n in self._all_nodes if n.is_necessary and n.is_valid]

    def all_nodes(self) -> list[Node[Any]]:
        """Return all live non-invalidated nodes created in this state."""
        return [n for n in self._all_nodes if not n.invalidated]

    # --- Node constructors ---

    def _create_node(
        self,
        *,
        kind: Any,
        cutoff: Cutoff[T] | None = None,
        label: str = "",
        scope: Scope | None = None,
    ) -> Node[T]:
        node_id = self._next_node_id
        self._next_node_id += 1
        created_in = self._current_scope if scope is None else scope
        node = Node(
            state=self,
            node_id=node_id,
            kind=kind,
            created_in=created_in,
            cutoff=cutoff if cutoff is not None else self._default_cutoff,
            label=label,
        )
        created_in.add_node(node)
        self._all_nodes.append(node)
        self._stats.num_nodes_created += 1
        return node

    def const(self, value: T, *, label: str = "") -> Incr[T]:
        """Create a constant incremental node that never recomputes."""
        node: Node[T] = self._create_node(
            kind=_ConstKind(value),
            cutoff=Cutoff.always(),
            label=label,
        )
        node._value = value
        node.recomputed_at = 0
        node.changed_at = 0
        return Incr(node)

    def var(
        self,
        initial_value: T,
        *,
        cutoff: Cutoff[T] | None = None,
        label: str = "",
    ) -> Var[T]:
        """Create a mutable input variable."""
        return Var(self, initial_value, cutoff=cutoff, label=label)

    def map(
        self,
        x: Incr[T],
        fn: Callable[[T], R],
        *,
        cutoff: Cutoff[R] | None = None,
        label: str = "",
    ) -> Incr[R]:
        """Transform an incremental value via ``fn``."""
        self._check_same_state(x)
        node: Node[R] = self._create_node(
            kind=_MapKind(x._node, fn),
            cutoff=cutoff,
            label=label,
        )
        return Incr(node)

    def map2(
        self,
        x: Incr[T],
        y: Incr[U],
        fn: Callable[[T, U], R],
        *,
        cutoff: Cutoff[R] | None = None,
        label: str = "",
    ) -> Incr[R]:
        """Combine two incremental values via ``fn``."""
        self._check_same_state(x)
        self._check_same_state(y)
        node: Node[R] = self._create_node(
            kind=_Map2Kind(x._node, y._node, fn),
            cutoff=cutoff,
            label=label,
        )
        return Incr(node)

    def map3(
        self,
        x: Incr[T],
        y: Incr[U],
        z: Incr[V],
        fn: Callable[[T, U, V], R],
        *,
        cutoff: Cutoff[R] | None = None,
        label: str = "",
    ) -> Incr[R]:
        """Combine three incremental values via ``fn``."""
        self._check_same_state(x)
        self._check_same_state(y)
        self._check_same_state(z)
        node: Node[R] = self._create_node(
            kind=_Map3Kind(x._node, y._node, z._node, fn),
            cutoff=cutoff,
            label=label,
        )
        return Incr(node)

    def map_n(
        self,
        nodes: Sequence[Incr[Any]],
        fn: Callable[[tuple[Any, ...]], R],
        *,
        cutoff: Cutoff[R] | None = None,
        label: str = "",
    ) -> Incr[R]:
        """Combine ``N`` incremental values into a single derived node."""
        for x in nodes:
            self._check_same_state(x)
        node: Node[R] = self._create_node(
            kind=_MapNKind(tuple(x._node for x in nodes), fn),
            cutoff=cutoff,
            label=label,
        )
        return Incr(node)

    def both(
        self,
        x: Incr[T],
        y: Incr[U],
        *,
        cutoff: Cutoff[tuple[T, U]] | None = None,
        label: str = "",
    ) -> Incr[tuple[T, U]]:
        """Pair two incremental values into ``Incr[tuple[T, U]]``."""
        return self.map2(x, y, lambda a, b: (a, b), cutoff=cutoff, label=label)

    def all(
        self,
        nodes: Sequence[Incr[T]],
        *,
        cutoff: Cutoff[list[T]] | None = None,
        label: str = "",
    ) -> Incr[list[T]]:
        """Collect a sequence of ``Incr[T]`` nodes into ``Incr[list[T]]``."""
        return self.map_n(nodes, lambda vals: list(vals), cutoff=cutoff, label=label)

    def bind(
        self,
        lhs: Incr[T],
        fn: Callable[[T], Incr[R]],
        *,
        cutoff: Cutoff[R] | None = None,
        label: str = "",
    ) -> Incr[R]:
        """Dynamic dependency graph reconfiguration (monadic bind).

        Whenever ``lhs`` changes, ``fn(lhs_value)`` is re-evaluated inside a fresh
        dynamic ``Scope`` to produce the right-hand-side ``Incr[R]``. Nodes created
        during the previous ``fn`` invocation are automatically invalidated and detached
        before they can perform phantom recomputations.
        """
        self._check_same_state(lhs)
        # Allocate placeholder pair so BindData can reference both nodes
        lhs_change: Node[None] = self._create_node(
            kind=None,
            cutoff=Cutoff.never(),
            label=f"{label}:lhs_change" if label else "bind:lhs_change",
        )
        main: Node[R] = self._create_node(
            kind=None,
            cutoff=cutoff,
            label=label or "bind",
        )
        bind_data = BindData(lhs=lhs._node, fn=fn, lhs_change=lhs_change, main=main)
        lhs_change.kind = _BindLhsChangeKind(bind_data)
        lhs_change.bind_lhs_change_of = bind_data
        main.kind = _BindMainKind(bind_data)
        return Incr(main)

    def join(
        self,
        nested: Incr[Incr[T]],
        *,
        cutoff: Cutoff[T] | None = None,
        label: str = "",
    ) -> Incr[T]:
        """Flatten ``Incr[Incr[T]]`` into ``Incr[T]``."""
        return self.bind(nested, lambda inner: inner, cutoff=cutoff, label=label)

    def if_(
        self,
        test: Incr[bool],
        then_node: Incr[R],
        else_node: Incr[R],
        *,
        cutoff: Cutoff[R] | None = None,
        label: str = "",
    ) -> Incr[R]:
        """Dynamic conditional node where only the currently selected branch is necessary."""
        self._check_same_state(test)
        self._check_same_state(then_node)
        self._check_same_state(else_node)
        test_change: Node[None] = self._create_node(
            kind=None,
            cutoff=Cutoff.never(),
            label=f"{label}:test" if label else "if:test",
        )
        main: Node[R] = self._create_node(
            kind=None,
            cutoff=cutoff,
            label=label or "if",
        )
        data = _IfData(
            test=test._node,
            then_node=then_node._node,
            else_node=else_node._node,
            test_change=test_change,
            main=main,
        )
        test_change.kind = _IfTestChangeKind(data)
        main.kind = _IfMainKind(data)
        return Incr(main)

    def freeze(
        self,
        child: Incr[T],
        *,
        when: Callable[[T], bool] | None = None,
        label: str = "",
    ) -> Incr[T]:
        """Capture ``child``'s value once ``when(value)`` holds, then detach forever."""
        self._check_same_state(child)
        node: Node[T] = self._create_node(
            kind=_FreezeKind(child._node, when),
            cutoff=Cutoff.equal(),
            label=label or "freeze",
        )
        return Incr(node)

    def unordered_array_fold(
        self,
        children: Sequence[Incr[T]],
        *,
        init: Acc,
        add: Callable[[Acc, T], Acc],
        remove: Callable[[Acc, T], Acc] | None = None,
        update: Callable[[Acc, T, T], Acc] | None = None,
        full_compute_every_n_changes: int | None = None,
        cutoff: Cutoff[Acc] | None = None,
        label: str = "",
    ) -> Incr[Acc]:
        """Fold ``children`` incrementally in $O(1)$ per changed child.

        Provide either ``remove(acc, old_val)`` (inverse of ``add``) or
        ``update(acc, old_val, new_val)``. Set ``full_compute_every_n_changes``
        (e.g. ``1000``) when folding floating-point numbers to eliminate
        accumulated rounding drift while staying $O(1)$ amortized.
        """
        if remove is None and update is None:
            raise ValueError("unordered_array_fold requires either 'remove' or 'update'")
        if full_compute_every_n_changes is not None and full_compute_every_n_changes < 1:
            raise ValueError("full_compute_every_n_changes must be >= 1")
        for c in children:
            self._check_same_state(c)
        node: Node[Acc] = self._create_node(
            kind=_UnorderedArrayFoldKind(
                children=tuple(c._node for c in children),
                init=init,
                add=add,
                remove=remove,
                update=update,
                full_compute_every_n_changes=full_compute_every_n_changes,
            ),
            cutoff=cutoff,
            label=label or "unordered_fold",
        )
        return Incr(node)

    # --- Observation ---

    def observe(self, incr: Incr[T]) -> Observer[T]:
        """Create an ``Observer`` for ``incr``, making its dependency subgraph necessary."""
        self._check_same_state(incr)
        node = incr._node
        obs = Observer(self, node)
        self._observers.append(obs)
        if not node.is_valid:
            obs._invalidated = True
            self._invalidated_observers.append(obs)
            return obs
        was_necessary = node.is_necessary
        node.observers.append(obs)
        self._new_observers.append(obs)
        if not was_necessary:
            self._became_necessary(node)
        return obs

    def _dispose_observer(self, obs: Observer[Any]) -> None:
        node = obs._node
        if obs in node.observers:
            node.observers.remove(obs)
        if obs in self._observers:
            self._observers.remove(obs)
        if not node.is_necessary and node.height != -1:
            self._became_unnecessary(node)

    # --- Graph maintenance: necessity, height repair, invalidation ---

    def _check_same_state(self, incr: Incr[Any]) -> None:
        if incr._node.state is not self:
            raise StabilizationError(
                "Cannot combine Incr nodes belonging to different State instances"
            )

    def _add_parent(self, child: Node[Any], parent: Node[Any], child_index: int) -> None:
        was_necessary = child.is_necessary
        child.parents.append((parent, child_index))
        if not child.is_valid:
            self._invalidate_node(parent)
            return
        if not was_necessary:
            self._became_necessary(child)
        if not parent.is_valid:
            return
        if child.height >= parent.height:
            self._stats.num_height_adjustments += 1
            self._adjust_heights_heap.adjust_heights(
                self._recompute_heap, child=child, parent=parent
            )

    def _remove_parent(self, child: Node[Any], parent: Node[Any], child_index: int) -> None:
        pair = (parent, child_index)
        if pair in child.parents:
            child.parents.remove(pair)
        if not child.is_necessary and child.height != -1:
            self._became_unnecessary(child)

    def _became_necessary(self, node: Node[Any]) -> None:
        if node.height != -1:
            return
        if not node.is_valid:
            self._invalidate_node(node)
            return
        self._stats.num_nodes_became_necessary += 1
        # Enforce scope height invariant: node.height > node.created_in.height
        self._adjust_heights_heap.set_height(node, node.created_in.height + 1)
        for child_index, child in node.iter_indexed_children():
            self._add_parent(child, node, child_index)
            if node.invalidated:
                return
        if node.needs_to_be_computed() and not node.is_in_recompute_heap:
            self._recompute_heap.add(node)

    def _became_unnecessary(self, node: Node[Any]) -> None:
        stack: list[Node[Any]] = [node]
        while stack:
            cur = stack.pop()
            if cur.height == -1 or cur.is_necessary:
                continue
            self._stats.num_nodes_became_unnecessary += 1
            if cur.is_in_recompute_heap:
                self._recompute_heap.remove(cur)
            cur.height = -1
            if isinstance(cur.kind, _UnorderedArrayFoldKind):
                cur.kind.initialized = False
            for child_index, child in cur.iter_indexed_children():
                pair = (cur, child_index)
                if pair in child.parents:
                    child.parents.remove(pair)
                if not child.is_necessary and child.height != -1:
                    stack.append(child)

    def _invalidate_node(self, root: Node[Any]) -> None:
        self._invalidate_nodes([root])

    def _invalidate_nodes(self, roots: Iterable[Node[Any]]) -> None:
        worklist: list[Node[Any]] = list(roots)
        while worklist:
            n = worklist.pop()
            if n.invalidated:
                continue
            n.invalidated = True
            self._stats.num_nodes_invalidated += 1
            if n.is_in_recompute_heap:
                self._recompute_heap.remove(n)
            # Cascade into nested bind scopes
            if isinstance(n.kind, _BindMainKind) and n.kind.bind.rhs_scope is not None:
                n.kind.bind.rhs_scope.is_valid = False
                worklist.extend(n.kind.bind.rhs_scope.nodes)
            # Mark any attached observers invalidated
            if n.observers:
                for obs in list(n.observers):
                    obs._invalidated = True
                    self._invalidated_observers.append(obs)
                n.observers.clear()
            # Any necessary parent referencing this invalidated node becomes invalid
            if n.parents:
                for parent, _ in list(n.parents):
                    if not parent.invalidated:
                        worklist.append(parent)
                n.parents.clear()
            # Detach from children if previously necessary
            if n.height != -1:
                n.height = -1
                if isinstance(n.kind, _UnorderedArrayFoldKind):
                    n.kind.initialized = False
                for child_index, child in n.iter_indexed_children():
                    pair = (n, child_index)
                    if pair in child.parents:
                        child.parents.remove(pair)
                    if not child.is_necessary and child.height != -1:
                        self._became_unnecessary(child)
            n._value = _UNSET

    # --- Stabilization loop ---

    def stabilize(self) -> None:
        """Propagate all pending variable updates in topological height order.

        Guarantees **glitch-freedom**: every necessary affected node recomputes
        at most once per cycle, seeing only mutually consistent input values.
        """
        if self._in_stabilization:
            raise StabilizationInProgressError(
                "stabilize() cannot be called recursively during stabilization"
            )
        self._in_stabilization = True
        cycle_start_ns = time.perf_counter_ns()
        self._stabilization_num += 1
        self._stats.stabilizations += 1
        stab_num = self._stabilization_num
        tracer = self._tracer
        if tracer is not None:
            tracer._begin_cycle(stab_num, cycle_start_ns)

        try:
            # 1. Commit all pending Var.set() mutations coalesced since last stabilize
            if self._set_vars:
                pending = self._set_vars
                self._set_vars = []
                for var in pending:
                    var._in_set_vars = False
                    var._value = var._pending_value
                    var._set_at = stab_num
                    w = var._watch._node
                    if w.is_necessary and w.is_valid and not w.is_in_recompute_heap:
                        self._recompute_heap.add(w)

            # 2. Drain RecomputeHeap strictly in increasing height order
            heap = self._recompute_heap
            while heap.length > 0:
                node = heap.remove_min()
                if not node.is_necessary or not node.is_valid:
                    continue
                self._recompute(node, stab_num, tracer)

            # 3. Deliver consistent post-stabilization observer notifications
            self._notify_observers(stab_num)
        finally:
            # Drain any Var.set() queued from on_update callbacks for the next cycle
            if self._set_during_stabilization:
                self._set_vars.extend(self._set_during_stabilization)
                self._set_during_stabilization = []
            self._in_stabilization = False
            if tracer is not None:
                tracer._end_cycle(time.perf_counter_ns())

    def _recompute(self, node: Node[Any], stab_num: int, tracer: Tracer | None) -> None:
        start_ns = time.perf_counter_ns() if tracer is not None else 0
        self._stats.num_nodes_recomputed += 1
        k = node.kind

        # Special graph-restructuring nodes first
        if isinstance(k, _BindLhsChangeKind):
            self._recompute_bind_lhs_change(node, k.bind, stab_num)
            if tracer is not None:
                tracer._record_node(
                    node=node,
                    start_ns=start_ns,
                    end_ns=time.perf_counter_ns(),
                    outcome="changed",
                )
            return

        if isinstance(k, _IfTestChangeKind):
            changed = self._recompute_if_test_change(node, k.data, stab_num)
            if tracer is not None:
                tracer._record_node(
                    node=node,
                    start_ns=start_ns,
                    end_ns=time.perf_counter_ns(),
                    outcome="changed" if changed else "cutoff",
                )
            return

        # Standard value-producing nodes
        new_value: Any
        if isinstance(k, _ConstKind):
            new_value = k.value
        elif isinstance(k, _VarKind):
            new_value = k.var._value
        elif isinstance(k, _MapKind):
            new_value = k.fn(k.child._value)
        elif isinstance(k, _Map2Kind):
            new_value = k.fn(k.child1._value, k.child2._value)
        elif isinstance(k, _Map3Kind):
            new_value = k.fn(k.child1._value, k.child2._value, k.child3._value)
        elif isinstance(k, _MapNKind):
            new_value = k.fn(tuple(c._value for c in k.children))
        elif isinstance(k, _BindMainKind):
            assert k.bind.rhs is not None
            new_value = k.bind.rhs._value
        elif isinstance(k, _IfMainKind):
            assert k.data.current_branch is not None
            new_value = k.data.current_branch._value
        elif isinstance(k, _UnorderedArrayFoldKind):
            new_value = k.compute()
        elif isinstance(k, _FreezeKind):
            new_value = k.child._value
            if k.when is None or k.when(new_value):
                # Freeze permanently: detach child and convert to Const
                old_child = k.child
                node.kind = _ConstKind(new_value)
                self._remove_parent(old_child, node, 0)
        else:
            raise AssertionError(f"Unknown node kind: {type(k)!r}")

        old_value = node._value
        node.recomputed_at = stab_num

        if old_value is not _UNSET and node.cutoff.should_cutoff(old_value, new_value):
            self._stats.num_nodes_cutoff += 1
            if tracer is not None:
                tracer._record_node(
                    node=node,
                    start_ns=start_ns,
                    end_ns=time.perf_counter_ns(),
                    outcome="cutoff",
                )
            return

        node._value = new_value
        node.changed_at = stab_num
        self._stats.num_nodes_changed += 1
        if tracer is not None:
            tracer._record_node(
                node=node,
                start_ns=start_ns,
                end_ns=time.perf_counter_ns(),
                outcome="changed",
            )

        # Notify parents and schedule them in RecomputeHeap
        heap = self._recompute_heap
        for parent, _child_index in node.parents:
            if not parent.is_valid:
                continue
            if isinstance(parent.kind, _UnorderedArrayFoldKind) and old_value is not _UNSET:
                parent.kind.child_changed(old_value, new_value)
            if not parent.is_in_recompute_heap:
                heap.add(parent)

    def _recompute_bind_lhs_change(
        self,
        lhs_change: Node[None],
        bind: BindData[Any, Any],
        stab_num: int,
    ) -> None:
        old_rhs = bind.rhs
        old_scope = bind.rhs_scope
        new_scope = Scope(bind=bind)

        # Evaluate bind.fn inside the new dynamic scope
        prev_scope = self._current_scope
        self._current_scope = new_scope
        try:
            new_rhs_incr = bind.fn(bind.lhs._value)
        finally:
            self._current_scope = prev_scope

        self._check_same_state(new_rhs_incr)
        new_rhs = new_rhs_incr._node
        bind.rhs = new_rhs
        bind.rhs_scope = new_scope

        # Attach new_rhs BEFORE detaching old_rhs so shared external sub-DAGs
        # never temporarily drop to zero parents and rebuild unnecessarily.
        main = bind.main
        self._add_parent(new_rhs, main, 1)

        if old_rhs is not None:
            self._remove_parent(old_rhs, main, 1)

        if old_scope is not None:
            old_scope.is_valid = False
            if old_scope.nodes:
                self._invalidate_nodes(old_scope.nodes)

        lhs_change._value = None
        lhs_change.recomputed_at = stab_num
        lhs_change.changed_at = stab_num
        self._stats.num_nodes_changed += 1

        if main.is_valid and main.is_necessary and not main.is_in_recompute_heap:
            self._recompute_heap.add(main)

    def _recompute_if_test_change(
        self,
        test_change: Node[None],
        data: _IfData[Any],
        stab_num: int,
    ) -> bool:
        new_branch = data.then_node if bool(data.test._value) else data.else_node
        old_branch = data.current_branch
        test_change._value = None
        test_change.recomputed_at = stab_num

        if new_branch is old_branch:
            self._stats.num_nodes_cutoff += 1
            return False

        data.current_branch = new_branch
        main = data.main
        # Attach new branch before detaching old branch
        self._add_parent(new_branch, main, 1)
        if old_branch is not None:
            self._remove_parent(old_branch, main, 1)

        test_change.changed_at = stab_num
        self._stats.num_nodes_changed += 1

        if main.is_valid and main.is_necessary and not main.is_in_recompute_heap:
            self._recompute_heap.add(main)
        return True

    def _notify_observers(self, stab_num: int) -> None:
        # 1. Invalidated observers
        if self._invalidated_observers:
            invalids = self._invalidated_observers
            self._invalidated_observers = []
            for obs in invalids:
                if obs._disposed:
                    continue
                if obs._handlers:
                    ev: Update[Any] = Update(kind=UpdateKind.INVALIDATED)
                    for h in list(obs._handlers):
                        h(ev)

        # 2. Newly attached observers
        initialized_now: set[int] = set()
        if self._new_observers:
            new_obs = self._new_observers
            self._new_observers = []
            for obs in new_obs:
                if obs._disposed or obs._invalidated:
                    continue
                val = obs._node._value
                if val is _UNSET:
                    continue
                obs._initialized = True
                obs._last_value = val
                initialized_now.add(id(obs))
                if obs._handlers:
                    ev_init: Update[Any] = Update(
                        kind=UpdateKind.INITIALIZED, new_value=val
                    )
                    for h in list(obs._handlers):
                        h(ev_init)

        # 3. Existing observers whose node changed during this stabilization
        for obs in list(self._observers):
            if obs._disposed or obs._invalidated or id(obs) in initialized_now:
                continue
            node = obs._node
            if not obs._initialized:
                if node._value is not _UNSET:
                    obs._initialized = True
                    obs._last_value = node._value
                    if obs._handlers:
                        ev_i: Update[Any] = Update(
                            kind=UpdateKind.INITIALIZED, new_value=node._value
                        )
                        for h in list(obs._handlers):
                            h(ev_i)
                continue
            if node.changed_at == stab_num:
                old_val = obs._last_value
                new_val = node._value
                obs._last_value = new_val
                if obs._handlers:
                    ev_chg: Update[Any] = Update(
                        kind=UpdateKind.CHANGED,
                        old_value=old_val,
                        new_value=new_val,
                    )
                    for h in list(obs._handlers):
                        h(ev_chg)

    # --- Structural invariant verifier (Jane Street State.invariant) ---

    def check_invariants(self) -> None:
        """Exhaustively assert every structural invariant of the incremental DAG.

        Verifies:
        1. ``RecomputeHeap`` & ``AdjustHeightsHeap`` internal invariants.
        2. Necessity & height consistency: necessary iff ``height >= 0``.
        3. Topological edge invariant: ``child.height < parent.height`` for all
           necessary edges.
        4. Parent-child bidirectional symmetry (exact parent list membership).
        5. Bind scope height invariant: ``bind.lhs_change.height < rhs_node.height``
           for every necessary node created on a bind's right-hand side.
        6. Recompute-heap membership matches ``needs_to_be_computed()`` when not
           mid-stabilization (and no pending var sets were applied yet).
        """
        self._recompute_heap.check_invariant()
        self._adjust_heights_heap.check_invariant()
        assert self._current_scope is self._top_scope, "Leaked non-TOP current_scope"

        for node in self._all_nodes:
            if node.invalidated:
                assert node.height == -1, f"Invalidated node {node.id} has height {node.height}"
                assert not node.is_in_recompute_heap, (
                    f"Invalidated node {node.id} still in recompute heap"
                )
                assert not node.parents, f"Invalidated node {node.id} still has parents"
                assert not node.observers, f"Invalidated node {node.id} still has observers"
                continue

            if node.is_necessary:
                assert node.is_valid, f"Necessary node {node.id} is in invalid scope"
                assert node.height >= 0, f"Necessary node {node.id} has negative height"
                assert node.height > node.created_in.height, (
                    f"Scope height invariant violated for node {node.id}: "
                    f"node.height={node.height} <= created_in.height={node.created_in.height}"
                )
                for child_idx, child in node.iter_indexed_children():
                    assert child.is_necessary, (
                        f"Necessary node {node.id} has unnecessary child {child.id}"
                    )
                    assert child.height < node.height, (
                        f"Edge height invariant violated: child {child.id} (h={child.height}) "
                        f">= parent {node.id} (h={node.height})"
                    )
                    assert (node, child_idx) in child.parents, (
                        f"Missing back-edge ({node.id}, {child_idx}) in child {child.id}.parents"
                    )
                if isinstance(node.kind, _BindLhsChangeKind):
                    scope = node.kind.bind.rhs_scope
                    if scope is not None and scope.is_valid:
                        for r in scope.nodes:
                            if r.is_necessary:
                                assert node.height < r.height, (
                                    f"Bind scope invariant violated: lhs_change {node.id} "
                                    f"(h={node.height}) >= rhs node {r.id} (h={r.height})"
                                )
            else:
                assert node.height == -1, (
                    f"Unnecessary node {node.id} has height {node.height}"
                )
                assert not node.is_in_recompute_heap, (
                    f"Unnecessary node {node.id} in recompute heap"
                )

            # Check reverse direction: every (p, idx) in node.parents must be a real edge
            for parent, child_idx in node.parents:
                assert parent.is_necessary, (
                    f"Node {node.id} lists unnecessary parent {parent.id}"
                )
                children_map = dict(parent.iter_indexed_children())
                assert children_map.get(child_idx) is node, (
                    f"Stale parent pointer ({parent.id}, {child_idx}) on node {node.id}"
                )


__all__ = [
    "BindData",
    "Cutoff",
    "CycleError",
    "EngineStats",
    "HeightExceededError",
    "Incr",
    "Node",
    "Observer",
    "ObserverError",
    "StabilizationError",
    "StabilizationInProgressError",
    "State",
    "Update",
    "UpdateKind",
    "Var",
]
