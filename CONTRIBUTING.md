# Contributing to `stabilize`

Thank you for considering contributing to `stabilize`! This project values algorithmic clarity, strict invariants, zero runtime dependencies, and thorough differential testing.

## Development Setup

```bash
git clone https://github.com/ohhyeongeun/stabilize.git
cd stabilize
pip install -e ".[dev]"
```

## Quality Gates

Before opening a pull request, please ensure all checks pass cleanly:

```bash
pytest -v
mypy --strict src tests examples
ruff check src tests examples
```

## Engineering Guidelines

1. **Zero runtime dependencies:** Keep `src/stabilize/` pure Python 3.10+ standard library only.
2. **Preserve structural invariants:** Any change to graph topology, `bind`, `RecomputeHeap`, or `AdjustHeightsHeap` must keep `State.check_invariants()` passing across all existing tests and randomized differential oracle seeds.
3. **Glitch-freedom is non-negotiable:** No necessary node may recompute more than once in a single `stabilize()` cycle.
4. **Strict typing:** All public and internal APIs must pass `mypy --strict`.
5. **Tests for bug fixes:** Reproduce every bug with a minimal unit test (or a new seed/operator in `tests/test_randomized_oracle.py`).
