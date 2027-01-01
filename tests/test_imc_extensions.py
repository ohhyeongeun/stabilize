"""Tests for IMC Trading-inspired SystemVerilog RTL & telemetry modules."""

from __future__ import annotations

from stabilize.engine import State
from stabilize.rtl import (
    DEFAULT_SAMPLE_SV,
    export_dag_to_sv,
    parse_systemverilog,
)
from stabilize.telemetry import (
    CongestionState,
    InterfaceWatcher,
    LanzTelemetryMonitor,
    collect_host_peekaboo,
)


def test_parse_default_systemverilog() -> None:
    analysis = parse_systemverilog(DEFAULT_SAMPLE_SV)
    names = [m.name for m in analysis.modules]
    assert names == ["tick_decoder", "risk_gate", "imc_tick_to_trade_top"]
    assert analysis.top_modules == ("imc_tick_to_trade_top",)
    assert analysis.diagnostics == ()
    assert analysis.hierarchy[0]["module"] == "imc_tick_to_trade_top"
    child_instances = [c["instance"] for c in analysis.hierarchy[0]["children"]]
    assert child_instances == ["u_decoder", "u_risk"]


def test_systemverilog_static_lint_hazards() -> None:
    buggy = """
    module bad_stage (
      input logic clk,
      input logic [31:0] din,
      output logic [31:0] dout
    );
      always_ff @(posedge clk) begin
        dout = din;
      end
      external_ip u_ext (.clk(clk));
    endmodule
    """
    analysis = parse_systemverilog(buggy)
    codes = {d.code for d in analysis.diagnostics}
    assert "SV002" in codes  # missing reset
    assert "SV003" in codes  # blocking assignment in always_ff
    assert "SV006" in codes  # undefined external module
    assert any(d.severity == "error" for d in analysis.diagnostics)


def test_export_dag_to_sv_compiles_cleanly() -> None:
    state = State()
    px = state.var(100.0, label="spot")
    qty = state.var(50.0, label="qty")
    notional = state.map2(px.watch(), qty.watch(), lambda a, b: a * b, label="notional")
    obs = state.observe(notional)
    state.stabilize()
    assert obs.value() == 5000.0

    sv_code = export_dag_to_sv(state, top_module="mini_dag_fpga", data_width=32)
    assert "module dag_stage_cell" in sv_code
    assert "module mini_dag_fpga" in sv_code
    assert "always_ff" in sv_code

    reparsed = parse_systemverilog(sv_code)
    assert "mini_dag_fpga" in reparsed.top_modules
    assert not any(d.severity == "error" for d in reparsed.diagnostics)


def test_lanz_telemetry_monitor_incremental() -> None:
    mon = LanzTelemetryMonitor()
    rec = mon.ingest("Ethernet1/1", queue_depth_kb=256.0, tx_drops=3)
    assert rec.status is CongestionState.MICROBURST
    assert rec.tx_drops == 3
    snap = mon.snapshot()
    assert snap["summary"]["total_drops"] == 3
    assert snap["summary"]["congested_ports"] >= 1
    assert snap["summary"]["peak_latency_ns"] == rec.latency_ns
    mon.state.check_invariants()


def test_interface_watcher_link_flap_and_patdiff() -> None:
    watcher = InterfaceWatcher()
    ev = watcher.set_link("sfp1", link_up=False)
    assert ev["event"] == "LINK_DOWN"
    assert ev["flaps"] == 1
    snap = watcher.snapshot()
    assert snap["total_flaps"] == 1
    assert snap["published_events"] >= 1
    assert "sfp1" in snap["patdiff"]


def test_collect_host_peekaboo_fields() -> None:
    info = collect_host_peekaboo()
    for key in ("os", "machine", "python_version", "cpu_count", "host_nics"):
        assert key in info
    assert int(info["cpu_count"]) >= 1
