# Changelog

All notable changes to `stabilize` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.6.0] - 2027-01-01

### Added
- **IMC Trading-inspired FPGA RTL & Low-Latency Telemetry (`stabilize.rtl`, `stabilize.telemetry`)**:
  - `parse_systemverilog` (`svlangserver`-inspired) — indexes SystemVerilog modules/interfaces/packages, ANSI ports, parameters, instantiation hierarchy, and runs static RTL lint (`SV001`–`SV006`).
  - `export_dag_to_sv` — compiles any live `stabilize.State` DAG into height-pipelined FPGA SystemVerilog (`dag_stage_cell` + top module).
  - `LanzTelemetryMonitor` (`telerista`-inspired) — tracks Arista LANZ switch queue microbursts and TX drops in $O(|\Delta|)$ via `MapVar` / `IncrMap.unordered_fold`.
  - `InterfaceWatcher` (`ifwatch`-inspired) — streams netlink-style NIC link-flap events through a `BROADCAST` `BlazingQueue` with Patience Diff state deltas.
  - `collect_host_peekaboo` (`peekaboo`-inspired) — read-only runtime host hardware & NIC inspector.
- **Millennium Execution Services-inspired Algorithmic Execution, Market Impact & TCA (`stabilize.execution`)**:
  - `build_schedule` & `intraday_volume_profile` — TWAP, U-shaped VWAP, POV, and Almgren–Chriss IS schedulers with alpha urgency tilt.
  - `MarketImpactModel` — Almgren et al. temporary/permanent impact + square-root law pre-trade cost & timing risk.
  - `simulate_execution` & `DEFAULT_VENUES` — smart order routing across internal crossing, mid-point dark pools, and lit venues with information leakage and exact additive Perold IS attribution.
  - `IntradayAlphaModel` — multi-timescale decaying intraday alpha blended inside a `stabilize.State` DAG.
  - `run_ab_experiment` & `welch_t_test` — cluster-randomised A/B experiments on correlated symbol-day parent orders (cluster Welch *t*-test vs naive order-level test, market-adjusted control variate).
  - `TcaMonitor` — incremental $O(|\Delta|)$ `IncrMap` post-trade TCA blotter.
- **Web Workbench & REST API (`stabilize.webapp`, 12 tabs, EN/KO/ZH)**:
  - New **FPGA RTL & Telemetry** tab (`/api/rtl`, `/api/telemetry`) and **Algo Execution & TCA** tab (`/api/execution`).
  - Expanded EN/KO/ZH i18n dictionary to 688 keys with full parity.

## [0.5.0] - 2026-12-31

### Added
- **High-Assurance Message Queue Broker (`stabilize.blazingmq`)** inspired by `bloomberg/blazingmq`:
  - `BlazingQueue`, `RoutingMode` (`PRIORITY` failover, multi-app `FANOUT`, `BROADCAST`), `QueueMessage`, `ConsumerHandle`, `DeliveryEvent`, and `QueueMetrics`.
  - Built-in Poison Pill quarantine (`dead_letters` after `max_delivery_attempts`), `dedup_key` duplicate suppression, TTL expiration, high/low watermark backpressure hysteresis, and live `attach_state(state)` DAG metric observation.
- **Stabilization Memory Profiler & Budget Assertions (`stabilize.memray`)** inspired by `bloomberg/memray` & `bloomberg/pytest-memray`:
  - `MemoryProfiler`, `MemoryReport`, `AllocationHotspot`, `HistogramBucket`, `profile_stabilize()`, and `assert_memory_limit()` (`MemoryLimitExceededError`) built over stdlib `tracemalloc` with zero external dependencies.
  - Captures peak high-watermark KiB, post-GC net retained delta (leak detection), logarithmic allocation histograms, and top Python `file:line` allocating hotspots.
- **Multivariate Time-Series Causal Structure Discovery (`stabilize.causal`)** inspired by `bloomberg/causal-ts`:
  - `discover_causal_graph()`, `CausalGraph`, `CausalEdge`, `generate_quant_causal_dataset()`, and `compile_causal_dag()`.
  - Pure-Python lagged partial correlation & Granger F-tests with toggleable `CDNOTS`-style nonstationary time-index conditioning that suppresses spurious secular drift links, plus direct compilation of discovered causal edges into live `stabilize.State` predictive DAG nodes.
- **10-Tab Multilingual Web Workbench (`stabilize.webapp`)**: added `BlazingMQWorkbench` (`GET/POST /api/blazingmq`), `MemrayWorkbench` (`GET/POST /api/memray`), and `CausalWorkbench` (`GET/POST /api/causal`), plus the interactive **Messaging, Memory & Causal** tab across English, Korean (`한국어`), and Simplified Chinese (`简体中文`).

## [0.4.0] - 2026-12-31

### Added
- **Content-Addressed Provenance Cache & FastFreeze Checkpoints (`stabilize.memento`)** inspired by `twosigma/memento`, `twosigma/uberjob`, and `twosigma/fastfreeze`:
  - `MementoStore`, `ProvenanceRecord`, `compute_digest`, `memento_map`, and `memento_map2` memoizing expensive incremental computations by canonical SHA-256 `(fn_name, fn_version, inputs)` provenance digests (supporting optional JSON disk persistence and instant zero-recompute cache hits on oscillating inputs).
  - `FastFreezeCheckpoint` & `CheckpointManager` (`freeze`, `restore`, `diff_checkpoints`) serializing live DAG variable states and provenance digests into portable JSON snapshots with Patience Diff rollback reports.
- **Dominant Resource Fairness Multi-Resource Scheduler (`stabilize.cook`)** inspired by `twosigma/Cook`:
  - `CookScheduler`, `ResourcePool` (CPU/RAM/GPU), `CookJob`, `JobStatus`, and `PreemptionEvent` scheduling research/compute jobs strictly by lowest user dominant share (`max(cpu/cap, mem/cap, gpu/cap)`), with intelligent DRF preemption preventing head-of-line starvation when high-priority low-share users submit urgent jobs.
- **Contextual Diagnostics & DAG Invariant Assertions (`stabilize.marbles`)** inspired by `twosigma/marbles`:
  - `MarbleAssertionError`, `assert_marble`, `assert_dag_invariant`, and `format_marble_failure` enriching assertion failures with human-readable `Note`, structured `Context`, `Expected`/`Actual` snapshots, and automatic Patience Diffs.
- **9-Tab Multilingual Web Workbench (`stabilize.webapp`)**: added `CookWorkbench` (`GET/POST /api/cook`) and `MementoWorkbench` (`GET/POST /api/memento`), plus the interactive **Fair Scheduler & Provenance** tab across English, Korean (`한국어`), and Simplified Chinese (`简体中文`).

## [0.3.0] - 2026-12-31

### Added
- **Live Financial & Macro API Connectors (`stabilize.feeds`)** integrated directly from [`ohhyeongeun/open-data-api-hub`](https://github.com/ohhyeongeun/open-data-api-hub) with zero runtime dependencies:
  - Live Deribit Level-2 order books (`BTC-PERPETUAL`, `ETH-PERPETUAL`) and live options ATM Implied Volatility (`get_book_summary_by_currency`).
  - Official central bank macro benchmarks cached via thread-safe `SharedMacroCache`: NY Fed EFFR (`fetch_nyfed_effr`), ECB USD/KRW/JPY FX (`fetch_ecb_fx`) & Eurozone AAA 10Y spot yield (`fetch_ecb_yield`), and Bank of Canada `FXUSDCAD` (`fetch_boc_fx`).
  - Optional Binance USD-M Futures ticker (`fetch_binance_futures_ticker`) preserving `open-data-api-hub`'s strict no-fabrication contract (regional HTTP 451 / upstream errors are surfaced transparently, never zero-filled).
- **Live Incremental Pipeline (`LiveMarketFeedEngine`)**: feeds real-time Deribit order book deltas into `IncrMap` ($O(|\Delta|)$), gates spot ticks through configurable epsilon `Cutoff`, switches dynamic `bind` volatility regimes on live ATM IV, converts live Black-Scholes Greeks PV into both USD and live ECB KRW (`₩`), evaluates compiled Alert DSL rules, and diffs consecutive live ticks with `patdiff`.
- **Real-Time Server-Sent Events & REST API (`stabilize.webapp`)**: added `GET /api/live/snapshot`, `POST /api/live/poll`, `GET /api/live/stream` (`text/event-stream` SSE), and `POST /api/live/sync_portfolio` (syncing live NY Fed EFFR into the Portfolio Risk DAG).
- **Live API Feed Workbench Tab & CLI**: upgraded the multilingual (EN / 한국어 / 简体中文) workbench to 8 tabs with real-time SSE streaming, live SVG spot trajectory sparkline, live L2 book, central bank table, upstream latency matrix, and added `stabilize live` CLI streaming command.

## [0.2.0] - 2026-12-31

### Added
- **Level-3 Order-by-Order BookBuilder (`stabilize.bookbuilder`)** inspired by `hudson-trading/wwhrt-bookbuilder-workshop`: $O(1)$ `add_order`, `modify_order` (preserving FIFO priority on quantity reduction, moving to back on quantity increase), `delete_order`, and `execute_order`, synced live into `IncrMap` price levels and `subrange` imbalance nodes.
- **Typed Python Alerting DSL & Meta-Alerts (`stabilize.alerts`)** inspired by `hudson-trading/heracles-ql`: strongly typed `Metric`, `NumericExpr`, `BoolExpr`, `AlertRule` with `abs()`, `rolling_avg()`, `delta()`, MetricsQL expression rendering, `for_cycles` duration hysteresis compiled directly into `State` DAG nodes, plus `compile_meta_alerts` detecting `flapping` and `sustained_storm` conditions.
- **Deterministic Structured Concurrency (`stabilize.corral`)** inspired by `hudson-trading/corral`: `Scheduler`, `sleep_for`, `all_of`, `any_of`, `most_of`, `CancelledError`, and `simulate_gateway_race` running cooperatively on `TimingWheel` virtual ticks with zero wall-clock sleeps and automatic sibling cancellation (zero leaked tasks).
- **Multi-Format Profiling & Hardware Waveforms (`stabilize.trace`)** inspired by `hudson-trading/chronon` & `hudson-trading/wavetools`: `export_speedscope()` (`speedscope.app` JSON profiles) and `export_vcd()` (IEEE 1364 `.vcd` waveforms for GTKWave / `wavetools`), exposed via `stabilize trace --speedscope --vcd` and the web workbench.
- **7-Tab Multilingual Web Workbench (`stabilize.webapp`)**: upgraded EN / 한국어 / 简体中文 interactive workbench adding Level-3 FIFO BookBuilder, Alert DSL & Meta-Alerts, Corral Structured Concurrency SVG Gantt timeline, and Speedscope/VCD download endpoints.

## [0.1.0] - 2026-12-30

### Added
- Core self-adjusting computation engine (`State`, `Incr`, `Var`, `Observer`, `Cutoff`) with intrusive $O(1)$ height-bucketed `RecomputeHeap`, `AdjustHeightsHeap`, cycle detection (`CycleError`), lexical/dynamic `Scope` invalidation for `bind`, `if_`, `freeze`, `unordered_array_fold`, and `State.check_invariants()`.
- Diff-propagating incremental collections (`MapVar`, `IncrMap`, `MapDiff`) with true $O(|\Delta|)$ dirty-key tracking and `map_values`, `filter_map`, `merge`, `unordered_fold`, `subrange`, `index_by`, `lookup`, `keys`, and `length`.
- Multi-level hierarchical `TimingWheel` and deterministic incremental virtual `Clock` (`at`, `after`, `at_intervals`, `step_function`, `snapshot`).
- Flight-recorder stabilization `Tracer` with Perfetto/Chrome Trace Event JSON export, Graphviz DOT export, and standalone interactive HTML DAG & cycle inspector.
- Genuine Patience Diff (`patience_diff`, `refine_words`, `format_patdiff`) and `ExpectBuffer` / `assert_expect` snapshot verifier.
- CLI (`stabilize bench`, `demo`, `trace`, `diff`) and runnable quantitative examples (`portfolio_risk.py`, `orderbook_l2.py`, `reactive_spreadsheet.py`).
- Comprehensive test suite including randomized differential oracle fuzzing and GitHub Actions CI across Python 3.10–3.13.
