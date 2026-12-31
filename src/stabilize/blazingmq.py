"""High-assurance message queuing & routing inspired by Bloomberg's BlazingMQ.

Models key architectural capabilities from ``github.com/bloomberg/blazingmq``
in zero-dependency pure Python integrated with ``stabilize`` incremental DAGs:

* **Routing Strategies** (``RoutingMode``):
  - ``PRIORITY``: delivers each message to the highest-priority online consumer
    with automatic failover if that consumer goes offline.
  - ``FANOUT``: delivers an independent copy of every message to every
    registered application consumer with independent ``confirm()`` / ``nack()``
    tracking.
  - ``BROADCAST``: fire-and-forget at-most-once delivery to currently online
    consumers with zero persistence overhead.
* **Poison Pill Quarantine**: messages repeatedly rejected (``nack``) up to
  ``max_delivery_attempts`` are quarantined into ``dead_letters`` instead of
  causing infinite consumer crash loops.
* **Message Deduplication & High/Low Watermark Backpressure**: optional
  ``dedup_key`` suppresses duplicate publishes, and queue depth watermarks
  expose live backpressure state directly into ``stabilize.State`` nodes.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .engine import Incr, State, Var


class RoutingMode(str, Enum):
    """BlazingMQ-style queue routing strategies."""

    PRIORITY = "PRIORITY"
    FANOUT = "FANOUT"
    BROADCAST = "BROADCAST"


class MessageStatus(str, Enum):
    """Lifecycle states of a queued message delivery."""

    QUEUED = "QUEUED"
    INFLIGHT = "INFLIGHT"
    CONFIRMED = "CONFIRMED"
    POISON_PILL = "POISON_PILL"
    EXPIRED = "EXPIRED"
    DROPPED = "DROPPED"


@dataclass
class QueueMessage:
    """Envelope stored inside a :class:`BlazingQueue`."""

    msg_id: str
    payload: Any
    published_tick: int
    ttl_ticks: int | None = None
    dedup_key: str | None = None
    poison: bool = False
    delivery_attempts: int = 0
    status: MessageStatus = MessageStatus.QUEUED
    target_app: str | None = None
    delivered_to: str | None = None
    last_reason: str = ""

    def is_expired(self, current_tick: int) -> bool:
        return (
            self.ttl_ticks is not None
            and current_tick >= self.published_tick + self.ttl_ticks
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "msg_id": self.msg_id,
            "payload": self.payload,
            "published_tick": self.published_tick,
            "ttl_ticks": self.ttl_ticks,
            "dedup_key": self.dedup_key,
            "poison": self.poison,
            "delivery_attempts": self.delivery_attempts,
            "status": self.status.value,
            "target_app": self.target_app,
            "delivered_to": self.delivered_to,
            "last_reason": self.last_reason,
        }


@dataclass
class ConsumerHandle:
    """Registered consumer attached to a :class:`BlazingQueue`."""

    consumer_id: str
    app_id: str
    priority: int = 10
    online: bool = True
    confirmed_count: int = 0
    nack_count: int = 0
    broadcast_received: int = 0
    inflight_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "consumer_id": self.consumer_id,
            "app_id": self.app_id,
            "priority": self.priority,
            "online": self.online,
            "confirmed_count": self.confirmed_count,
            "nack_count": self.nack_count,
            "broadcast_received": self.broadcast_received,
            "inflight_count": len(self.inflight_ids),
        }


@dataclass(frozen=True)
class DeliveryEvent:
    """Audit event recorded whenever a message changes state."""

    tick: int
    event: str
    msg_id: str
    consumer_id: str | None
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "tick": self.tick,
            "event": self.event,
            "msg_id": self.msg_id,
            "consumer_id": self.consumer_id,
            "detail": self.detail,
        }


@dataclass(frozen=True)
class QueueMetrics:
    """Snapshot of queue health and backpressure state for DAG consumers."""

    queue_name: str
    routing_mode: str
    tick: int
    depth: int
    inflight: int
    confirmed: int
    poison_pills: int
    deduplicated: int
    expired: int
    high_watermark: int
    backpressure_active: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "queue_name": self.queue_name,
            "routing_mode": self.routing_mode,
            "tick": self.tick,
            "depth": self.depth,
            "inflight": self.inflight,
            "confirmed": self.confirmed,
            "poison_pills": self.poison_pills,
            "deduplicated": self.deduplicated,
            "expired": self.expired,
            "high_watermark": self.high_watermark,
            "backpressure_active": self.backpressure_active,
        }


class BlazingQueue:
    """BlazingMQ-inspired deterministic message queue with DAG metric hooks.

    Parameters
    ----------
    name:
        Logical queue URI (e.g. ``"bmq://quant.ticks/btc-perp"``).
    mode:
        One of ``RoutingMode.PRIORITY``, ``FANOUT``, or ``BROADCAST``.
    max_delivery_attempts:
        Number of failed deliveries before a message is quarantined as a
        poison pill in ``dead_letters``.
    high_watermark:
        Queue depth threshold at which backpressure activates.
    low_watermark:
        Queue depth threshold at which active backpressure clears (hysteresis).
    """

    def __init__(
        self,
        name: str = "bmq://quant.market/ticks",
        *,
        mode: RoutingMode = RoutingMode.PRIORITY,
        max_delivery_attempts: int = 3,
        high_watermark: int = 8,
        low_watermark: int = 4,
    ) -> None:
        if max_delivery_attempts < 1:
            raise ValueError("max_delivery_attempts must be >= 1")
        if high_watermark < 1:
            raise ValueError("high_watermark must be >= 1")
        if low_watermark < 0 or low_watermark > high_watermark:
            raise ValueError("low_watermark must satisfy 0 <= low_watermark <= high_watermark")

        self.name = name
        self.mode = mode
        self.max_delivery_attempts = max_delivery_attempts
        self.high_watermark = high_watermark
        self.low_watermark = low_watermark

        self._tick: int = 0
        self._seq: int = 0
        self._consumers: dict[str, ConsumerHandle] = {}
        self._queues: dict[str, deque[QueueMessage]] = {"__default__": deque()}
        self._inflight: dict[str, QueueMessage] = {}
        self._dead_letters: list[QueueMessage] = []
        self._seen_dedup_keys: set[str] = set()
        self._events: list[DeliveryEvent] = []

        self._confirmed_total: int = 0
        self._deduplicated_total: int = 0
        self._expired_total: int = 0
        self._broadcast_delivered_total: int = 0
        self._backpressure_active: bool = False

        # Optional incremental State Var synced automatically on mutations
        self._metrics_var: Var[QueueMetrics] | None = None

    @property
    def tick(self) -> int:
        return self._tick

    @property
    def dead_letters(self) -> list[QueueMessage]:
        return list(self._dead_letters)

    @property
    def events(self) -> list[DeliveryEvent]:
        return list(self._events)

    @property
    def consumers(self) -> list[ConsumerHandle]:
        return list(self._consumers.values())

    @property
    def backpressure_active(self) -> bool:
        return self._backpressure_active

    def attach_state(self, state: State) -> Incr[QueueMetrics]:
        """Bind a ``stabilize.State`` ``Var`` tracking live :class:`QueueMetrics`."""
        self._metrics_var = state.var(self.metrics(), label=f"bmq:{self.name}")
        return self._metrics_var.watch()

    def register_consumer(
        self,
        consumer_id: str,
        *,
        app_id: str = "default",
        priority: int = 10,
        online: bool = True,
    ) -> ConsumerHandle:
        """Register or update a consumer handle on this queue."""
        handle = ConsumerHandle(
            consumer_id=consumer_id,
            app_id=app_id,
            priority=priority,
            online=online,
        )
        self._consumers[consumer_id] = handle
        if self.mode is RoutingMode.FANOUT and app_id not in self._queues:
            self._queues[app_id] = deque()
        self._record(
            "REGISTER",
            "-",
            consumer_id,
            f"app={app_id} priority={priority} online={online}",
        )
        self._sync_metrics()
        return handle

    def set_consumer_online(self, consumer_id: str, online: bool) -> int:
        """Toggle consumer connectivity; offline consumers re-queue inflight messages."""
        handle = self._consumers.get(consumer_id)
        if handle is None:
            raise KeyError(f"Unknown consumer_id: {consumer_id}")
        handle.online = online
        requeued = 0
        if not online and handle.inflight_ids:
            for mid in list(handle.inflight_ids):
                msg = self._inflight.pop(mid, None)
                if msg is not None:
                    msg.status = MessageStatus.QUEUED
                    msg.delivered_to = None
                    msg.last_reason = f"failover from offline {consumer_id}"
                    bucket = msg.target_app or "__default__"
                    self._queues.setdefault(bucket, deque()).appendleft(msg)
                    requeued += 1
            handle.inflight_ids.clear()
        self._record(
            "CONSUMER_STATUS",
            "-",
            consumer_id,
            f"online={online} requeued={requeued}",
        )
        self._sync_metrics()
        return requeued

    def publish(
        self,
        payload: Any,
        *,
        ttl_ticks: int | None = None,
        dedup_key: str | None = None,
        poison: bool = False,
    ) -> list[QueueMessage]:
        """Publish a message according to the active :class:`RoutingMode`."""
        self._tick += 1
        if dedup_key is not None and dedup_key in self._seen_dedup_keys:
            self._deduplicated_total += 1
            self._record(
                "DEDUPLICATED",
                dedup_key,
                None,
                f"suppressed duplicate dedup_key={dedup_key}",
            )
            self._sync_metrics()
            return []
        if dedup_key is not None:
            self._seen_dedup_keys.add(dedup_key)

        created: list[QueueMessage] = []
        if self.mode is RoutingMode.BROADCAST:
            self._seq += 1
            mid = f"m{self._seq:04d}"
            online_consumers = [c for c in self._consumers.values() if c.online]
            msg = QueueMessage(
                msg_id=mid,
                payload=payload,
                published_tick=self._tick,
                ttl_ticks=ttl_ticks,
                dedup_key=dedup_key,
                poison=poison,
                status=(
                    MessageStatus.CONFIRMED
                    if online_consumers
                    else MessageStatus.DROPPED
                ),
            )
            for consumer in online_consumers:
                consumer.broadcast_received += 1
                self._broadcast_delivered_total += 1
            self._confirmed_total += len(online_consumers)
            self._record(
                "BROADCAST",
                mid,
                None,
                f"delivered immediately to {len(online_consumers)} online consumer(s)",
            )
            created.append(msg)
        elif self.mode is RoutingMode.FANOUT:
            app_ids = sorted({c.app_id for c in self._consumers.values()})
            if not app_ids:
                app_ids = ["default"]
            self._seq += 1
            base_id = f"m{self._seq:04d}"
            for app_id in app_ids:
                copy_id = f"{base_id}@{app_id}"
                msg = QueueMessage(
                    msg_id=copy_id,
                    payload=payload,
                    published_tick=self._tick,
                    ttl_ticks=ttl_ticks,
                    dedup_key=dedup_key,
                    poison=poison,
                    target_app=app_id,
                )
                self._queues.setdefault(app_id, deque()).append(msg)
                created.append(msg)
            self._record(
                "PUBLISH_FANOUT",
                base_id,
                None,
                f"fanned out to apps={','.join(app_ids)} poison={poison}",
            )
        else:
            self._seq += 1
            mid = f"m{self._seq:04d}"
            msg = QueueMessage(
                msg_id=mid,
                payload=payload,
                published_tick=self._tick,
                ttl_ticks=ttl_ticks,
                dedup_key=dedup_key,
                poison=poison,
                target_app="__default__",
            )
            self._queues["__default__"].append(msg)
            created.append(msg)
            self._record(
                "PUBLISH",
                mid,
                None,
                f"queued (mode=PRIORITY poison={poison})",
            )

        self._update_watermarks()
        self._sync_metrics()
        return created

    def dispatch(self, *, max_messages: int = 16) -> list[QueueMessage]:
        """Deliver queued messages to eligible online consumers.

        In ``PRIORITY`` mode, always routes to the highest-priority online
        consumer. In ``FANOUT`` mode, routes each app queue to that app's
        highest-priority online consumer.
        """
        self._tick += 1
        self._expire_stale_messages()
        dispatched: list[QueueMessage] = []

        if self.mode is RoutingMode.BROADCAST:
            self._sync_metrics()
            return dispatched

        if self.mode is RoutingMode.PRIORITY:
            online = sorted(
                (c for c in self._consumers.values() if c.online),
                key=lambda c: (-c.priority, c.consumer_id),
            )
            if not online:
                self._sync_metrics()
                return dispatched
            target = online[0]
            q = self._queues["__default__"]
            while q and len(dispatched) < max_messages:
                msg = q.popleft()
                if msg.is_expired(self._tick):
                    msg.status = MessageStatus.EXPIRED
                    self._expired_total += 1
                    self._record("EXPIRED", msg.msg_id, None, "TTL elapsed")
                    continue
                msg.delivery_attempts += 1
                msg.status = MessageStatus.INFLIGHT
                msg.delivered_to = target.consumer_id
                self._inflight[msg.msg_id] = msg
                target.inflight_ids.append(msg.msg_id)
                dispatched.append(msg)
                self._record(
                    "DISPATCH",
                    msg.msg_id,
                    target.consumer_id,
                    f"attempt={msg.delivery_attempts} priority={target.priority}",
                )
        else:
            apps = sorted(
                k for k in self._queues if k != "__default__" and self._queues[k]
            )
            for app_id in apps:
                online_app = sorted(
                    (
                        c
                        for c in self._consumers.values()
                        if c.online and c.app_id == app_id
                    ),
                    key=lambda c: (-c.priority, c.consumer_id),
                )
                if not online_app:
                    continue
                target = online_app[0]
                q = self._queues[app_id]
                while q and len(dispatched) < max_messages:
                    msg = q.popleft()
                    if msg.is_expired(self._tick):
                        msg.status = MessageStatus.EXPIRED
                        self._expired_total += 1
                        self._record("EXPIRED", msg.msg_id, None, "TTL elapsed")
                        continue
                    msg.delivery_attempts += 1
                    msg.status = MessageStatus.INFLIGHT
                    msg.delivered_to = target.consumer_id
                    self._inflight[msg.msg_id] = msg
                    target.inflight_ids.append(msg.msg_id)
                    dispatched.append(msg)
                    self._record(
                        "DISPATCH",
                        msg.msg_id,
                        target.consumer_id,
                        f"app={app_id} attempt={msg.delivery_attempts}",
                    )

        self._update_watermarks()
        self._sync_metrics()
        return dispatched

    def confirm(self, msg_id: str) -> QueueMessage:
        """Acknowledge successful processing of an in-flight message."""
        msg = self._inflight.pop(msg_id, None)
        if msg is None:
            raise KeyError(f"Message {msg_id} is not inflight")
        consumer_id = msg.delivered_to
        if consumer_id and consumer_id in self._consumers:
            c = self._consumers[consumer_id]
            if msg_id in c.inflight_ids:
                c.inflight_ids.remove(msg_id)
            c.confirmed_count += 1
        msg.status = MessageStatus.CONFIRMED
        self._confirmed_total += 1
        self._record("CONFIRM", msg_id, consumer_id, "acknowledged")
        self._update_watermarks()
        self._sync_metrics()
        return msg

    def nack(self, msg_id: str, *, reason: str = "handler exception") -> QueueMessage:
        """Reject an in-flight message; quarantines poison pills past threshold."""
        msg = self._inflight.pop(msg_id, None)
        if msg is None:
            raise KeyError(f"Message {msg_id} is not inflight")
        consumer_id = msg.delivered_to
        if consumer_id and consumer_id in self._consumers:
            c = self._consumers[consumer_id]
            if msg_id in c.inflight_ids:
                c.inflight_ids.remove(msg_id)
            c.nack_count += 1
        msg.last_reason = reason
        if msg.delivery_attempts >= self.max_delivery_attempts:
            msg.status = MessageStatus.POISON_PILL
            self._dead_letters.append(msg)
            self._record(
                "POISON_QUARANTINED",
                msg_id,
                consumer_id,
                (
                    f"attempts={msg.delivery_attempts}/{self.max_delivery_attempts} "
                    f"reason={reason}"
                ),
            )
        else:
            msg.status = MessageStatus.QUEUED
            msg.delivered_to = None
            bucket = msg.target_app or "__default__"
            self._queues.setdefault(bucket, deque()).append(msg)
            self._record(
                "NACK_REQUEUE",
                msg_id,
                consumer_id,
                (
                    f"attempt={msg.delivery_attempts}/{self.max_delivery_attempts} "
                    f"requeued ({reason})"
                ),
            )
        self._update_watermarks()
        self._sync_metrics()
        return msg

    def process_inflight(self) -> dict[str, int]:
        """Auto-process in-flight messages (normal -> confirm, poison -> nack)."""
        confirmed = 0
        nacked = 0
        quarantined = 0
        for mid in list(self._inflight.keys()):
            msg = self._inflight[mid]
            if msg.poison:
                res = self.nack(mid, reason="malformed poison payload")
                nacked += 1
                if res.status is MessageStatus.POISON_PILL:
                    quarantined += 1
            else:
                self.confirm(mid)
                confirmed += 1
        return {"confirmed": confirmed, "nacked": nacked, "quarantined": quarantined}

    def advance_ticks(self, delta: int = 1) -> int:
        """Advance logical broker ticks and expire stale queued messages."""
        if delta < 0:
            raise ValueError("delta must be >= 0")
        self._tick += delta
        expired = self._expire_stale_messages()
        self._update_watermarks()
        self._sync_metrics()
        return expired

    def depth(self) -> int:
        """Total number of messages currently waiting in broker queues."""
        return sum(len(q) for q in self._queues.values())

    def metrics(self) -> QueueMetrics:
        """Return an immutable :class:`QueueMetrics` snapshot."""
        return QueueMetrics(
            queue_name=self.name,
            routing_mode=self.mode.value,
            tick=self._tick,
            depth=self.depth(),
            inflight=len(self._inflight),
            confirmed=self._confirmed_total,
            poison_pills=len(self._dead_letters),
            deduplicated=self._deduplicated_total,
            expired=self._expired_total,
            high_watermark=self.high_watermark,
            backpressure_active=self._backpressure_active,
        )

    def snapshot(self) -> dict[str, Any]:
        """Serialize full broker state for dashboards and tests."""
        queued_msgs = [
            m.to_dict() for q in self._queues.values() for m in q
        ]
        inflight_msgs = [m.to_dict() for m in self._inflight.values()]
        return {
            "metrics": self.metrics().to_dict(),
            "max_delivery_attempts": self.max_delivery_attempts,
            "low_watermark": self.low_watermark,
            "consumers": [c.to_dict() for c in self._consumers.values()],
            "queued": queued_msgs,
            "inflight": inflight_msgs,
            "dead_letters": [m.to_dict() for m in self._dead_letters],
            "events": [e.to_dict() for e in self._events[-24:]],
        }

    def _expire_stale_messages(self) -> int:
        expired = 0
        for q in self._queues.values():
            kept: deque[QueueMessage] = deque()
            while q:
                msg = q.popleft()
                if msg.is_expired(self._tick):
                    msg.status = MessageStatus.EXPIRED
                    self._expired_total += 1
                    expired += 1
                    self._record("EXPIRED", msg.msg_id, None, "TTL elapsed in queue")
                else:
                    kept.append(msg)
            q.extend(kept)
        return expired

    def _update_watermarks(self) -> None:
        current = self.depth()
        if not self._backpressure_active and current >= self.high_watermark:
            self._backpressure_active = True
            self._record(
                "HIGH_WATERMARK",
                "-",
                None,
                f"backpressure engaged (depth={current} >= {self.high_watermark})",
            )
        elif self._backpressure_active and current <= self.low_watermark:
            self._backpressure_active = False
            self._record(
                "LOW_WATERMARK",
                "-",
                None,
                f"backpressure cleared (depth={current} <= {self.low_watermark})",
            )

    def _sync_metrics(self) -> None:
        if self._metrics_var is not None:
            self._metrics_var.set(self.metrics())

    def _record(
        self,
        event: str,
        msg_id: str,
        consumer_id: str | None,
        detail: str,
    ) -> None:
        self._events.append(
            DeliveryEvent(
                tick=self._tick,
                event=event,
                msg_id=msg_id,
                consumer_id=consumer_id,
                detail=detail,
            )
        )
        if len(self._events) > 128:
            self._events = self._events[-128:]


__all__ = [
    "BlazingQueue",
    "ConsumerHandle",
    "DeliveryEvent",
    "MessageStatus",
    "QueueMessage",
    "QueueMetrics",
    "RoutingMode",
]
