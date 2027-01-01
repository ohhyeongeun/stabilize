# stabilize

[![CI](https://github.com/ohhyeongeun/stabilize/actions/workflows/ci.yml/badge.svg)](https://github.com/ohhyeongeun/stabilize/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)](https://www.python.org/downloads/)
[![Zero Dependencies](https://img.shields.io/badge/dependencies-0-brightgreen.svg)](#installation)
[![Typed](https://img.shields.io/badge/typing-strict%20PEP%20561-3178c6.svg)](src/stabilize/py.typed)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

**English** · [한국어](docs/README.ko.md) · [简体中文](docs/README.zh-CN.md)

**Glitch-free self-adjusting computation for Python** — dynamic incremental DAGs, diff-propagating L2/L3 order books, hierarchical timing wheels, typed Python Alert DSL & Meta-Alerts, deterministic structured concurrency, Dominant Resource Fairness (DRF) job scheduling, SHA-256 content-addressed provenance & FastFreeze checkpoints, BlazingMQ-style message queuing, Memray-style memory profiling & budget guards, Causal-TS nonstationary causal discovery, Patience Diff, expect-testing, live financial API streaming, and Perfetto/Speedscope/VCD/HTML traces.

Designed from the open-source engineering architectures of [Jane Street (`github.com/janestreet`)](https://github.com/janestreet), [Hudson River Trading (`github.com/hudson-trading`)](https://github.com/hudson-trading), [Two Sigma (`github.com/twosigma`)](https://github.com/twosigma), [Bloomberg (`github.com/bloomberg`)](https://github.com/bloomberg), [IMC Trading (`github.com/imc-trading`)](https://github.com/imc-trading), and algorithmic execution & TCA research concepts from Millennium Execution Services, engineered in pure, strictly typed Python 3.10+ with **zero runtime dependencies**.

---

## Lineage from `janestreet`, `hudson-trading`, `twosigma` & `bloomberg`

Jane Street, Hudson River Trading (HRT), Two Sigma, Bloomberg, IMC Trading, and Millennium-style execution research span complementary high-assurance quantitative systems libraries built around strict topological invariants, zero-glitch incremental propagation, deterministic concurrency, typed observability, fair multi-resource compute scheduling, content-addressed memoization, resilient message queuing, memory profiling, and nonstationary causal discovery. `stabilize` unifies these lineages in a single composable Python library:

### Jane Street (`github.com/janestreet`)

| `stabilize` Module | Jane Street Inspiration | Core Algorithmic Idea |
|---|---|---|
| [`stabilize.engine`](src/stabilize/engine.py), [`heaps`](src/stabilize/heaps.py), [`scope`](src/stabilize/scope.py), [`cutoff`](src/stabilize/cutoff.py) | [`janestreet/incremental`](https://github.com/janestreet/incremental) | Height-bucketed `RecomputeHeap` (intrusive $O(1)$ doubly-linked lists), dynamic `bind` with lexical `Scope` invalidation, `AdjustHeightsHeap` topological height repair & cycle detection, `Observer` necessity refcounting, `Cutoff` pruning, `freeze`, and `unordered_array_fold` with periodic floating-point drift reset. |
| [`stabilize.incr_map`](src/stabilize/incr_map.py) | [`janestreet/incr_map`](https://github.com/janestreet/incr_map) | Dirty-key `MapVar` + `IncrMap` propagating compact `MapDiff` deltas (`added`, `removed`, `updated`) through `map_values`, `filter_map`, `merge`, `unordered_fold`, `subrange`, and `index_by` in $O(|\Delta|)$ instead of $O(N)$. |
| [`stabilize.timing_wheel`](src/stabilize/timing_wheel.py), [`clock`](src/stabilize/clock.py) | [`janestreet/core`](https://github.com/janestreet/core) (`Timing_wheel`) & `Incremental.Clock` | Multi-level cascading hierarchical timing wheel ($O(1)$ amortized alarm add/cancel/fire) driving a deterministic incremental virtual `Clock` (`at`, `after`, `at_intervals`, `step_function`, `snapshot`). |
| [`stabilize.trace`](src/stabilize/trace.py) | [`janestreet/magic-trace`](https://github.com/janestreet/magic-trace) & `Incremental.save_dot` | Flight-recorder ring-buffer `Tracer` emitting Perfetto/Chrome Trace Event JSON (`ui.perfetto.dev`), Graphviz DOT, and a zero-dependency interactive HTML DAG & cycle scrubber. |
| [`stabilize.patdiff`](src/stabilize/patdiff.py), [`expect`](src/stabilize/expect.py) | [`janestreet/patdiff`](https://github.com/janestreet/patdiff) & [`janestreet/ppx_expect`](https://github.com/janestreet/ppx_expect) | Genuine Patience Diff (unique-line Patience Sorting LIS anchors + recursive alignment + word-level refinement) powering crisp diffs and `ExpectBuffer` / `.corrected` snapshot verification. |

### Hudson River Trading (`github.com/hudson-trading`)

| `stabilize` Module | Hudson River Trading Inspiration | Core Algorithmic Idea |
|---|---|---|
| [`stabilize.bookbuilder`](src/stabilize/bookbuilder.py) | [`hudson-trading/wwhrt-bookbuilder-workshop`](https://github.com/hudson-trading/wwhrt-bookbuilder-workshop) | Level-3 order-by-order exchange `L3BookBuilder` (`ADD` / `MODIFY` / `EXECUTE` / `DELETE`) with $O(1)$ order lookup, strict FIFO price-time queues (shrink keeps priority, grow moves to back), synced live into `IncrMap` depth and imbalance. |
| [`stabilize.alerts`](src/stabilize/alerts.py) | [`hudson-trading/heracles-ql`](https://github.com/hudson-trading/heracles-ql) | Typed Python Alerting DSL (`Metric`, `abs()`, `rolling_avg()`, `delta()`, `&`/`|`/`~`) rendering MetricsQL expressions and compiling directly into `State` DAG nodes with `for_cycles` hysteresis + `compile_meta_alerts` detecting flapping & alert storms. |
| [`stabilize.corral`](src/stabilize/corral.py) | [`hudson-trading/corral`](https://github.com/hudson-trading/corral) | Deterministic structured concurrency (`Scheduler`, `sleep_for`, `all_of`, `any_of`, `most_of`) running on `TimingWheel` virtual ticks with zero wall-clock sleeps and automatic sibling cancellation (zero leaked tasks). |
| [`stabilize.trace`](src/stabilize/trace.py) (`export_speedscope`, `export_vcd`) | [`hudson-trading/chronon`](https://github.com/hudson-trading/chronon) & [`hudson-trading/wavetools`](https://github.com/hudson-trading/wavetools) | Multi-format trace export to Speedscope JSON (`speedscope.app`) and IEEE 1364 `.vcd` hardware waveforms viewable in GTKWave / `wavetools`. |

### Two Sigma (`github.com/twosigma`)

| `stabilize` Module | Two Sigma Inspiration | Core Algorithmic Idea |
|---|---|---|
| [`stabilize.cook`](src/stabilize/cook.py) | [`twosigma/Cook`](https://github.com/twosigma/Cook) | Dominant Resource Fairness (DRF) multi-resource scheduler (`CookScheduler`, `ResourcePool` CPU/RAM/GPU) allocating cluster capacity by lowest user dominant share with intelligent DRF preemption preventing head-of-line starvation. |
| [`stabilize.memento`](src/stabilize/memento.py) | [`twosigma/memento`](https://github.com/twosigma/memento), [`twosigma/uberjob`](https://github.com/twosigma/uberjob) & [`twosigma/fastfreeze`](https://github.com/twosigma/fastfreeze) | SHA-256 content-addressed provenance cache (`MementoStore`, `memento_map`, `memento_map2` with optional JSON disk store) eliminating redundant recomputes on oscillating inputs, paired with `CheckpointManager` (`freeze` / `restore` with Patience Diff). |
| [`stabilize.marbles`](src/stabilize/marbles.py) | [`twosigma/marbles`](https://github.com/twosigma/marbles) | Contextual failure diagnostics (`assert_marble`, `assert_dag_invariant`, `MarbleAssertionError`) enriching test and invariant failures with human-readable `Note`, structured `Context`, `Expected`/`Actual` values, and Patience Diffs. |

### Bloomberg (`github.com/bloomberg`)

| `stabilize` Module | Bloomberg Inspiration | Core Algorithmic Idea |
|---|---|---|
| [`stabilize.blazingmq`](src/stabilize/blazingmq.py) | [`bloomberg/blazingmq`](https://github.com/bloomberg/blazingmq) | High-assurance broker (`BlazingQueue`) supporting `PRIORITY` failover, multi-app `FANOUT`, and `BROADCAST` routing, `dedup_key` deduplication, high/low watermark backpressure, Poison Pill dead-letter quarantine, and live `State` DAG metric observers. |
| [`stabilize.memray`](src/stabilize/memray.py) | [`bloomberg/memray`](https://github.com/bloomberg/memray) & [`bloomberg/pytest-memray`](https://github.com/bloomberg/pytest-memray) | Zero-dependency `tracemalloc`-backed memory profiler (`MemoryProfiler`, `profile_stabilize`, `assert_memory_limit`) capturing peak high-watermark KiB, post-GC retained delta (leak detection), logarithmic size histograms, top hotspots, and hard memory budget checks. |
| [`stabilize.causal`](src/stabilize/causal.py) | [`bloomberg/causal-ts`](https://github.com/bloomberg/causal-ts) | Multivariate time-series lagged partial correlation & Granger F-test causal discovery (`discover_causal_graph`) with `CDNOTS`-style nonstationary time-index conditioning that suppresses spurious trend links and compiles directly into live `State` predictive DAGs (`compile_causal_dag`). |

---

## Why `stabilize`?

Naive reactive/observer libraries traverse graphs recursively (DFS), which produces **glitches** (downstream nodes firing multiple times on inconsistent intermediate diamond states) and **phantom recomputations** (stale dynamic branches throwing errors like `ZeroDivisionError` before an upstream guard flips).

`stabilize` enforces Jane Street's two core topological invariants at runtime (verifiable at any point with `state.check_invariants()`):

1. **Edge Height Invariant:** For every necessary edge `child -> parent`, `child.height < parent.height`. Draining `RecomputeHeap` in strictly ascending height order guarantees every affected node evaluates **at most once** per `stabilize()` cycle.
2. **Bind Scope Height Invariant:** Every node created on the right-hand side of `bind(lhs, fn)` satisfies `bind.lhs_change.height < rhs_node.height`. When both `lhs` and an external input change in the same cycle, `lhs_change` always runs *first*, invalidating and unlinking the obsolete RHS subgraph before any dead node can execute.

```mermaid
flowchart BT
    subgraph H0 ["Height 0 (Inputs)"]
        S["spot:AAPL (Var, abs_tol=0.05)"]
        V["VIX (Var)"]
        C["clock:now (TimingWheel)"]
    end
    subgraph H1 ["Height 1"]
        R["vol_regime (Map)"]
        T["tau (Map)"]
    end
    subgraph H2 ["Height 2 (Dynamic Scope)"]
        BL["bind:lhs_change"]
    end
    subgraph H3 ["Height 3 (RHS Scope)"]
        SV["stress_vol (Map, created_in=bind)"]
    end
    subgraph H4 ["Height 4"]
        BM["effective_vol (BindMain)"]
    end
    subgraph H5 ["Height 5"]
        OPT["AAPL_195C (Map3 Black-Scholes)"]
    end
    subgraph H6 ["Height 6 (Observed)"]
        PV["portfolio_pv (UnorderedArrayFold)"]
    end

    V --> R --> BL --> BM
    V --> SV --> BM
    S --> OPT
    BM --> OPT
    C --> T --> OPT
    OPT --> PV
```

---

## Installation

Requires Python 3.10+. Zero runtime dependencies.

```bash
git clone https://github.com/ohhyeongeun/stabilize.git
cd stabilize
pip install -e ".[dev]"
```

---

## Quickstart

### 1. Glitch-Free DAG, Epsilon Cutoffs & Dynamic `bind`

```python
from stabilize import Cutoff, Incr, State

state = State()
denom = state.var(2.0, label="denom")
use_inverse = state.var(True, label="use_inverse")

def safe_branch(enabled: bool) -> Incr[float]:
    if not enabled:
        return state.const(0.0, label="fallback")
    # Created inside bind's dynamic scope -> height > bind.lhs_change.height
    return denom.watch().map(lambda d: 1.0 / d, label="inv_denom")

safe_div = state.bind(use_inverse.watch(), safe_branch, label="safe_div")
scaled = safe_div.map(lambda x: x * 100.0, cutoff=Cutoff.abs_tol(1e-6))

obs = state.observe(scaled)
state.stabilize()
assert obs.value() == 50.0

# Even when denom drops to 0.0 AND use_inverse flips to False in the SAME cycle,
# bind.lhs_change invalidates `inv_denom` BEFORE it can ever execute (no ZeroDivisionError!).
denom.set(0.0)
use_inverse.set(False)
state.stabilize()
assert obs.value() == 0.0
state.check_invariants()
```

### 2. $O(|\Delta|)$ Diff-Propagating Collections (`IncrMap`)

```python
from stabilize import MapVar, State

state = State()
book = MapVar(state, {"L0": (100.0, 50.0), "L1": (99.95, 120.0)}, label="bids")

total_notional = (
    book.watch()
    .map_values(lambda _lvl, pq: pq[0] * pq[1])
    .unordered_fold(
        init=0.0,
        add=lambda acc, _k, v: acc + v,
        remove=lambda acc, _k, v: acc - v,
        full_compute_every_n_changes=5000,  # periodic float drift reset
    )
)

obs = state.observe(total_notional)
state.stabilize()
print(obs.value())  # 16994.0

# Updating 1 key in a 10,000-level book evaluates only 1 map_values call + 1 fold update
book.set("L0", (100.0, 80.0))
state.stabilize()
print(obs.value())  # 19994.0
```

### 3. Deterministic Virtual `Clock` Backed by a Hierarchical `TimingWheel`

```python
from stabilize import BeforeOrAfter, Clock, State

state = State()
clock = Clock(state, start=0.0, tick_duration=0.01)

price = state.var(100.0)
regime = clock.step_function("PRE_OPEN", [(0.5, "OPEN"), (2.0, "CLOSE")])
fixing = clock.snapshot(price.watch(), at=1.0)  # freezes once at t=1.0, detaches forever

o_regime = state.observe(regime)
o_fixing = state.observe(fixing)
state.stabilize()
assert o_regime.value() == "PRE_OPEN" and o_fixing.value() is None

price.set(104.25)
clock.advance_clock_to(1.0)
state.stabilize()
assert o_regime.value() == "OPEN" and o_fixing.value() == 104.25

price.set(200.0)
clock.advance_clock_to(2.0)
state.stabilize()
assert o_regime.value() == "CLOSE" and o_fixing.value() == 104.25
```

### 4. Flight-Recorder Tracing, Perfetto JSON, Graphviz DOT & Interactive HTML

```python
from stabilize import State, Tracer, export_chrome_trace, export_dot, export_html_report

tracer = Tracer(max_cycles=256)
state = State(tracer=tracer)
# ... build DAG, observe, mutate, and call state.stabilize() ...

export_chrome_trace(tracer, "stabilize.trace.json")  # Open in https://ui.perfetto.dev
export_dot(state, path="dag.dot")                     # Render with Graphviz `dot -Tsvg`
export_html_report(state, tracer, path="report.html") # Standalone interactive inspector
```

### 5. Patience Diff & `ExpectBuffer`

```python
from stabilize import ExpectBuffer, format_patdiff

diff = format_patdiff("regime: NORMAL\ndelta: +5.71\n", "regime: STRESS\ndelta: +4.05\n")
print(diff)

buf = ExpectBuffer()
buf.print("regime: STRESS")
buf.expect("""
    regime: STRESS
""")
```

---

## Benchmarks

Measured with `python -m stabilize bench` (Python 3.12, single core, zero C extensions):

| Benchmark | Workload | Incremental (`stabilize`) | Naive Full Recompute | Speedup | Numerical Drift |
|---|---|---:|---:|---:|---:|
| **Option Portfolio Greeks DAG** (`map3` + `unordered_array_fold` + `Cutoff`) | 1,000 Black-Scholes options across 50 underlyings, 500 single-underlying ticks | **104.8 ms** (11,500 node evals) | 2,280.4 ms (500,000 evals) | **21.8x** | `0.00e+00` |
| **`IncrMap` L2 Order Book** (`MapVar` + `map_values` + `unordered_fold`) | 5,000 price levels, 1,000 quote updates | **26.5 ms** | 399.9 ms | **15.1x** | `1.12e-08` |
| **Hierarchical `TimingWheel`** (`level_bits=(8, 6, 6, 6)`) | 20,000 alarms scheduled, cascaded & fired | **82.2 ms total** | — | **243,385 alarms/s** | exact tick order |

Speedup on both the Portfolio DAG and `IncrMap` benchmarks grows linearly ($O(N / |\Delta|)$) as graph/map cardinality increases.

---

## Interactive Web Workbench & Live Financial APIs

Try the live 12-tab interactive web workbench directly in your browser (running the live Python `stabilize` engine connected to real zero-key public financial APIs from [`ohhyeongeun/open-data-api-hub`](https://github.com/ohhyeongeun/open-data-api-hub) via Server-Sent Events):

- **Live Site:** https://stabilize-workbench-4t5wmjiylq-de.a.run.app
- **Live Zero-Key Upstream Feeds (`stabilize.feeds`):**
  - **Deribit Public API:** Real-time `BTC-PERPETUAL` / `ETH-PERPETUAL` Level-2 order books streamed into `IncrMap` ($O(|\Delta|)$) and live BTC options ATM Implied Volatility driving dynamic `bind` regimes.
  - **Official Central Banks (cached via `SharedMacroCache`):** NY Fed Effective Federal Funds Rate (EFFR → Black-Scholes risk-free rate), ECB FX (`USD/KRW`, `USD/JPY`, `EUR/USD`) & Eurozone AAA 10Y spot yield, and Bank of Canada `USD/CAD`.
  - **Binance USD-M Futures:** Probed alongside Deribit; honors `open-data-api-hub`'s strict data contract (regional HTTP 451 or upstream failures are surfaced transparently without fabricating zeros).

Or launch the exact same zero-dependency web workbench or live CLI locally:

```bash
# Start the 12-tab interactive web workbench (Live API Feed SSE, DAG, L2/L3 Book, Timing Wheel, Alert DSL, Corral, Cook/Memento, BlazingMQ/Memray/Causal-TS, FPGA RTL & Telemetry, Algo Execution & TCA, Patience Diff, Benchmarks)
stabilize serve --port 8080

# Stream real-time open-data-api-hub feeds into stabilize right in your terminal
stabilize live --ticks 3 --interval 2.0 --instrument BTC-PERPETUAL

# Run the full benchmark suite (add --json for machine-readable output)
stabilize bench

# Run the live multi-asset Black-Scholes Greeks + bind regime + Patience Diff demo
stabilize demo

# Export interactive HTML DAG inspector, Perfetto JSON, Speedscope JSON, VCD waveform, and Graphviz DOT
stabilize trace --html report.html --chrome trace.json --speedscope trace.speedscope.json --vcd trace.vcd --dot dag.dot

# Compute a Patience Diff between two text files
stabilize diff old.txt new.txt --color
```

Runnable standalone examples live in [`examples/`](examples/):

- [`examples/portfolio_risk.py`](examples/portfolio_risk.py) — Black-Scholes Greeks, dynamic VIX regime `bind`, epsilon `Cutoff`, and `Clock` theta decay.
- [`examples/orderbook_l2.py`](examples/orderbook_l2.py) — Incremental Level-2 Limit Order Book (`IncrMap.subrange`, `map_values`, `unordered_fold`).
- [`examples/reactive_spreadsheet.py`](examples/reactive_spreadsheet.py) — Dynamic formula engine with `bind` and Graphviz DOT export.

---

## Verification & Development

`stabilize` includes a randomized differential fuzzer ([`tests/test_randomized_oracle.py`](tests/test_randomized_oracle.py)) that generates dynamic DAGs mixing `Var`, `Map`, `Map2`, `If`, `Bind`, `Cutoff`, `UnorderedArrayFold`, and `Observer` attach/detach churn — asserting exact equivalence against a stateless reference evaluator, zero glitches per cycle, and `state.check_invariants()` after **every single stabilization**.

```bash
pytest -v
mypy --strict src tests examples main.py
ruff check src tests examples main.py
```

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for a deep dive into the internal data structures and invariants, and [`CONTRIBUTING.md`](CONTRIBUTING.md) for contribution guidelines.

---

## Acknowledgments

Inspired by the open-source engineering of [Jane Street](https://github.com/janestreet) (`incremental`, `incr_map`, `core`, `magic-trace`, `patdiff`, `ppx_expect`), [Hudson River Trading](https://github.com/hudson-trading) (`wwhrt-bookbuilder-workshop`, `heracles-ql`, `corral`, `chronon`, `wavetools`), [Two Sigma](https://github.com/twosigma) (`Cook`, `memento`, `uberjob`, `fastfreeze`, `marbles`), [Bloomberg](https://github.com/bloomberg) (`blazingmq`, `memray`, `pytest-memray`, `causal-ts`), [IMC Trading](https://github.com/imc-trading) (`svlangserver`, `telerista`, `ifwatch`, `peekaboo`), Millennium Execution Services algorithmic execution & TCA research concepts, and real-time public financial data connectors from [`ohhyeongeun/open-data-api-hub`](https://github.com/ohhyeongeun/open-data-api-hub). `stabilize` is an independent clean-room Python implementation and is not affiliated with or endorsed by Jane Street, Hudson River Trading, Two Sigma, Bloomberg, IMC Trading, or Millennium.

## License

MIT — see [`LICENSE`](LICENSE).
