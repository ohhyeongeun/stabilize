# Changelog

All notable changes to `stabilize` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-30

### Added
- Core self-adjusting computation engine (`State`, `Incr`, `Var`, `Observer`, `Cutoff`) with intrusive $O(1)$ height-bucketed `RecomputeHeap`, `AdjustHeightsHeap`, cycle detection (`CycleError`), lexical/dynamic `Scope` invalidation for `bind`, `if_`, `freeze`, `unordered_array_fold`, and `State.check_invariants()`.
- Diff-propagating incremental collections (`MapVar`, `IncrMap`, `MapDiff`) with true $O(|\Delta|)$ dirty-key tracking and `map_values`, `filter_map`, `merge`, `unordered_fold`, `subrange`, `index_by`, `lookup`, `keys`, and `length`.
- Multi-level hierarchical `TimingWheel` and deterministic incremental virtual `Clock` (`at`, `after`, `at_intervals`, `step_function`, `snapshot`).
- Flight-recorder stabilization `Tracer` with Perfetto/Chrome Trace Event JSON export, Graphviz DOT export, and standalone interactive HTML DAG & cycle inspector.
- Genuine Patience Diff (`patience_diff`, `refine_words`, `format_patdiff`) and `ExpectBuffer` / `assert_expect` snapshot verifier.
- CLI (`stabilize bench`, `demo`, `trace`, `diff`) and runnable quantitative examples (`portfolio_risk.py`, `orderbook_l2.py`, `reactive_spreadsheet.py`).
- Comprehensive test suite including randomized differential oracle fuzzing and GitHub Actions CI across Python 3.10–3.13.
