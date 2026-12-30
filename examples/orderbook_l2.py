"""Real-world example: Incremental Level-2 Limit Order Book powered by ``IncrMap``.

Maintains bid/ask book depth, top-of-book band notional, and book imbalance
in $O(|\\Delta|)$ per quote event using ``MapVar``, ``subrange``, ``map_values``,
and ``unordered_fold``.
"""

from __future__ import annotations

from stabilize import Cutoff, MapVar, State


def main() -> None:
    state = State()
    bids: MapVar[float, float] = MapVar(
        state,
        {100.00: 120.0, 99.95: 300.0, 99.90: 450.0, 99.50: 800.0},
        label="bids",
    )
    asks: MapVar[float, float] = MapVar(
        state,
        {100.05: 100.0, 100.10: 250.0, 100.15: 400.0, 100.50: 900.0},
        label="asks",
    )

    # Maintain near-touch subrange (within +/- $0.20 of mid) incrementally
    bid_band = bids.watch().subrange(state.const((99.80, 100.05)), label="near_bids")
    ask_band = asks.watch().subrange(state.const((100.00, 100.20)), label="near_asks")

    bid_notional = bid_band.map_values(lambda px, qty: px * qty).unordered_fold(
        init=0.0,
        add=lambda acc, _px, n: acc + n,
        remove=lambda acc, _px, n: acc - n,
        cutoff=Cutoff.abs_tol(1e-6),
        label="near_bid_notional",
    )
    ask_notional = ask_band.map_values(lambda px, qty: px * qty).unordered_fold(
        init=0.0,
        add=lambda acc, _px, n: acc + n,
        remove=lambda acc, _px, n: acc - n,
        cutoff=Cutoff.abs_tol(1e-6),
        label="near_ask_notional",
    )
    imbalance = state.map2(
        bid_notional,
        ask_notional,
        lambda b, a: (b - a) / (b + a) if (b + a) > 0 else 0.0,
        label="order_imbalance",
    )

    obs_bid = state.observe(bid_notional)
    obs_ask = state.observe(ask_notional)
    obs_imb = state.observe(imbalance)

    state.stabilize()
    print(
        f"Init   | near_bid=${obs_bid.value():,.2f} | "
        f"near_ask=${obs_ask.value():,.2f} | imbalance={obs_imb.value():+.4f}"
    )

    # Deep off-touch update ($99.50) does not affect near-touch notional at all!
    recomps_before = state.stats.num_nodes_recomputed
    bids.set(99.50, 1200.0)
    state.stabilize()
    print(
        f"Off-touch update ($99.50) | imbalance={obs_imb.value():+.4f} "
        f"(recomputed={state.stats.num_nodes_recomputed - recomps_before} nodes, "
        f"imbalance untouched via Cutoff)"
    )

    # Sweep top ask ($100.05 removed)
    asks.remove(100.05)
    state.stabilize()
    print(
        f"Sweep  | near_bid=${obs_bid.value():,.2f} | "
        f"near_ask=${obs_ask.value():,.2f} | imbalance={obs_imb.value():+.4f}"
    )


if __name__ == "__main__":
    main()
