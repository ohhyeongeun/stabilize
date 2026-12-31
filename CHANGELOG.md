# Changelog

All notable changes to `stabilize` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
