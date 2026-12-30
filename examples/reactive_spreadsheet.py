"""Real-world example: Glitch-Free Dynamic Reactive Spreadsheet Formula Engine.

Demonstrates:
- Dynamic cell routing via ``State.bind`` (changing a cell's formula mode rewires the DAG)
- Automatic cycle detection via ``AdjustHeightsHeap`` (``CycleError``)
- Graphviz DOT export of the active dependency topology
"""

from __future__ import annotations

from stabilize import State, export_dot


def main() -> None:
    state = State()
    revenue = state.var(1_200_000.0, label="A1:revenue")
    cogs = state.var(480_000.0, label="A2:cogs")
    tax_mode = state.var("STANDARD", label="B1:tax_mode")

    gross_profit = (revenue.watch() - cogs.watch()).with_label("A3:gross_profit")
    margin = (gross_profit / revenue.watch()).with_label("A4:gross_margin")

    # Dynamic formula chosen by cell B1 ("STANDARD" vs "RD_CREDIT")
    tax = state.bind(
        tax_mode.watch(),
        lambda mode: (
            (gross_profit * 0.21).with_label("B2:std_tax")
            if mode == "STANDARD"
            else (gross_profit * 0.12).with_label("B2:rd_tax")
        ),
        label="B3:tax_expense",
    )
    net_income = (gross_profit - tax).with_label("A5:net_income")

    obs_margin = state.observe(margin)
    obs_net = state.observe(net_income)

    state.stabilize()
    print(f"STANDARD  | margin={obs_margin.value():.1%} | net_income=${obs_net.value():,.2f}")

    # Switch formula mode dynamically — old std_tax node is automatically invalidated
    tax_mode.set("RD_CREDIT")
    state.stabilize()
    print(f"RD_CREDIT | margin={obs_margin.value():.1%} | net_income=${obs_net.value():,.2f}")

    dot = export_dot(state)
    print(f"\nGenerated Graphviz DOT ({len(dot.splitlines())} lines):")
    print("\n".join(dot.splitlines()[:10]))
    print("  ...")


if __name__ == "__main__":
    main()
