# Architecture & Algorithmic Invariants

This document details the internal algorithms and structural invariants of `stabilize`, modeled directly after Jane Street's [`incremental`](https://github.com/janestreet/incremental), [`incr_map`](https://github.com/janestreet/incr_map), [`core`](https://github.com/janestreet/core) (`Timing_wheel`), and [`patdiff`](https://github.com/janestreet/patdiff).

---

## 1. Terminology & Direction of Edges

Following Jane Street's `Incremental` convention:

- A **child** is an input/dependency of a **parent** (dependent/output).
  In `y = state.map(x, f)`, `x` is a *child* of `y`, and `y` is a *parent* of `x`.
- Every `Node` stores:
  - its outgoing edges to dependents in `node.parents: list[tuple[Node, int]]` (only *necessary* parents register themselves);
  - its active `Observer`s in `node.observers`;
  - its integer topological `height` (`-1` when unnecessary, `>= 0` when necessary);
  - intrusive pointers `prev_in_recompute_heap`, `next_in_recompute_heap`, and `height_in_recompute_heap` for zero-allocation $O(1)$ heap operations.

A node is **necessary** iff `bool(node.parents) or bool(node.observers)`. Unnecessary nodes are detached from their children, removed from `RecomputeHeap`, and perform zero computation.

---

## 2. Height Invariants & Glitch-Free Stabilization

### Core Invariants (verified by `State.check_invariants()`)

1. **Necessity / Height Equivalence:** `node.is_necessary` $\iff$ `node.height >= 0` (for all valid nodes).
2. **Topological Edge Invariant:** For every necessary edge `(child, parent)`, `child.height < parent.height`.
3. **Bind Scope Height Invariant:** Every node created inside a `bind`'s callback belongs to `node.created_in = bind.rhs_scope`. For every necessary node `n`, `n.height > n.created_in.height` (where `TOP.height == -1` and `bind_scope.height == bind.lhs_change.height`).
4. **Recompute Heap Consistency:** Every node `n` in `RecomputeHeap` is necessary, valid, and located in bucket `n.height_in_recompute_heap == n.height`.

### Stabilization Loop (`State.stabilize()`)

1. Increment `stabilization_num += 1`.
2. Commit all coalesced `Var.set()` updates since the previous stabilization: apply `var._value = var._pending_value`, record `var._set_at = stabilization_num`, and insert necessary `var.watch` nodes into `RecomputeHeap`.
3. Drain `RecomputeHeap` via `remove_min()` in strictly non-decreasing height order:
   - Because `child.height < parent.height`, all changed children of a node finish recomputing **before** the parent is popped.
   - Therefore, every affected node executes **at most once** per cycle (strict glitch-freedom).
   - If `old_value` is present and `node.cutoff.should_cutoff(old_value, new_value)` returns `True`, propagation halts immediately at `node`.
   - Otherwise, `node.changed_at = stabilization_num`, `UnorderedArrayFold` parents receive $O(1)$ incremental `child_changed(old, new)` notifications, and parents are scheduled in `RecomputeHeap`.
4. Deliver consistent `Observer.on_update` notifications (`INITIALIZED`, `CHANGED`, `INVALIDATED`). Any `Var.set()` executed inside an `on_update` handler is queued into `_set_during_stabilization` and takes effect cleanly on the *next* `stabilize()`.

---

## 3. Dynamic Graph Reconfiguration (`bind` & `AdjustHeightsHeap`)

Each `bind(lhs, fn)` creates a pair of nodes in the enclosing scope:

- `lhs_change` (child: `lhs`)
- `main` (child 0: `lhs_change`, child 1: current `rhs`)

When `lhs` changes during stabilization:

1. Because `lhs_change.height < rhs_node.height` for every necessary node created inside the previous `fn` call, **`lhs_change` always pops before any stale RHS node**.
2. `lhs_change` allocates a fresh `Scope(bind=bind)`, sets `state._current_scope = new_scope`, and invokes `new_rhs = fn(lhs.value)` inside a `try/finally` block.
3. **Attach-before-detach ordering:** `new_rhs` is attached as child 1 of `main` *before* detaching `old_rhs`. Any external sub-DAG shared between `old_rhs` and `new_rhs` keeps a positive parent count throughout and is never needlessly torn down or recomputed.
4. If `new_rhs.height >= main.height`, `AdjustHeightsHeap.adjust_heights(recompute_heap, child=new_rhs, parent=main)` repairs ancestor heights in increasing order of *pre-adjusted* height:
   - Each promoted node's position in `RecomputeHeap` is updated at most once (after its final height is determined).
   - Whenever a `BindLhsChange` node's height increases, `AdjustHeightsHeap` also promotes necessary nodes in its `rhs_scope.nodes` to maintain `lhs_change.height < rhs_node.height`.
   - If the ancestor walk ever encounters `child`, a cycle exists and `CycleError` is raised immediately.
5. Finally, `old_scope` is invalidated iteratively: all nodes created in `old_scope` (including nested `bind` scopes) are removed from `RecomputeHeap`, detached from their children, and any observers on them receive `UpdateKind.INVALIDATED`.

---

## 4. $O(|\Delta|)$ Incremental Maps (`IncrMap` & `MapVar`)

`MapVar` never copies the underlying dictionary on `set`/`remove`/`update`:

- Mutations record only the first pre-stabilization value (or `_MISSING` sentinel) per touched key in `_dirty_keys` in $O(1)$.
- At stabilization time, `_commit` iterates strictly over `_dirty_keys` to build a coalesced `MapDiff(added, removed, updated)`, exposes the map through a zero-copy `MappingProxyType`, and bumps an integer `version` only if the net diff is non-empty.
- Downstream operators (`map_values`, `filter_map`, `merge`, `unordered_fold`, `subrange`, `index_by`) check `env.version == last_seen_version + 1` to apply deltas in $O(|\Delta|)$ time, falling back gracefully to a full rebuild only on initial evaluation or re-observation after being unnecessary.

---

## 5. Hierarchical Timing Wheel (`TimingWheel` & `Clock`)

`TimingWheel` implements Varghese & Lauck's Scheme 7 multi-level wheel (default `level_bits=(8, 6, 6, 6)` covering $2^{26}$ ticks plus overflow):

- Alarms are placed in the lowest level whose span exceeds `at_tick - now_tick` using bit shifts and masks ($O(1)$).
- Cancellation marks the alarm handle in $O(1)$ without scanning buckets.
- As `now_tick` advances through level 0 and wraps a slot boundary, `_cascade_from(level)` re-buckets higher-level alarms down to finer-grained slots in $O(1)$ amortized per alarm.
- `Clock` wraps `TimingWheel` and drives `at`, `after`, `at_intervals`, `step_function`, and `snapshot` via standard `State` `Var`s and `bind` + `freeze`, composing seamlessly with the rest of the DAG.

---

## 6. Patience Diff (`patdiff`)

`patience_diff(old_lines, new_lines)` implements Bram Cohen's Patience Diff algorithm:

1. Trim exact common prefix and suffix lines.
2. Find all lines occurring **exactly once** in both `old` and `new`.
3. Compute the Longest Increasing Subsequence (LIS) of their indices via Patience Sorting piles with binary search in $O(k \log k)$.
4. Recursively diff the sub-slices between unique anchors, falling back to `SequenceMatcher` only when a sub-slice contains no unique common lines.
5. Refine adjacent equal-length delete/insert blocks at the word/token level (`refine_words`) for readable inline change highlighting.
