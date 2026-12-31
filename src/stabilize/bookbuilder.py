"""Level-3 Order-by-Order Exchange BookBuilder integrated with ``IncrMap``.

Inspired by Hudson River Trading's ``wwhrt-bookbuilder-workshop`` (Core
exchange feed order-book engineering) combined with Jane Street's ``incr_map``:

- Tracks individual resting orders (``order_id -> Order``) in $O(1)$ per
  exchange message (``ADD``, ``MODIFY``, ``DELETE``, ``EXECUTE``) while
  preserving FIFO time-priority queues at each price level.
- Automatically maintains aggregated bid and ask ``MapVar`` price levels so
  downstream ``IncrMap`` analytics (near-touch ``subrange``, notional
  ``unordered_fold``, spread, mid-price, and order-book imbalance) update in
  $O(|\\Delta|)$ per order event.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from stabilize.cutoff import Cutoff
from stabilize.engine import Incr, State
from stabilize.incr_map import IncrMap, MapVar

Side = Literal["bid", "ask"]


class BookEventKind(Enum):
    """Exchange Level-3 market data message type."""

    ADD = "add"
    MODIFY = "modify"
    DELETE = "delete"
    EXECUTE = "execute"


@dataclass(slots=True)
class Order:
    """Single resting limit order on the exchange book."""

    order_id: int
    side: Side
    price: float
    qty: float
    seq: int


@dataclass(frozen=True, slots=True)
class BookEvent:
    """Immutable audit record of a processed Level-3 order event."""

    seq: int
    kind: BookEventKind
    order_id: int
    side: Side
    price: float
    qty: float
    remaining_qty: float


class L3BookBuilder:
    """Order-by-order Level-3 book builder feeding incremental ``IncrMap`` price levels."""

    def __init__(
        self,
        state: State,
        *,
        near_bid_band: tuple[float, float] = (99.80, 100.05),
        near_ask_band: tuple[float, float] = (100.00, 100.25),
    ) -> None:
        self._state: State = state
        self._seq: int = 0
        self._orders: dict[int, Order] = {}
        self._bid_queues: dict[float, OrderedDict[int, Order]] = {}
        self._ask_queues: dict[float, OrderedDict[int, Order]] = {}
        self._events: list[BookEvent] = []

        self._bid_levels: MapVar[float, float] = MapVar(state, label="l3:bids")
        self._ask_levels: MapVar[float, float] = MapVar(state, label="l3:asks")

        self._bid_band: IncrMap[float, float] = self._bid_levels.watch().subrange(
            state.const(near_bid_band), label="l3:near_bids"
        )
        self._ask_band: IncrMap[float, float] = self._ask_levels.watch().subrange(
            state.const(near_ask_band), label="l3:near_asks"
        )
        self._near_bid_notional: Incr[float] = (
            self._bid_band.map_values(lambda px, q: round(px * q, 2), label="l3:bid_notional")
            .unordered_fold(
                init=0.0,
                add=lambda acc, _px, v: acc + v,
                remove=lambda acc, _px, v: acc - v,
                cutoff=Cutoff.abs_tol(1e-6),
                label="l3:near_bid_notional",
            )
        )
        self._near_ask_notional: Incr[float] = (
            self._ask_band.map_values(lambda px, q: round(px * q, 2), label="l3:ask_notional")
            .unordered_fold(
                init=0.0,
                add=lambda acc, _px, v: acc + v,
                remove=lambda acc, _px, v: acc - v,
                cutoff=Cutoff.abs_tol(1e-6),
                label="l3:near_ask_notional",
            )
        )
        self._imbalance: Incr[float] = state.map2(
            self._near_bid_notional,
            self._near_ask_notional,
            lambda b, a: (b - a) / (b + a) if (b + a) > 0 else 0.0,
            cutoff=Cutoff.abs_tol(1e-6),
            label="l3:imbalance",
        )

    @property
    def state(self) -> State:
        return self._state

    @property
    def bid_levels(self) -> IncrMap[float, float]:
        return self._bid_levels.watch()

    @property
    def ask_levels(self) -> IncrMap[float, float]:
        return self._ask_levels.watch()

    @property
    def near_bid_notional(self) -> Incr[float]:
        return self._near_bid_notional

    @property
    def near_ask_notional(self) -> Incr[float]:
        return self._near_ask_notional

    @property
    def imbalance(self) -> Incr[float]:
        return self._imbalance

    @property
    def order_count(self) -> int:
        return len(self._orders)

    @property
    def recent_events(self) -> list[BookEvent]:
        return list(self._events[-40:])

    def _queues_for(self, side: Side) -> dict[float, OrderedDict[int, Order]]:
        return self._bid_queues if side == "bid" else self._ask_queues

    def _map_for(self, side: Side) -> MapVar[float, float]:
        return self._bid_levels if side == "bid" else self._ask_levels

    def _sync_level(self, side: Side, price: float) -> None:
        queues = self._queues_for(side)
        level_map = self._map_for(side)
        q = queues.get(price)
        if not q:
            queues.pop(price, None)
            level_map.remove(price)
        else:
            total_qty = sum(o.qty for o in q.values())
            level_map.set(price, round(total_qty, 6))

    def _record(
        self,
        kind: BookEventKind,
        order_id: int,
        side: Side,
        price: float,
        qty: float,
        remaining_qty: float,
    ) -> BookEvent:
        self._seq += 1
        ev = BookEvent(
            seq=self._seq,
            kind=kind,
            order_id=order_id,
            side=side,
            price=price,
            qty=qty,
            remaining_qty=remaining_qty,
        )
        self._events.append(ev)
        if len(self._events) > 256:
            del self._events[: len(self._events) - 256]
        return ev

    def add_order(self, order_id: int, side: Side, price: float, qty: float) -> BookEvent:
        """Insert a new resting order at the back of its price-level FIFO queue."""
        if order_id in self._orders:
            raise ValueError(f"Duplicate order_id {order_id}")
        if qty <= 0:
            raise ValueError(f"Order qty must be positive, got {qty}")
        px = round(price, 2)
        order = Order(order_id=order_id, side=side, price=px, qty=qty, seq=self._seq + 1)
        self._orders[order_id] = order
        queues = self._queues_for(side)
        queues.setdefault(px, OrderedDict())[order_id] = order
        self._sync_level(side, px)
        return self._record(BookEventKind.ADD, order_id, side, px, qty, qty)

    def modify_order(self, order_id: int, new_qty: float) -> BookEvent:
        """Modify an existing resting order's quantity (``<= 0`` deletes it).

        Decreasing quantity preserves FIFO queue priority; increasing quantity
        moves the order to the back of the price level (standard exchange rule).
        """
        order = self._orders.get(order_id)
        if order is None:
            raise KeyError(f"Unknown order_id {order_id}")
        if new_qty <= 0:
            return self.delete_order(order_id)
        old_qty = order.qty
        order.qty = new_qty
        if new_qty > old_qty:
            q = self._queues_for(order.side)[order.price]
            q.move_to_end(order_id)
        self._sync_level(order.side, order.price)
        return self._record(
            BookEventKind.MODIFY, order_id, order.side, order.price, new_qty, new_qty
        )

    def delete_order(self, order_id: int) -> BookEvent:
        """Cancel and remove a resting order in $O(1)$."""
        order = self._orders.pop(order_id, None)
        if order is None:
            raise KeyError(f"Unknown order_id {order_id}")
        queues = self._queues_for(order.side)
        level_q = queues.get(order.price)
        if level_q is not None:
            level_q.pop(order_id, None)
        self._sync_level(order.side, order.price)
        return self._record(BookEventKind.DELETE, order_id, order.side, order.price, order.qty, 0.0)

    def execute_order(self, order_id: int, fill_qty: float) -> BookEvent:
        """Execute a partial or full fill against a resting order."""
        if fill_qty <= 0:
            raise ValueError(f"fill_qty must be positive, got {fill_qty}")
        order = self._orders.get(order_id)
        if order is None:
            raise KeyError(f"Unknown order_id {order_id}")
        filled = min(fill_qty, order.qty)
        rem = round(order.qty - filled, 6)
        if rem <= 1e-9:
            self._orders.pop(order_id, None)
            level_q = self._queues_for(order.side).get(order.price)
            if level_q is not None:
                level_q.pop(order_id, None)
            rem = 0.0
        else:
            order.qty = rem
        self._sync_level(order.side, order.price)
        return self._record(BookEventKind.EXECUTE, order_id, order.side, order.price, filled, rem)

    def best_bid(self) -> tuple[float, float] | None:
        if not self._bid_levels.data:
            return None
        px = max(self._bid_levels.data.keys())
        return (px, self._bid_levels.data[px])

    def best_ask(self) -> tuple[float, float] | None:
        if not self._ask_levels.data:
            return None
        px = min(self._ask_levels.data.keys())
        return (px, self._ask_levels.data[px])

    def spread(self) -> float | None:
        bb = self.best_bid()
        ba = self.best_ask()
        if bb is None or ba is None:
            return None
        return round(ba[0] - bb[0], 4)

    def resting_orders(self, *, side: Side | None = None, limit: int = 50) -> list[Order]:
        """Return resting orders ordered by price priority then FIFO queue position."""
        out: list[Order] = []
        if side in (None, "bid"):
            for px in sorted(self._bid_queues.keys(), reverse=True):
                out.extend(self._bid_queues[px].values())
        if side in (None, "ask"):
            for px in sorted(self._ask_queues.keys()):
                out.extend(self._ask_queues[px].values())
        return out[:limit]


__all__ = ["BookEvent", "BookEventKind", "L3BookBuilder", "Order", "Side"]
