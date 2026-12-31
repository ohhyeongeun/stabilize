"""Stabilization flight-recorder tracer and Graphviz / Perfetto / HTML visualizers.

Inspired by Jane Street's ``magic-trace`` (high-resolution execution timelines
viewable in Perfetto) and ``Incremental.save_dot``:

- ``Tracer`` attaches to a ``State`` and captures per-stabilization nanosecond
  spans, node outcomes (``changed`` vs ``cutoff``), and height histograms.
- ``export_chrome_trace(tracer)`` writes Chrome Trace Event JSON compatible with
  ``https://ui.perfetto.dev`` and ``chrome://tracing`` (threads grouped by DAG
  topological height).
- ``export_dot(state)`` emits a Graphviz DOT graph colored by node kind and
  last-cycle activity.
- ``export_html_report(state, tracer)`` builds a zero-dependency interactive
  HTML DAG + stabilization cycle scrubber + speedup chart.
"""

from __future__ import annotations

import html
import json
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from stabilize.engine import Node, State


@dataclass(frozen=True, slots=True)
class NodeTraceEvent:
    """Single node recomputation span recorded during a stabilization cycle."""

    stabilization_num: int
    node_id: int
    label: str
    kind: str
    height: int
    outcome: str  # "changed" | "cutoff"
    start_ns: int
    end_ns: int

    @property
    def duration_ns(self) -> int:
        return max(0, self.end_ns - self.start_ns)


@dataclass(slots=True)
class StabilizationRecord:
    """Summary and detailed node events for one ``State.stabilize()`` cycle."""

    stabilization_num: int
    start_ns: int
    end_ns: int = 0
    events: list[NodeTraceEvent] = field(default_factory=list)

    @property
    def duration_ns(self) -> int:
        return max(0, self.end_ns - self.start_ns)

    @property
    def num_recomputed(self) -> int:
        return len(self.events)

    @property
    def num_changed(self) -> int:
        return sum(1 for e in self.events if e.outcome == "changed")

    @property
    def num_cutoff(self) -> int:
        return sum(1 for e in self.events if e.outcome == "cutoff")

    def height_histogram(self) -> dict[int, int]:
        hist: dict[int, int] = defaultdict(int)
        for ev in self.events:
            hist[ev.height] += 1
        return dict(sorted(hist.items()))


class Tracer:
    """Ring-buffer flight recorder capturing stabilization traces from a ``State``."""

    def __init__(self, *, max_cycles: int = 512) -> None:
        if max_cycles < 1:
            raise ValueError("max_cycles must be >= 1")
        self._max_cycles: int = max_cycles
        self._cycles: list[StabilizationRecord] = []
        self._current: StabilizationRecord | None = None
        self._origin_ns: int | None = None

    @property
    def cycles(self) -> list[StabilizationRecord]:
        return list(self._cycles)

    @property
    def last_cycle(self) -> StabilizationRecord | None:
        return self._cycles[-1] if self._cycles else None

    def clear(self) -> None:
        self._cycles.clear()
        self._current = None
        self._origin_ns = None

    def _begin_cycle(self, stabilization_num: int, start_ns: int) -> None:
        if self._origin_ns is None:
            self._origin_ns = start_ns
        self._current = StabilizationRecord(
            stabilization_num=stabilization_num,
            start_ns=start_ns,
        )

    def _record_node(
        self,
        *,
        node: Node[Any],
        start_ns: int,
        end_ns: int,
        outcome: str,
    ) -> None:
        if self._current is None:
            return
        self._current.events.append(
            NodeTraceEvent(
                stabilization_num=self._current.stabilization_num,
                node_id=node.id,
                label=node.label or f"{node.kind_name}#{node.id}",
                kind=node.kind_name,
                height=node.height,
                outcome=outcome,
                start_ns=start_ns,
                end_ns=end_ns,
            )
        )

    def _end_cycle(self, end_ns: int) -> None:
        if self._current is None:
            return
        self._current.end_ns = end_ns
        self._cycles.append(self._current)
        if len(self._cycles) > self._max_cycles:
            del self._cycles[: len(self._cycles) - self._max_cycles]
        self._current = None

    def to_chrome_trace(self) -> dict[str, Any]:
        """Serialize recorded cycles to Chrome Trace Event JSON (Perfetto compatible)."""
        origin = self._origin_ns or 0
        trace_events: list[dict[str, Any]] = []
        seen_heights: set[int] = set()

        trace_events.append(
            {
                "name": "process_name",
                "ph": "M",
                "pid": 1,
                "args": {"name": "stabilize DAG"},
            }
        )
        trace_events.append(
            {
                "name": "thread_name",
                "ph": "M",
                "pid": 1,
                "tid": 0,
                "args": {"name": "Stabilization Cycles"},
            }
        )

        for cycle in self._cycles:
            ts_us = (cycle.start_ns - origin) / 1000.0
            dur_us = max(0.001, cycle.duration_ns / 1000.0)
            trace_events.append(
                {
                    "name": f"stabilize #{cycle.stabilization_num}",
                    "cat": "cycle",
                    "ph": "X",
                    "ts": round(ts_us, 3),
                    "dur": round(dur_us, 3),
                    "pid": 1,
                    "tid": 0,
                    "args": {
                        "recomputed": cycle.num_recomputed,
                        "changed": cycle.num_changed,
                        "cutoff": cycle.num_cutoff,
                    },
                }
            )
            for ev in cycle.events:
                tid = ev.height + 1
                if tid not in seen_heights:
                    seen_heights.add(tid)
                    trace_events.append(
                        {
                            "name": "thread_name",
                            "ph": "M",
                            "pid": 1,
                            "tid": tid,
                            "args": {"name": f"Height {ev.height}"},
                        }
                    )
                trace_events.append(
                    {
                        "name": f"{ev.label} ({ev.kind})",
                        "cat": ev.outcome,
                        "ph": "X",
                        "ts": round((ev.start_ns - origin) / 1000.0, 3),
                        "dur": round(max(0.001, ev.duration_ns / 1000.0), 3),
                        "pid": 1,
                        "tid": tid,
                        "cname": "good" if ev.outcome == "cutoff" else "thread_state_running",
                        "args": {
                            "node_id": ev.node_id,
                            "height": ev.height,
                            "outcome": ev.outcome,
                            "cycle": ev.stabilization_num,
                        },
                    }
                )

        return {
            "displayTimeUnit": "ns",
            "traceEvents": trace_events,
            "metadata": {
                "generator": "stabilize",
                "cycles_recorded": len(self._cycles),
            },
        }

    def to_speedscope(self) -> dict[str, Any]:
        """Serialize recorded cycles to Speedscope evented profile JSON (HRT ``chronon`` style)."""
        origin = self._origin_ns or 0
        frame_index: dict[str, int] = {}
        frames: list[dict[str, Any]] = []

        def _frame(name: str) -> int:
            idx = frame_index.get(name)
            if idx is None:
                idx = len(frames)
                frame_index[name] = idx
                frames.append({"name": name})
            return idx

        events: list[dict[str, Any]] = []
        end_ns = origin
        for cycle in self._cycles:
            c_start = max(0, cycle.start_ns - origin)
            c_end = max(c_start + 1, cycle.end_ns - origin)
            end_ns = max(end_ns, cycle.end_ns)
            c_frame = _frame(f"stabilize #{cycle.stabilization_num}")
            events.append({"type": "O", "frame": c_frame, "at": c_start})
            for ev in cycle.events:
                e_start = max(c_start, ev.start_ns - origin)
                e_end = max(e_start + 1, ev.end_ns - origin)
                n_frame = _frame(f"[h={ev.height}] {ev.label} ({ev.kind}:{ev.outcome})")
                events.append({"type": "O", "frame": n_frame, "at": e_start})
                events.append({"type": "C", "frame": n_frame, "at": e_end})
            events.append({"type": "C", "frame": c_frame, "at": c_end})

        return {
            "$schema": "https://www.speedscope.app/file-format-schema.json",
            "version": "0.0.1",
            "exporter": "stabilize",
            "name": "stabilize DAG profile",
            "shared": {"frames": frames},
            "profiles": [
                {
                    "type": "evented",
                    "name": "Stabilization Timeline",
                    "unit": "nanoseconds",
                    "startValue": 0,
                    "endValue": max(1, end_ns - origin),
                    "events": events,
                }
            ],
        }


def _vcd_ident(index: int) -> str:
    """Encode an integer signal index into printable ASCII VCD identifier tokens (ASCII 33..126)."""
    chars: list[str] = []
    n = index
    while True:
        chars.append(chr(33 + (n % 94)))
        n //= 94
        if n == 0:
            break
        n -= 1
    return "".join(reversed(chars))


def _vcd_safe_name(label: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in label)
    return cleaned or "sig"


def export_speedscope(tracer: Tracer, path: Path | str | None = None) -> str:
    """Export ``tracer`` to Speedscope JSON (viewable at https://www.speedscope.app)."""
    payload = json.dumps(tracer.to_speedscope(), indent=2)
    if path is not None:
        Path(path).write_text(payload, encoding="utf-8")
    return payload


def export_vcd(tracer: Tracer, path: Path | str | None = None) -> str:
    """Export stabilization node activity as an IEEE 1364 VCD waveform (HRT ``wavetools``/GTKWave).

    Each DAG node is encoded as a 2-bit wire per stabilization cycle:
    - ``00``: idle (untouched in cycle)
    - ``01``: recomputed and pruned by Cutoff
    - ``10``: recomputed and changed (propagated downstream)
    """
    node_meta: dict[int, tuple[str, int]] = {}
    for cycle in tracer.cycles:
        for ev in cycle.events:
            if ev.node_id not in node_meta:
                node_meta[ev.node_id] = (ev.label, ev.height)

    ordered_ids = sorted(node_meta, key=lambda nid: (node_meta[nid][1], nid))
    sym_map = {nid: _vcd_ident(i) for i, nid in enumerate(ordered_ids)}

    lines: list[str] = [
        "$version stabilize VCD waveform exporter $end",
        "$timescale 1us $end",
        "$scope module stabilize_dag $end",
        "$var integer 32 ! cycle_num $end",
    ]
    for i, nid in enumerate(ordered_ids):
        lbl, h = node_meta[nid]
        sym = _vcd_ident(i + 1)
        sym_map[nid] = sym
        lines.append(f"$var wire 2 {sym} h{h}_{_vcd_safe_name(lbl)}_{nid} $end")
    lines.extend(["$upscope $end", "$enddefinitions $end", "#0", "$dumpvars", "b0 !"])
    for nid in ordered_ids:
        lines.append(f"b00 {sym_map[nid]}")
    lines.append("$end")

    for idx, cycle in enumerate(tracer.cycles, start=1):
        t_start = idx * 10
        t_end = t_start + 5
        lines.append(f"#{t_start}")
        lines.append(f"b{cycle.stabilization_num:b} !")
        cycle_states: dict[int, str] = {}
        for ev in cycle.events:
            cycle_states[ev.node_id] = "10" if ev.outcome == "changed" else "01"
        for nid in ordered_ids:
            bits = cycle_states.get(nid, "00")
            if bits != "00":
                lines.append(f"b{bits} {sym_map[nid]}")
        lines.append(f"#{t_end}")
        for nid in cycle_states:
            lines.append(f"b00 {sym_map[nid]}")

    vcd = "\n".join(lines) + "\n"
    if path is not None:
        Path(path).write_text(vcd, encoding="utf-8")
    return vcd


def export_chrome_trace(tracer: Tracer, path: Path | str | None = None) -> str:
    """Export ``tracer`` to Chrome / Perfetto JSON (optionally writing to ``path``)."""
    payload = json.dumps(tracer.to_chrome_trace(), indent=2)
    if path is not None:
        Path(path).write_text(payload, encoding="utf-8")
    return payload


def export_dot(
    state: State,
    *,
    path: Path | str | None = None,
    necessary_only: bool = True,
    highlight_last_cycle: bool = True,
) -> str:
    """Export the current incremental DAG as Graphviz DOT markup."""
    nodes = state.necessary_nodes() if necessary_only else state.all_nodes()
    last_stab = state.stabilization_num
    node_set = {n.id for n in nodes}

    lines: list[str] = [
        "digraph stabilize_dag {",
        '  rankdir=BT;',
        '  node [shape=box, style="rounded,filled", fontname="Helvetica", fontsize=10];',
        '  edge [color="#64748b", arrowsize=0.7];',
    ]

    # Group necessary nodes by topological height
    by_height: dict[int, list[Node[Any]]] = defaultdict(list)
    for n in nodes:
        by_height[n.height].append(n)

    for h in sorted(by_height):
        lines.append(f"  // Height {h}")
        if h >= 0:
            lines.append("  { rank=same;")
        for n in by_height[h]:
            lbl = n.label or f"{n.kind_name}#{n.id}"
            safe_lbl = lbl.replace('"', '\\"')
            val_preview = repr(n._value)
            if len(val_preview) > 28:
                val_preview = val_preview[:25] + "..."
            safe_val = val_preview.replace('"', '\\"')

            fill = "#f8fafc"
            border = "#475569"
            if highlight_last_cycle and last_stab > 0:
                if n.changed_at == last_stab:
                    fill = "#dbeafe"
                    border = "#2563eb"
                elif n.recomputed_at == last_stab:
                    fill = "#dcfce7"
                    border = "#16a34a"
            if n.observers:
                border = "#7c3aed"

            obs_tag = " [OBS]" if n.observers else ""
            lines.append(
                f'    n{n.id} [label="{safe_lbl}{obs_tag}\\n'
                f'{n.kind_name} (h={n.height})\\n{safe_val}", '
                f'fillcolor="{fill}", color="{border}", penwidth={"2.2" if n.observers else "1.2"}];'
            )
        if h >= 0:
            lines.append("  }")

    for n in nodes:
        for _idx, child in n.iter_indexed_children():
            if child.id in node_set:
                lines.append(f"  n{child.id} -> n{n.id};")

    lines.append("}")
    dot = "\n".join(lines) + "\n"
    if path is not None:
        Path(path).write_text(dot, encoding="utf-8")
    return dot


def export_html_report(
    state: State,
    tracer: Tracer | None = None,
    *,
    path: Path | str | None = None,
    title: str = "stabilize — Incremental DAG & Trace Inspector",
) -> str:
    """Render a zero-dependency interactive HTML DAG and stabilization trace report."""
    nodes = state.necessary_nodes()
    node_ids = {n.id for n in nodes}
    graph_nodes = [
        {
            "id": n.id,
            "label": n.label or f"{n.kind_name}#{n.id}",
            "kind": n.kind_name,
            "height": n.height,
            "observed": bool(n.observers),
            "changed_at": n.changed_at,
            "recomputed_at": n.recomputed_at,
            "cutoff": n.cutoff.name,
            "value": repr(n._value)[:80],
        }
        for n in nodes
    ]
    graph_edges = [
        {"src": child.id, "dst": n.id}
        for n in nodes
        for _idx, child in n.iter_indexed_children()
        if child.id in node_ids
    ]
    cycles_data = (
        [
            {
                "num": c.stabilization_num,
                "dur_us": round(c.duration_ns / 1000.0, 2),
                "recomputed": c.num_recomputed,
                "changed": c.num_changed,
                "cutoff": c.num_cutoff,
                "events": [
                    {
                        "id": e.node_id,
                        "label": e.label,
                        "kind": e.kind,
                        "height": e.height,
                        "outcome": e.outcome,
                        "dur_us": round(e.duration_ns / 1000.0, 2),
                    }
                    for e in c.events
                ],
            }
            for c in tracer.cycles
        ]
        if tracer is not None
        else []
    )
    stats = state.stats
    payload = json.dumps(
        {
            "nodes": graph_nodes,
            "edges": graph_edges,
            "cycles": cycles_data,
            "stats": {
                "stabilizations": stats.stabilizations,
                "nodes_created": stats.num_nodes_created,
                "necessary_now": len(nodes),
                "recomputed": stats.num_nodes_recomputed,
                "changed": stats.num_nodes_changed,
                "cutoff": stats.num_nodes_cutoff,
                "invalidated": stats.num_nodes_invalidated,
                "height_adjustments": stats.num_height_adjustments,
            },
        }
    )
    safe_title = html.escape(title)
    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>{safe_title}</title>
<style>
  :root {{
    --bg: #0b1020; --panel: #121933; --border: #253159; --text: #e6ecff;
    --muted: #93a3c7; --blue: #3b82f6; --green: #22c55e; --purple: #a855f7; --amber: #f59e0b;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: ui-sans-serif, system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); }}
  header {{ padding: 18px 24px; border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; align-items: center; gap: 16px; flex-wrap: wrap; }}
  h1 {{ margin: 0; font-size: 18px; letter-spacing: -0.01em; }}
  .sub {{ color: var(--muted); font-size: 13px; }}
  .kpis {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 10px; padding: 16px 24px; }}
  .kpi {{ background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; }}
  .kpi .k {{ color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: .05em; }}
  .kpi .v {{ font-size: 22px; font-weight: 700; margin-top: 4px; font-variant-numeric: tabular-nums; }}
  main {{ display: grid; grid-template-columns: 1.7fr 1fr; gap: 16px; padding: 0 24px 24px; }}
  @media (max-width: 960px) {{ main {{ grid-template-columns: 1fr; }} }}
  .card {{ background: var(--panel); border: 1px solid var(--border); border-radius: 12px; padding: 16px; overflow: hidden; }}
  .card h2 {{ margin: 0 0 12px; font-size: 14px; color: #cbd5f5; display: flex; justify-content: space-between; align-items: center; }}
  .controls {{ display: flex; align-items: center; gap: 10px; margin-bottom: 10px; flex-wrap: wrap; font-size: 13px; }}
  input[type=range] {{ flex: 1; min-width: 140px; accent-color: var(--blue); }}
  .legend {{ display: flex; gap: 12px; font-size: 12px; color: var(--muted); }}
  .dot {{ display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin-right: 4px; vertical-align: middle; }}
  #dag-wrap {{ width: 100%; overflow: auto; background: #080c18; border-radius: 8px; border: 1px solid var(--border); }}
  table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
  th, td {{ padding: 6px 8px; border-bottom: 1px solid var(--border); text-align: left; }}
  th {{ color: var(--muted); font-weight: 600; }}
  .badge {{ padding: 2px 6px; border-radius: 999px; font-size: 11px; font-weight: 600; }}
  .changed {{ background: rgba(59,130,246,.2); color: #93c5fd; }}
  .cutoff {{ background: rgba(34,197,94,.2); color: #86efac; }}
  .bar-chart {{ display: flex; align-items: flex-end; gap: 4px; height: 96px; padding-top: 8px; }}
  .bar {{ flex: 1; min-width: 6px; background: var(--blue); border-radius: 3px 3px 0 0; position: relative; cursor: pointer; opacity: .85; }}
  .bar.active {{ outline: 2px solid var(--amber); opacity: 1; }}
  .bar:hover {{ opacity: 1; }}
</style>
</head>
<body>
<header>
  <div>
    <h1>{safe_title}</h1>
    <div class="sub">Glitch-free topological DAG layered by node height &middot; inspired by Jane Street Incremental &amp; magic-trace</div>
  </div>
  <div class="legend">
    <span><i class="dot" style="background:var(--blue)"></i>Changed</span>
    <span><i class="dot" style="background:var(--green)"></i>Cutoff</span>
    <span><i class="dot" style="background:#334155"></i>Unchanged</span>
    <span><i class="dot" style="background:var(--purple)"></i>Observed</span>
  </div>
</header>
<section class="kpis" id="kpis"></section>
<main>
  <section class="card">
    <h2>
      <span>Topological DAG (Layered by Height)</span>
      <span id="cycle-label" class="sub"></span>
    </h2>
    <div class="controls">
      <label for="cycle-slider">Stabilization cycle:</label>
      <input id="cycle-slider" type="range" min="0" max="0" value="0" />
    </div>
    <div id="dag-wrap"><svg id="dag" width="800" height="420"></svg></div>
  </section>
  <section class="card">
    <h2><span>Cycle Activity &amp; Recomputed Nodes</span></h2>
    <div id="bars" class="bar-chart"></div>
    <div style="max-height: 360px; overflow: auto; margin-top: 12px;">
      <table>
        <thead><tr><th>Height</th><th>Node</th><th>Outcome</th><th>Duration</th></tr></thead>
        <tbody id="events-body"></tbody>
      </table>
    </div>
  </section>
</main>
<script>
const DATA = {payload};
const kpiDefs = [
  ["Stabilizations", DATA.stats.stabilizations],
  ["Necessary Nodes", DATA.stats.necessary_now],
  ["Total Recomputed", DATA.stats.recomputed],
  ["Cutoff Hits", DATA.stats.cutoff],
  ["Invalidated", DATA.stats.invalidated],
  ["Height Repairs", DATA.stats.height_adjustments],
];
document.getElementById("kpis").innerHTML = kpiDefs
  .map(([k, v]) => `<div class="kpi"><div class="k">${{k}}</div><div class="v">${{v}}</div></div>`)
  .join("");

const slider = document.getElementById("cycle-slider");
const cycleCount = DATA.cycles.length;
slider.max = Math.max(0, cycleCount - 1);
slider.value = Math.max(0, cycleCount - 1);

function renderBars(activeIdx) {{
  const el = document.getElementById("bars");
  if (!cycleCount) {{ el.innerHTML = '<div class="sub">No traced cycles recorded.</div>'; return; }}
  const maxR = Math.max(1, ...DATA.cycles.map(c => c.recomputed));
  el.innerHTML = DATA.cycles.map((c, idx) => {{
    const pct = Math.max(8, Math.round((c.recomputed / maxR) * 100));
    return `<div class="bar ${{idx === activeIdx ? 'active' : ''}}" style="height:${{pct}}%" title="Cycle #${{c.num}}: ${{c.recomputed}} recomputed (${{c.cutoff}} cutoff), ${{c.dur_us}} us" onclick="selectCycle(${{idx}})"></div>`;
  }}).join("");
}}

function renderDAG(cycle) {{
  const svg = document.getElementById("dag");
  const statusMap = new Map();
  if (cycle) {{
    for (const ev of cycle.events) statusMap.set(ev.id, ev.outcome);
  }}
  const byH = new Map();
  for (const n of DATA.nodes) {{
    if (!byH.has(n.height)) byH.set(n.height, []);
    byH.get(n.height).push(n);
  }}
  const heights = [...byH.keys()].sort((a, b) => a - b);
  const nodeW = 148, nodeH = 44, colGap = 24, rowGap = 76, pad = 28;
  const maxCols = Math.max(1, ...heights.map(h => byH.get(h).length));
  const width = Math.max(680, pad * 2 + maxCols * (nodeW + colGap));
  const height = Math.max(260, pad * 2 + Math.max(1, heights.length) * rowGap + nodeH);
  svg.setAttribute("width", width);
  svg.setAttribute("height", height);

  const pos = new Map();
  heights.forEach((h, rIdx) => {{
    const row = byH.get(h);
    const totalW = row.length * nodeW + (row.length - 1) * colGap;
    const startX = (width - totalW) / 2;
    const y = height - pad - nodeH - rIdx * rowGap;
    row.forEach((n, cIdx) => pos.set(n.id, {{ x: startX + cIdx * (nodeW + colGap), y }}));
  }});

  let htmlParts = [
    `<defs><marker id="arr" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M 0 0 L 10 5 L 0 10 z" fill="#475569"/></marker></defs>`
  ];
  heights.forEach((h, rIdx) => {{
    const y = height - pad - nodeH - rIdx * rowGap + 26;
    htmlParts.push(`<text x="10" y="${{y}}" fill="#64748b" font-size="11">h=${{h}}</text>`);
  }});
  for (const e of DATA.edges) {{
    const a = pos.get(e.src), b = pos.get(e.dst);
    if (!a || !b) continue;
    const x1 = a.x + nodeW / 2, y1 = a.y;
    const x2 = b.x + nodeW / 2, y2 = b.y + nodeH;
    htmlParts.push(`<path d="M${{x1}},${{y1}} C${{x1}},${{(y1+y2)/2}} ${{x2}},${{(y1+y2)/2}} ${{x2}},${{y2}}" fill="none" stroke="#475569" stroke-width="1.4" marker-end="url(#arr)"/>`);
  }}
  for (const n of DATA.nodes) {{
    const p = pos.get(n.id);
    const st = statusMap.get(n.id);
    const fill = st === "changed" ? "#1d4ed8" : st === "cutoff" ? "#15803d" : "#1e293b";
    const stroke = n.observed ? "#a855f7" : st === "changed" ? "#60a5fa" : st === "cutoff" ? "#4ade80" : "#475569";
    const lbl = n.label.length > 20 ? n.label.slice(0, 18) + "…" : n.label;
    htmlParts.push(`<g transform="translate(${{p.x}},${{p.y}})"><rect width="${{nodeW}}" height="${{nodeH}}" rx="8" fill="${{fill}}" stroke="${{stroke}}" stroke-width="${{n.observed ? 2.4 : 1.3}}"/><text x="8" y="18" fill="#f8fafc" font-size="11" font-weight="600">${{lbl}}</text><text x="8" y="34" fill="#cbd5e1" font-size="10">${{n.kind}} · ${{n.cutoff}}</text><title>${{n.label}} (${{n.kind}}, h=${{n.height}})\nvalue: ${{n.value}}</title></g>`);
  }}
  svg.innerHTML = htmlParts.join("");
}}

function selectCycle(idx) {{
  slider.value = idx;
  const c = DATA.cycles[idx] || null;
  document.getElementById("cycle-label").textContent = c
    ? `Cycle #${{c.num}} · ${{c.recomputed}}/${{DATA.nodes.length}} nodes recomputed (${{c.cutoff}} cutoff) · ${{c.dur_us}} µs`
    : `${{DATA.nodes.length}} necessary nodes`;
  renderBars(idx);
  renderDAG(c);
  const tbody = document.getElementById("events-body");
  if (!c || !c.events.length) {{
    tbody.innerHTML = '<tr><td colspan="4" class="sub">No node recomputations in this cycle.</td></tr>';
    return;
  }}
  tbody.innerHTML = c.events.map(e =>
    `<tr><td>h=${{e.height}}</td><td>${{e.label}}</td><td><span class="badge ${{e.outcome}}">${{e.outcome}}</span></td><td>${{e.dur_us}} µs</td></tr>`
  ).join("");
}}
slider.addEventListener("input", () => selectCycle(Number(slider.value)));
selectCycle(Math.max(0, cycleCount - 1));
</script>
</body>
</html>
"""
    if path is not None:
        Path(path).write_text(doc, encoding="utf-8")
    return doc


__all__ = [
    "NodeTraceEvent",
    "StabilizationRecord",
    "Tracer",
    "export_chrome_trace",
    "export_dot",
    "export_html_report",
    "export_speedscope",
    "export_vcd",
]
