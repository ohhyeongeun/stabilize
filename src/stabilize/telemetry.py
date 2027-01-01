"""Low-latency switch microburst, NIC watcher & host telemetry inspired by IMC Trading.

Models three operational observability systems from ``github.com/imc-trading``
in zero-dependency pure Python integrated directly with ``stabilize``:

* **Arista Switch LANZ & gNMI Microburst Telemetry** (:class:`LanzTelemetryMonitor`,
  inspired by ``imc-trading/telerista``): tracks nanosecond switch queue depths,
  TX drops, and congestion microbursts per switch port inside an incremental
  ``MapVar`` / ``IncrMap`` ($O(|\\Delta|)$) feeding live peak-latency and drop
  aggregations in ``stabilize.State``.
* **Netlink-style Network Interface Link Watcher** (:class:`InterfaceWatcher`,
  inspired by ``imc-trading/ifwatch``): monitors NIC operstate, carrier flaps,
  and link speed transitions, publishing structured events directly to a
  :class:`~stabilize.blazingmq.BlazingQueue` broker and computing Patience Diffs
  across interface state transitions.
* **Live Host Hardware Telemetry Inspector** (:func:`collect_host_peekaboo`,
  inspired by ``imc-trading/peekaboo``): collects safe, read-only OS/CPU/RAM/NIC
  runtime telemetry from the active host without external packages or secrets.
"""

from __future__ import annotations

import contextlib
import os
import platform
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

from .blazingmq import BlazingQueue, RoutingMode
from .engine import Incr, Observer, State
from .incr_map import MapVar
from .patdiff import format_patdiff


class CongestionState(str, Enum):
    """Arista LANZ switch queue congestion states."""

    NORMAL = "NORMAL"
    CONGESTED = "CONGESTED"
    MICROBURST = "MICROBURST"


@dataclass(frozen=True)
class LanzRecord:
    """Single Arista LANZ / OpenConfig gNMI switch port telemetry reading."""

    seq: int
    port: str
    queue_depth_kb: float
    latency_ns: int
    tx_drops: int
    threshold_kb: float
    status: CongestionState

    def to_dict(self) -> dict[str, Any]:
        return {
            "seq": self.seq,
            "port": self.port,
            "queue_depth_kb": round(self.queue_depth_kb, 1),
            "latency_ns": self.latency_ns,
            "tx_drops": self.tx_drops,
            "threshold_kb": round(self.threshold_kb, 1),
            "status": self.status.value,
        }


class LanzTelemetryMonitor:
    """Incremental Arista LANZ microburst monitor backed by ``State`` + ``MapVar``."""

    def __init__(
        self,
        *,
        ports: tuple[str, ...] = ("Ethernet1/1", "Ethernet1/2", "Ethernet2/1", "Ethernet2/2"),
        congestion_kb: float = 64.0,
        microburst_kb: float = 192.0,
    ) -> None:
        self.ports = ports
        self.congestion_kb = congestion_kb
        self.microburst_kb = microburst_kb
        self.state = State()
        self._seq = 0
        self._records: list[LanzRecord] = []

        init_map: dict[str, LanzRecord] = {}
        for idx, port in enumerate(ports):
            rec = LanzRecord(
                seq=0,
                port=port,
                queue_depth_kb=12.0 + idx * 4.0,
                latency_ns=420 + idx * 35,
                tx_drops=0,
                threshold_kb=congestion_kb,
                status=CongestionState.NORMAL,
            )
            init_map[port] = rec

        self.port_map: MapVar[str, LanzRecord] = MapVar(
            self.state, init_map, label="telerista:lanz_ports"
        )
        # Incremental O(|Delta|) aggregates across all switch ports
        self.total_drops: Incr[int] = self.port_map.watch().unordered_fold(
            init=0,
            add=lambda acc, _k, rec: acc + rec.tx_drops,
            remove=lambda acc, _k, rec: acc - rec.tx_drops,
            label="telerista:total_drops",
        )
        self.total_depth_kb: Incr[float] = self.port_map.watch().unordered_fold(
            init=0.0,
            add=lambda acc, _k, rec: acc + rec.queue_depth_kb,
            remove=lambda acc, _k, rec: acc - rec.queue_depth_kb,
            label="telerista:total_depth_kb",
        )
        self.congested_count: Incr[int] = self.port_map.watch().unordered_fold(
            init=0,
            add=lambda acc, _k, rec: acc + (0 if rec.status is CongestionState.NORMAL else 1),
            remove=lambda acc, _k, rec: acc - (0 if rec.status is CongestionState.NORMAL else 1),
            label="telerista:congested_ports",
        )
        self.obs_drops: Observer[int] = self.state.observe(self.total_drops)
        self.obs_depth: Observer[float] = self.state.observe(self.total_depth_kb)
        self.obs_congested: Observer[int] = self.state.observe(self.congested_count)
        self.state.stabilize()
        self.state.check_invariants()

    def ingest(
        self,
        port: str,
        *,
        queue_depth_kb: float,
        tx_drops: int = 0,
    ) -> LanzRecord:
        """Ingest one LANZ queue sample and incrementally stabilize switch totals."""
        self._seq += 1
        depth = max(0.0, float(queue_depth_kb))
        drops = max(0, int(tx_drops))
        # Realistic switch queuing latency model: 380 ns cut-through base + 12 ns/KB
        latency_ns = int(380 + depth * 12.5 + drops * 45)
        if depth >= self.microburst_kb or drops > 0:
            status = CongestionState.MICROBURST
        elif depth >= self.congestion_kb:
            status = CongestionState.CONGESTED
        else:
            status = CongestionState.NORMAL

        rec = LanzRecord(
            seq=self._seq,
            port=port,
            queue_depth_kb=depth,
            latency_ns=latency_ns,
            tx_drops=drops,
            threshold_kb=self.congestion_kb,
            status=status,
        )
        self.port_map.set(port, rec)
        self.state.stabilize()
        self.state.check_invariants()
        self._records.append(rec)
        if len(self._records) > 64:
            self._records = self._records[-64:]
        return rec

    def snapshot(self) -> dict[str, Any]:
        current = dict(self.port_map.data)
        peak_lat = max((r.latency_ns for r in current.values()), default=0)
        return {
            "congestion_kb": self.congestion_kb,
            "microburst_kb": self.microburst_kb,
            "stabilizations": self.state.stabilization_num,
            "summary": {
                "port_count": len(current),
                "total_depth_kb": round(self.obs_depth.value(), 1),
                "total_drops": self.obs_drops.value(),
                "congested_ports": self.obs_congested.value(),
                "peak_latency_ns": peak_lat,
            },
            "ports": [current[k].to_dict() for k in sorted(current.keys())],
            "recent_records": [r.to_dict() for r in reversed(self._records[-12:])],
        }


@dataclass
class NicInterface:
    """Tracked network interface state for :class:`InterfaceWatcher`."""

    name: str
    driver: str
    speed_gbps: int
    mtu: int
    link_up: bool = True
    flaps: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "driver": self.driver,
            "speed_gbps": self.speed_gbps,
            "mtu": self.mtu,
            "link_up": self.link_up,
            "flaps": self.flaps,
        }


class InterfaceWatcher:
    """Netlink-style NIC state watcher inspired by ``imc-trading/ifwatch``.

    Publishes every link transition into a :class:`BlazingQueue` event stream
    and renders a Patience Diff between consecutive interface tables.
    """

    def __init__(self, broker: BlazingQueue | None = None) -> None:
        self.broker = broker or BlazingQueue(
            "bmq://infra.ifwatch/netlink",
            mode=RoutingMode.BROADCAST,
        )
        self.broker.register_consumer("routing-daemon", app_id="netops", priority=100)
        self.interfaces: dict[str, NicInterface] = {
            "sfp0": NicInterface("sfp0", "sfc (Solarflare X2)", speed_gbps=25, mtu=9000),
            "sfp1": NicInterface("sfp1", "sfc (Solarflare X2)", speed_gbps=25, mtu=9000),
            "mlx0": NicInterface("mlx0", "mlx5_core (ConnectX-6)", speed_gbps=100, mtu=9000),
            "mgmt0": NicInterface("mgmt0", "igb (Management)", speed_gbps=1, mtu=1500),
        }
        self._last_render = self._format_table()
        self.last_diff = ""

    def _format_table(self) -> str:
        lines = []
        for name in sorted(self.interfaces):
            nic = self.interfaces[name]
            state_txt = "UP" if nic.link_up else "DOWN"
            lines.append(
                f"{nic.name:6s} state={state_txt:4s} speed={nic.speed_gbps:3d}G "
                f"mtu={nic.mtu} flaps={nic.flaps}"
            )
        return "\n".join(lines) + "\n"

    def set_link(
        self,
        name: str,
        *,
        link_up: bool | None = None,
        speed_gbps: int | None = None,
    ) -> dict[str, Any]:
        """Update NIC link state or speed, publish netlink event, and compute patdiff."""
        nic = self.interfaces.get(name)
        if nic is None:
            raise KeyError(f"Unknown interface: {name}")

        before = self._last_render
        changed_kind = "LINK_UPDATE"
        if link_up is not None and nic.link_up != link_up:
            nic.link_up = link_up
            nic.flaps += 1
            changed_kind = "LINK_UP" if link_up else "LINK_DOWN"
        if speed_gbps is not None and nic.speed_gbps != speed_gbps:
            nic.speed_gbps = max(1, int(speed_gbps))
            changed_kind = "SPEED_CHANGE"

        event_payload = {
            "event": changed_kind,
            "interface": nic.name,
            "link_up": nic.link_up,
            "speed_gbps": nic.speed_gbps,
            "flaps": nic.flaps,
        }
        self.broker.publish(event_payload)
        after = self._format_table()
        self.last_diff = format_patdiff(
            before, after, old_label="ifwatch:prev", new_label="ifwatch:curr"
        )
        self._last_render = after
        return event_payload

    def snapshot(self) -> dict[str, Any]:
        return {
            "interfaces": [self.interfaces[k].to_dict() for k in sorted(self.interfaces)],
            "up_count": sum(1 for n in self.interfaces.values() if n.link_up),
            "total_flaps": sum(n.flaps for n in self.interfaces.values()),
            "published_events": self.broker.metrics().confirmed,
            "patdiff": self.last_diff,
        }


def collect_host_peekaboo() -> dict[str, Any]:
    """Collect safe, read-only runtime hardware/OS telemetry (``imc-trading/peekaboo`` style)."""
    cpu_count = os.cpu_count() or 1
    load_avg: tuple[float, float, float] | None = None
    try:
        la = os.getloadavg()
        load_avg = (round(la[0], 2), round(la[1], 2), round(la[2], 2))
    except (AttributeError, OSError):
        load_avg = None

    mem_total_mib: float | None = None
    mem_avail_mib: float | None = None
    mem_used_pct: float | None = None
    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            kv: dict[str, int] = {}
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                parts = line.split()
                if len(parts) >= 2 and parts[0].endswith(":"):
                    kv[parts[0][:-1]] = int(parts[1])
            tot_kb = kv.get("MemTotal")
            avail_kb = kv.get("MemAvailable", kv.get("MemFree"))
            if tot_kb and tot_kb > 0:
                mem_total_mib = round(tot_kb / 1024.0, 1)
                if avail_kb is not None:
                    mem_avail_mib = round(avail_kb / 1024.0, 1)
                    mem_used_pct = round(((tot_kb - avail_kb) / tot_kb) * 100.0, 1)
        except OSError:
            pass

    nics: list[dict[str, Any]] = []
    sys_net = Path("/sys/class/net")
    if sys_net.is_dir():
        try:
            for entry in sorted(sys_net.iterdir())[:8]:
                oper = "unknown"
                mtu = 0
                with contextlib.suppress(OSError):
                    oper = (entry / "operstate").read_text(encoding="utf-8").strip()
                with contextlib.suppress(OSError, ValueError):
                    mtu = int((entry / "mtu").read_text(encoding="utf-8").strip())
                nics.append({"name": entry.name, "operstate": oper, "mtu": mtu})
        except OSError:
            pass

    return {
        "os": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python_version": platform.python_version(),
        "cpu_count": cpu_count,
        "load_avg": list(load_avg) if load_avg is not None else None,
        "mem_total_mib": mem_total_mib,
        "mem_avail_mib": mem_avail_mib,
        "mem_used_pct": mem_used_pct,
        "host_nics": nics,
    }


__all__ = [
    "CongestionState",
    "InterfaceWatcher",
    "LanzRecord",
    "LanzTelemetryMonitor",
    "NicInterface",
    "collect_host_peekaboo",
]
