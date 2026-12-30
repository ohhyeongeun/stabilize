"""Tests for stabilization Tracer, DOT/Perfetto/HTML exporters, and CLI commands."""

from __future__ import annotations

import json
from pathlib import Path

from stabilize import (
    State,
    Tracer,
    export_chrome_trace,
    export_dot,
    export_html_report,
)
from stabilize.cli import main as cli_main


def test_tracer_dot_perfetto_and_html_exports(tmp_path: Path) -> None:
    tracer = Tracer(max_cycles=16)
    s = State(tracer=tracer)
    x = s.var(10, label="x")
    y = x.watch().map(lambda v: v * 2, label="double")
    z = y.map(lambda v: v > 100, label="over_100")
    obs = s.observe(z)

    s.stabilize()
    assert obs.value() is False
    x.set(12)  # double changes 20->24, over_100 recomputes False->False (CUTOFF!)
    s.stabilize()
    assert obs.value() is False

    assert len(tracer.cycles) == 2
    assert tracer.cycles[1].num_cutoff == 1
    assert tracer.cycles[1].height_histogram() == {0: 1, 1: 1, 2: 1}

    dot_path = tmp_path / "graph.dot"
    dot = export_dot(s, path=dot_path)
    assert "digraph stabilize_dag" in dot
    assert "over_100" in dot
    assert dot_path.exists()

    chrome_path = tmp_path / "trace.json"
    chrome_raw = export_chrome_trace(tracer, path=chrome_path)
    parsed = json.loads(chrome_raw)
    assert parsed["metadata"]["cycles_recorded"] == 2
    assert any(ev.get("ph") == "X" and ev.get("cat") == "cutoff" for ev in parsed["traceEvents"])

    html_path = tmp_path / "report.html"
    report = export_html_report(s, tracer, path=html_path)
    assert "<!doctype html>" in report
    assert "over_100" in report
    assert html_path.exists()


def test_cli_subcommands(tmp_path: Path, capsys: object) -> None:
    # bench --json (fast small sizing for CI)
    rc = cli_main(
        [
            "bench",
            "--options",
            "100",
            "--ticks",
            "30",
            "--map-size",
            "200",
            "--map-ticks",
            "50",
            "--alarms",
            "500",
            "--json",
        ]
    )
    assert rc == 0

    # demo
    assert cli_main(["demo"]) == 0

    # trace
    html_out = tmp_path / "demo.html"
    chrome_out = tmp_path / "demo.trace.json"
    dot_out = tmp_path / "demo.dot"
    assert (
        cli_main(
            [
                "trace",
                "--html",
                str(html_out),
                "--chrome",
                str(chrome_out),
                "--dot",
                str(dot_out),
            ]
        )
        == 0
    )
    assert html_out.exists() and chrome_out.exists() and dot_out.exists()

    # diff
    f1 = tmp_path / "a.txt"
    f2 = tmp_path / "b.txt"
    f1.write_text("alpha\nbeta\n", encoding="utf-8")
    f2.write_text("alpha\ngamma\n", encoding="utf-8")
    assert cli_main(["diff", str(f1), str(f2)]) == 1
    assert cli_main(["diff", str(f1), str(f1)]) == 0
