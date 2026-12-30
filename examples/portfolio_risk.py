"""Real-world example: Streaming Multi-Asset Portfolio Greeks & Dynamic Hedge Engine.

Demonstrates:
- Glitch-free topological stabilization across Black-Scholes pricing DAGs
- Epsilon ``Cutoff.abs_tol`` filtering sub-tick market microstructure noise
- Dynamic volatility regime switching via ``State.bind`` with scope invalidation
- Deterministic time-to-expiry theta decay via ``Clock``
- Perfetto/Chrome Trace JSON and interactive HTML DAG report generation
"""

from __future__ import annotations

from stabilize.cli import build_demo_engine


def main() -> None:
    state, tracer, transcript = build_demo_engine()
    print("\n".join(transcript))
    print(
        f"\nSummary: {state.stats.stabilizations} cycles, "
        f"{state.stats.num_nodes_recomputed} recomputations, "
        f"{state.stats.num_nodes_cutoff} cutoffs, "
        f"{state.stats.num_nodes_invalidated} invalidated bind-scope nodes."
    )
    for rec in tracer.cycles:
        print(
            f"  cycle #{rec.stabilization_num}: "
            f"{rec.num_recomputed} recomputed ({rec.num_cutoff} cutoff) "
            f"in {rec.duration_ns / 1000.0:.1f} us"
        )


if __name__ == "__main__":
    main()
