"""Height-indexed priority queues for topological stabilization and height repair.

Modeled after Jane Street's ``Recompute_heap`` and ``Adjust_heights_heap``.

Rather than using a generic binary heap ($O(\\log n)$) or recursive DFS (which
causes glitches in diamond DAGs), nodes are stored in integer height buckets
with intrusive O(1) doubly-linked lists (``RecomputeHeap``) or bucket lists
(``AdjustHeightsHeap``). Because DAG heights in practice are small bounded
integers, pushing, removing, increasing height, and popping the minimum-height
node are $O(1)$ amortized.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from stabilize.engine import Node


class HeightExceededError(RuntimeError):
    """Raised when a node's height exceeds ``max_height_allowed``."""


class CycleError(RuntimeError):
    """Raised when a dynamic dependency introduces a cycle into the DAG."""


class RecomputeHeap:
    """Height-bucketed priority queue of necessary nodes needing recomputation.

    Each node is linked into ``_buckets[node.height_in_recompute_heap]`` using
    intrusive ``prev_in_recompute_heap`` / ``next_in_recompute_heap`` pointers,
    giving strict $O(1)$ insertion, removal, and height promotion with zero
    per-operation container allocations.
    """

    __slots__ = ("_buckets", "_length", "_max_height_allowed", "_min_height")

    def __init__(self, max_height_allowed: int = 1024) -> None:
        if max_height_allowed < 1:
            raise ValueError("max_height_allowed must be >= 1")
        self._max_height_allowed: int = max_height_allowed
        self._buckets: list[Node[Any] | None] = [None] * (max_height_allowed + 1)
        self._length: int = 0
        self._min_height: int = max_height_allowed + 1

    @property
    def length(self) -> int:
        return self._length

    def __len__(self) -> int:
        return self._length

    def __bool__(self) -> bool:
        return self._length > 0

    @property
    def max_height_allowed(self) -> int:
        return self._max_height_allowed

    @property
    def min_height(self) -> int:
        return self._min_height

    def set_max_height_allowed(self, new_max: int) -> None:
        if new_max < 1:
            raise ValueError("max_height_allowed must be >= 1")
        if new_max < self._max_height_allowed:
            for h in range(new_max + 1, self._max_height_allowed + 1):
                if self._buckets[h] is not None:
                    raise HeightExceededError(
                        f"Cannot shrink max_height_allowed to {new_max}; "
                        f"node present at height {h}"
                    )
            self._buckets = self._buckets[: new_max + 1]
        elif new_max > self._max_height_allowed:
            self._buckets.extend([None] * (new_max - self._max_height_allowed))
        self._max_height_allowed = new_max
        if self._length == 0:
            self._min_height = new_max + 1

    def _link(self, node: Node[Any], height: int) -> None:
        head = self._buckets[height]
        node.prev_in_recompute_heap = None
        node.next_in_recompute_heap = head
        if head is not None:
            head.prev_in_recompute_heap = node
        self._buckets[height] = node
        node.height_in_recompute_heap = height

    def _unlink(self, node: Node[Any], height: int) -> None:
        prev_n = node.prev_in_recompute_heap
        next_n = node.next_in_recompute_heap
        if prev_n is not None:
            prev_n.next_in_recompute_heap = next_n
        else:
            self._buckets[height] = next_n
        if next_n is not None:
            next_n.prev_in_recompute_heap = prev_n
        node.prev_in_recompute_heap = None
        node.next_in_recompute_heap = None
        node.height_in_recompute_heap = -1

    def add(self, node: Node[Any]) -> None:
        """Insert ``node`` at its current height."""
        if node.height_in_recompute_heap != -1:
            raise AssertionError(f"Node {node.id} is already in recompute heap")
        h = node.height
        if h < 0 or h > self._max_height_allowed:
            raise HeightExceededError(
                f"Node {node.id} height {h} outside [0, {self._max_height_allowed}]"
            )
        self._link(node, h)
        self._length += 1
        if h < self._min_height:
            self._min_height = h

    def remove(self, node: Node[Any]) -> None:
        """Remove ``node`` from the heap in $O(1)$."""
        h = node.height_in_recompute_heap
        if h == -1:
            raise AssertionError(f"Node {node.id} is not in recompute heap")
        self._unlink(node, h)
        self._length -= 1
        if self._length == 0:
            self._min_height = self._max_height_allowed + 1
        elif h == self._min_height and self._buckets[h] is None:
            self._advance_min_height(h + 1)

    def increase_height(self, node: Node[Any]) -> None:
        """Reposition ``node`` after its ``height`` increased."""
        old_h = node.height_in_recompute_heap
        if old_h == -1:
            return
        new_h = node.height
        if new_h <= old_h:
            raise AssertionError(
                f"increase_height requires new_h ({new_h}) > old_h ({old_h})"
            )
        if new_h > self._max_height_allowed:
            raise HeightExceededError(
                f"Node {node.id} height {new_h} exceeds max_height_allowed "
                f"({self._max_height_allowed})"
            )
        self._unlink(node, old_h)
        self._link(node, new_h)
        if old_h == self._min_height and self._buckets[old_h] is None:
            self._advance_min_height(old_h + 1)

    def remove_min(self) -> Node[Any]:
        """Pop and return a node with minimum height."""
        if self._length == 0:
            raise IndexError("remove_min from empty RecomputeHeap")
        h = self._min_height
        while h <= self._max_height_allowed and self._buckets[h] is None:
            h += 1
        node = self._buckets[h]
        assert node is not None
        self._unlink(node, h)
        self._length -= 1
        if self._length == 0:
            self._min_height = self._max_height_allowed + 1
        elif self._buckets[h] is None:
            self._advance_min_height(h + 1)
        else:
            self._min_height = h
        return node

    def _advance_min_height(self, start: int) -> None:
        h = start
        max_h = self._max_height_allowed
        buckets = self._buckets
        while h <= max_h and buckets[h] is None:
            h += 1
        self._min_height = h

    def iter_nodes(self) -> list[Node[Any]]:
        """Return all currently queued nodes (for invariant checking / debugging)."""
        result: list[Node[Any]] = []
        for head in self._buckets:
            cur = head
            while cur is not None:
                result.append(cur)
                cur = cur.next_in_recompute_heap
        return result

    def check_invariant(self) -> None:
        """Verify all internal structural invariants of the recompute heap."""
        count = 0
        min_h = self._max_height_allowed + 1
        for h, head in enumerate(self._buckets):
            prev: Node[Any] | None = None
            cur = head
            while cur is not None:
                if min_h > h:
                    min_h = h
                assert cur.prev_in_recompute_heap is prev, (
                    f"Broken prev pointer for node {cur.id} at height {h}"
                )
                assert cur.height_in_recompute_heap == h, (
                    f"Node {cur.id} bucket {h} != height_in_recompute_heap "
                    f"{cur.height_in_recompute_heap}"
                )
                assert cur.height == h, (
                    f"Node {cur.id} height {cur.height} != heap height {h}"
                )
                assert cur.is_necessary, f"Unnecessary node {cur.id} in recompute heap"
                count += 1
                prev = cur
                cur = cur.next_in_recompute_heap
        assert count == self._length, f"Heap count {count} != length {self._length}"
        assert self._min_height == min_h, (
            f"Heap min_height {self._min_height} != actual {min_h}"
        )


class AdjustHeightsHeap:
    """Restores height invariants after dynamic graph edge additions.

    Whenever an edge ``child -> parent`` is added with ``child.height >= parent.height``,
    ``adjust_heights`` walks ancestors in increasing order of *pre-adjusted* height,
    promoting each node's height and updating its position in ``RecomputeHeap`` at most
    once once its final height is determined.

    Also enforces the ``Bind`` scope height invariant: whenever a ``BindLhsChange`` node's
    height increases, every necessary node created on its right-hand side is promoted so
    ``bind.lhs_change.height < rhs_node.height`` always holds.
    """

    __slots__ = ("_buckets", "_length", "_max_height_allowed", "_max_height_seen")

    def __init__(self, max_height_allowed: int = 1024) -> None:
        if max_height_allowed < 1:
            raise ValueError("max_height_allowed must be >= 1")
        self._max_height_allowed: int = max_height_allowed
        self._max_height_seen: int = 0
        self._buckets: list[list[Node[Any]]] = [[] for _ in range(max_height_allowed + 1)]
        self._length: int = 0

    @property
    def max_height_allowed(self) -> int:
        return self._max_height_allowed

    @property
    def max_height_seen(self) -> int:
        return self._max_height_seen

    @property
    def length(self) -> int:
        return self._length

    def set_max_height_allowed(self, new_max: int) -> None:
        if new_max < self._max_height_seen:
            raise HeightExceededError(
                f"Cannot set max_height_allowed to {new_max}; "
                f"max_height_seen is already {self._max_height_seen}"
            )
        if new_max > self._max_height_allowed:
            self._buckets.extend([] for _ in range(new_max - self._max_height_allowed))
        elif new_max < self._max_height_allowed:
            self._buckets = self._buckets[: new_max + 1]
        self._max_height_allowed = new_max

    def set_height(self, node: Node[Any], height: int) -> None:
        if height > self._max_height_allowed:
            raise HeightExceededError(
                f"Node {node.id} height {height} exceeds max_height_allowed "
                f"({self._max_height_allowed})"
            )
        node.height = height
        if height > self._max_height_seen:
            self._max_height_seen = height

    def _ensure_height_requirement(
        self,
        original_child: Node[Any],
        original_parent: Node[Any],
        child: Node[Any],
        parent: Node[Any],
    ) -> None:
        if parent is original_child:
            raise CycleError(
                f"Cycle detected while linking node {original_child.id} "
                f"({original_child.label}) -> node {original_parent.id} "
                f"({original_parent.label})"
            )
        if child.height >= parent.height:
            if parent.height_in_adjust_heights_heap == -1:
                old_h = parent.height
                parent.height_in_adjust_heights_heap = old_h
                self._buckets[old_h].append(parent)
                self._length += 1
            self.set_height(parent, child.height + 1)

    def adjust_heights(
        self,
        recompute_heap: RecomputeHeap,
        *,
        child: Node[Any],
        parent: Node[Any],
    ) -> None:
        """Restore ``child.height < parent.height`` across all affected ancestors."""
        assert self._length == 0
        try:
            self._ensure_height_requirement(child, parent, child, parent)
            cur_h = 0
            while self._length > 0:
                while not self._buckets[cur_h]:
                    cur_h += 1
                node = self._buckets[cur_h].pop()
                self._length -= 1
                node.height_in_adjust_heights_heap = -1
                if node.height_in_recompute_heap != -1:
                    recompute_heap.increase_height(node)
                for p, _ in node.parents:
                    self._ensure_height_requirement(child, parent, node, p)
                # Enforce Bind scope invariant: lhs_change.height < rhs_node.height
                if node.bind_lhs_change_of is not None:
                    scope = node.bind_lhs_change_of.rhs_scope
                    if scope is not None:
                        for rhs_node in scope.nodes:
                            if rhs_node.is_necessary:
                                self._ensure_height_requirement(
                                    child, parent, node, rhs_node
                                )
        except Exception:
            # Clean up heap markers so state remains inspectable after error
            for bucket in self._buckets:
                while bucket:
                    n = bucket.pop()
                    n.height_in_adjust_heights_heap = -1
            self._length = 0
            raise

    def check_invariant(self) -> None:
        assert self._length == 0, (
            f"AdjustHeightsHeap should be empty outside adjustment, got {self._length}"
        )
        for h, bucket in enumerate(self._buckets):
            assert not bucket, f"AdjustHeightsHeap bucket {h} not empty"
