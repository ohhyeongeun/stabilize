# Architecture & Algorithmic Invariants

This document details the internal algorithms and structural invariants of `stabilize`, modeled after Jane Street's [`incremental`](https://github.com/janestreet/incremental), [`incr_map`](https://github.com/janestreet/incr_map), [`core`](https://github.com/janestreet/core) (`Timing_wheel`), and [`patdiff`](https://github.com/janestreet/patdiff), upgraded with Hudson River Trading's [`wwhrt-bookbuilder-workshop`](https://github.com/hudson-trading/wwhrt-bookbuilder-workshop), [`heracles-ql`](https://github.com/hudson-trading/heracles-ql), [`corral`](https://github.com/hudson-trading/corral), [`chronon`](https://github.com/hudson-trading/chronon), and [`wavetools`](https://github.com/hudson-trading/wavetools), live zero-key financial API connectors from [`ohhyeongeun/open-data-api-hub`](https://github.com/ohhyeongeun/open-data-api-hub), Two Sigma's [`Cook`](https://github.com/twosigma/Cook), [`memento`](https://github.com/twosigma/memento) / [`uberjob`](https://github.com/twosigma/uberjob), [`fastfreeze`](https://github.com/twosigma/fastfreeze), and [`marbles`](https://github.com/twosigma/marbles), and Bloomberg's [`blazingmq`](https://github.com/bloomberg/blazingmq), [`memray`](https://github.com/bloomberg/memray) / [`pytest-memray`](https://github.com/bloomberg/pytest-memray), [`causal-ts`](https://github.com/bloomberg/causal-ts), IMC Trading's [`svlangserver`](https://github.com/imc-trading/svlangserver), [`telerista`](https://github.com/imc-trading/telerista), [`ifwatch`](https://github.com/imc-trading/ifwatch), and [`peekaboo`](https://github.com/imc-trading/peekaboo), and Millennium Execution Services algorithmic execution & TCA research concepts.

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

---

## 7. Level-3 Order-by-Order BookBuilder (`bookbuilder`)

Modeled after Hudson River Trading's [`wwhrt-bookbuilder-workshop`](https://github.com/hudson-trading/wwhrt-bookbuilder-workshop), `L3BookBuilder` maintains individual resting limit orders by price-time (FIFO) priority while feeding live aggregate depth directly into `stabilize.incr_map`:

- `_orders: dict[int, Order]` indexes active order IDs for $O(1)$ lookup, execution, modification, and cancellation.
- Per-side, per-price `OrderedDict[int, Order]` queues preserve strict FIFO arrival order.
- `modify_order(order_id, new_qty)` implements standard exchange priority semantics: reducing size keeps existing queue position; increasing size calls `move_to_end(order_id)` to lose time priority; `new_qty <= 0` delegates to `delete_order`.
- Every event updates only the touched price key in `_bid_levels` / `_ask_levels` (`MapVar`), letting downstream `subrange` and `unordered_fold` imbalance calculations recompute in $O(1)$ without scanning the book.

---

## 8. Typed Alert DSL & Meta-Alerts (`alerts`)

Inspired by Hudson River Trading's [`heracles-ql`](https://github.com/hudson-trading/heracles-ql), `stabilize.alerts` replaces fragile string alert configs with a typed Python AST that compiles directly into `State` DAG nodes:

- `Metric("vix").rolling_avg(3)`, `.delta(k)`, `.abs()`, arithmetic (`+`, `-`, `*`, `/`), comparisons (`>`, `>=`, `<`, `<=`), and boolean combinators (`&`, `|`, `~`) build an immutable expression AST that renders canonical MetricsQL (`avg_over_time(vix[3]) > 24`) *and* compiles into shared incremental nodes.
- `AlertRule.compile(state, signals, tick_clock)` attaches a deterministic stateful hysteresis tracker (`for_cycles`): `OK -> PENDING -> FIRING -> OK`, counting transitions and consecutive firing streaks.
- `compile_meta_alerts(state, rule_nodes)` creates a downstream incremental node observing the compiled alert rules themselves, surfacing `flapping` (high state transitions) and `sustained_storm` (long uninterrupted firing streaks) meta-alerts automatically.

---

## 9. Deterministic Structured Concurrency (`corral`)

Inspired by Hudson River Trading's [`corral`](https://github.com/hudson-trading/corral) (structured concurrency for C++20), `stabilize.corral` runs cooperative Python coroutines directly atop `TimingWheel` virtual ticks:

- `Scheduler.run()` drives tasks strictly by advancing `TimingWheel` to `next_alarm_tick()` — zero wall-clock sleeps, 100% reproducible microsecond/millisecond timings in unit tests and simulations.
- Structured combinators (`all_of`, `any_of`, `most_of`) enforce strict parent-child task trees (`TaskSpan`): when `any_of` settles on a winning branch (or `all_of` hits an exception), all remaining live sibling subtrees are cancelled immediately via `CancelledError` and their pending timing wheel alarms are removed in $O(1)$, guaranteeing zero leaked tasks.

---

## 10. Multi-Format Profiling & Hardware Waveforms (`trace`)

Extending Jane Street's `magic-trace` flight-recorder model with Hudson River Trading's [`chronon`](https://github.com/hudson-trading/chronon) and [`wavetools`](https://github.com/hudson-trading/wavetools) workflows:

- **Speedscope JSON (`export_speedscope`)**: encodes stabilization cycles and individual height-ordered node evaluations into Speedscope's `evented` profile schema (`O`/`C` frame events) with microsecond precision.
- **IEEE 1364 VCD Waveform (`export_vcd`)**: maps cycle numbers, total recomputed/cutoff counters, and per-node 2-bit evaluation pulses (`changed` / `cutoff` / `idle`) onto standard VCD signals viewable in GTKWave or `wavetools`.

---

## 11. Real-Time Financial & Macro Feeds (`feeds`)

Integrated directly from [`ohhyeongeun/open-data-api-hub`](https://github.com/ohhyeongeun/open-data-api-hub) using only Python's standard `urllib.request`, `stabilize.feeds` wires zero-key public financial APIs into a live incremental DAG:

- **`SharedMacroCache`**: caches low-frequency official central bank benchmarks (NY Fed EFFR, ECB `USD/KRW`/`USD/JPY`/`EUR/USD` FX & Eurozone AAA 10Y spot yield, Bank of Canada `USD/CAD`) across sessions with a 600-second TTL, keeping per-tick latency around ~350 ms for live exchange polls.
- **Strict No-Fabrication Contract**: regional upstream blocks (e.g., Binance HTTP 451) or transient network errors are surfaced transparently as structured status metadata rather than zero-filled.
- **`LiveMarketFeedEngine`**: diffs incoming Deribit L2 order book snapshots into `MapVar` ($O(|\Delta|)$ delta propagation), gates spot updates through configurable epsilon `Cutoff`, switches dynamic `bind` volatility regimes on live options ATM IV, prices live Black-Scholes Greeks in both USD and live ECB KRW, evaluates compiled Alert DSL rules, and streams JSON snapshots over HTTP/1.1 Server-Sent Events (`GET /api/live/stream`) while releasing session locks between ticks.

---

## 12. Content-Addressed Provenance & FastFreeze Checkpoints (`memento`)

Modeled after Two Sigma's [`memento`](https://github.com/twosigma/memento), [`uberjob`](https://github.com/twosigma/uberjob), and [`fastfreeze`](https://github.com/twosigma/fastfreeze), `stabilize.memento` extends per-node stabilization memory into a persistent, content-addressed cache and checkpointing layer:

- **Canonical SHA-256 Provenance Digests (`compute_digest`)**: deterministically serializes `(fn_name, fn_version, inputs)` (recursively canonicalizing dicts, lists, tuples, floats, and dataclasses) into a SHA-256 key.
- **`MementoStore` + `memento_map` / `memento_map2`**: wraps incremental DAG transforms so that when inputs oscillate back to previously observed values — or when a new process reloads an optional JSON disk cache — downstream computations return the cached output in $O(1)$ without re-executing the expensive user function, while recording full `ProvenanceRecord` lineage metadata.
- **`CheckpointManager` (`FastFreezeCheckpoint`)**: freezes named `State` variables and active provenance digests into portable JSON snapshots (`freeze`), computes structural diffs between checkpoints (`diff_checkpoints`), and restores live DAG variables atomically (`restore`) with an inline Patience Diff report.

---

## 13. Dominant Resource Fairness Multi-Resource Scheduler (`cook`)

Inspired by Two Sigma's [`Cook`](https://github.com/twosigma/Cook) fair-share batch scheduler, `stabilize.cook` implements multi-resource Dominant Resource Fairness (DRF) over heterogeneous `(cpu, mem_gb, gpu)` clusters:

- **Dominant Share Allocation**: for each user $u$ with running allocation $(c_u, m_u, g_u)$ on a cluster of capacity $(C, M, G)$, the dominant share is $s_u = \max(c_u / C, m_u / M, g_u / G)$. Pending jobs are dispatched greedily to the user with the lowest dominant share, breaking ties by priority and submission order.
- **Intelligent DRF Preemption**: when a high-priority, low-share user submits an urgent job that cannot fit in free capacity, `CookScheduler` identifies lower-priority running jobs belonging to users with strictly higher dominant share, preempts the minimal set needed to free CPU/RAM/GPU headroom, dispatches the urgent job, and automatically re-queues preempted jobs as `PREEMPTED` so they resume cleanly once capacity frees up — preventing head-of-line starvation.

---

## 14. Contextual Failure Diagnostics (`marbles`)

Inspired by Two Sigma's [`marbles`](https://github.com/twosigma/marbles), `stabilize.marbles` replaces opaque `AssertionError` tracebacks with structured diagnostic blocks:

- `assert_marble(condition, note=..., context=..., expected=..., actual=...)` and `assert_dag_invariant(state, note=..., context=...)` raise `MarbleAssertionError` containing the human-readable **Note** (domain rationale), sorted **Context** key-value pairs, **Expected** vs. **Actual** snapshots, and an automatic `patdiff` block whenever string or structured outputs diverge.

---

## 15. High-Assurance Message Queuing (`blazingmq`)

Inspired by Bloomberg's [`blazingmq`](https://github.com/bloomberg/blazingmq), `stabilize.blazingmq` provides a deterministic in-process broker whose live metrics feed directly into `stabilize.State`:

- **Three Routing Modes (`RoutingMode`)**: `PRIORITY` delivers strictly to the highest-priority online consumer and fails over in-flight messages immediately when that consumer goes offline; `FANOUT` maintains independent per-app queues and confirmation cursors; `BROADCAST` delivers fire-and-forget to all currently online consumers without retention.
- **Poison Pill Quarantine & Backpressure**: messages rejected (`nack`) up to `max_delivery_attempts` transition to `POISON_PILL` and move into `dead_letters`; `dedup_key` suppresses duplicate publishes; high/low watermark thresholds toggle `backpressure_active` with hysteresis and update an attached `State` `Var[QueueMetrics]` (`attach_state(state)`).

---

## 16. Stabilization Memory Profiler & Budget Assertions (`memray`)

Inspired by Bloomberg's [`memray`](https://github.com/bloomberg/memray) and [`pytest-memray`](https://github.com/bloomberg/pytest-memray), `stabilize.memray` wraps Python's built-in `tracemalloc` under a thread-safe lock with zero native or third-party dependencies:

- **`MemoryProfiler` & `profile_stabilize`**: captures exact peak high-watermark delta, post-GC net retained delta (leak signal), logarithmic allocation size histograms, and top allocating `file:line` Python hotspots.
- **`assert_memory_limit(max_bytes, fn)`**: enforces strict peak allocation budgets in tests and CI pipelines, raising `MemoryLimitExceededError` with a `pytest-memray`-style allocation report on violation.

---

## 17. Multivariate Time-Series Causal Discovery (`causal`)

Inspired by Bloomberg's [`causal-ts`](https://github.com/bloomberg/causal-ts), `stabilize.causal` learns directed lagged causal graphs from stationary and nonstationary multivariate time series using pure-Python OLS partial correlations and Granger F-tests:

- **Nonstationary Time-Index Conditioning (`CDNOTS`-style)**: when `include_time_index=True`, every conditional independence test controls for linear and quadratic time-index covariates in addition to target autoregressive lags, eliminating spurious edges induced by shared secular market trends.
- **Live Incremental Compilation (`compile_causal_dag`)**: compiles significant discovered edges directly into `stabilize.State` predictive nodes (`unordered_array_fold` over weighted parent `Var` signals) so shocks propagate immediately with strict topological invariants.




## 18. SystemVerilog RTL Analyzer & DAG-to-HDL Compiler (`stabilize.rtl`)

Inspired by IMC Trading's [`svlangserver`](https://github.com/imc-trading/svlangserver), `stabilize.rtl` indexes SystemVerilog `module` / `interface` / `package` blocks, ANSI ports, parameters, and submodule instantiations, runs static RTL lint rules (`SV001`–`SV006`), builds the top-down instantiation hierarchy tree, and compiles any live `stabilize.State` DAG into a height-pipelined FPGA SystemVerilog module (`dag_stage_cell` + top module).

## 19. Switch LANZ Microbursts, NIC Watcher & Host Telemetry (`stabilize.telemetry`)

Inspired by IMC Trading's [`telerista`](https://github.com/imc-trading/telerista), [`ifwatch`](https://github.com/imc-trading/ifwatch), and [`peekaboo`](https://github.com/imc-trading/peekaboo):

- `LanzTelemetryMonitor` stores per-port Arista LANZ queue readings in a `MapVar` and maintains total queue depth, TX drops, and congested port count in $O(|\Delta|)$ via `IncrMap.unordered_fold`.
- `InterfaceWatcher` tracks low-latency NIC operstate and flaps, publishes netlink-style events to a `BROADCAST` `BlazingQueue`, and generates Patience Diffs across state transitions.
- `collect_host_peekaboo` inspects read-only OS/CPU/RAM/NIC runtime telemetry with zero external dependencies.

## 20. Algorithmic Execution, Market Impact, TCA & A/B Lab (`stabilize.execution`)

Inspired by Millennium's *Central Liquidity Strategies / Execution Services* quantitative research domain:

- `build_schedule` generates TWAP, U-shaped VWAP, POV, and Almgren–Chriss IS trajectories with optional alpha-driven urgency tilt.
- `MarketImpactModel` combines temporary impact ($\eta\sigma p^{0.6}$), permanent impact ($\gamma\sigma Q/V$), and the square-root law for pre-trade cost and timing-risk estimation.
- `simulate_execution` routes child orders across internal crossing, mid-point dark pools, and lit venues with per-venue information leakage, producing exact additive Perold implementation shortfall attribution (alpha, timing, permanent, leakage, spread, temporary, fees, opportunity).
- `IntradayAlphaModel` blends multi-timescale decaying signals inside a `stabilize.State` DAG; `run_ab_experiment` performs cluster-randomised Welch *t*-tests on correlated symbol-day parent orders alongside the naive order-level test; `TcaMonitor` maintains an $O(|\Delta|)$ `IncrMap` blotter.
