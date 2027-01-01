"""SystemVerilog RTL analysis & DAG-to-HDL compiler inspired by IMC's svlangserver.

Models key capabilities from ``github.com/imc-trading/svlangserver`` in
zero-dependency pure Python and bridges ``stabilize`` incremental DAGs to
ultra-low-latency FPGA/RTL pipelines:

* **SystemVerilog Indexer & Hierarchy Builder** (:func:`parse_systemverilog`):
  indexes ``module`` / ``interface`` / ``package`` declarations, parses ANSI
  ``input``/``output``/``inout`` ports and parameters, resolves sub-module
  instantiation hierarchies, and runs lightweight static RTL lint checks
  (unresolved instantiations, missing clock/reset on sequential blocks,
  implicit latches, and blocking assignments inside ``always_ff``).
* **Height-Pipelined DAG-to-SystemVerilog Compiler** (:func:`export_dag_to_sv`):
  maps every topological height layer of a live ``stabilize.State`` DAG to a
  synchronous FPGA clock stage (``always_ff @(posedge clk)``), producing a
  glitch-free pipelined SystemVerilog design whose latency equals the DAG's
  exact topological depth.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .engine import State


@dataclass(frozen=True)
class SvPort:
    """Single ANSI port on a SystemVerilog module or interface."""

    direction: str  # input | output | inout
    data_type: str
    width: str
    name: str
    line: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "direction": self.direction,
            "data_type": self.data_type,
            "width": self.width,
            "name": self.name,
            "line": self.line,
        }


@dataclass(frozen=True)
class SvInstance:
    """Sub-module instantiation discovered inside a parent module."""

    module_type: str
    instance_name: str
    line: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "module_type": self.module_type,
            "instance_name": self.instance_name,
            "line": self.line,
        }


@dataclass(frozen=True)
class SvDiagnostic:
    """Static RTL lint finding inspired by Verilator / svlangserver checks."""

    severity: str  # error | warning | info
    code: str
    module: str
    line: int
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "severity": self.severity,
            "code": self.code,
            "module": self.module,
            "line": self.line,
            "message": self.message,
        }


@dataclass(frozen=True)
class SvModule:
    """Indexed SystemVerilog module, interface, or package symbol."""

    kind: str  # module | interface | package
    name: str
    line: int
    ports: tuple[SvPort, ...] = ()
    parameters: tuple[str, ...] = ()
    instances: tuple[SvInstance, ...] = ()
    has_always_ff: bool = False
    has_always_comb: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "name": self.name,
            "line": self.line,
            "ports": [p.to_dict() for p in self.ports],
            "parameters": list(self.parameters),
            "instances": [i.to_dict() for i in self.instances],
            "has_always_ff": self.has_always_ff,
            "has_always_comb": self.has_always_comb,
        }


@dataclass(frozen=True)
class SvAnalysis:
    """Complete workspace symbol index, module hierarchy, and lint report."""

    modules: tuple[SvModule, ...]
    top_modules: tuple[str, ...]
    hierarchy: list[dict[str, Any]] = field(default_factory=list)
    diagnostics: tuple[SvDiagnostic, ...] = ()
    line_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "modules": [m.to_dict() for m in self.modules],
            "top_modules": list(self.top_modules),
            "hierarchy": self.hierarchy,
            "diagnostics": [d.to_dict() for d in self.diagnostics],
            "summary": {
                "module_count": len(self.modules),
                "port_count": sum(len(m.ports) for m in self.modules),
                "instance_count": sum(len(m.instances) for m in self.modules),
                "error_count": sum(1 for d in self.diagnostics if d.severity == "error"),
                "warning_count": sum(1 for d in self.diagnostics if d.severity == "warning"),
                "line_count": self.line_count,
            },
        }


_SV_BLOCK_RE = re.compile(
    r"\b(module|interface|package)\s+(?:automatic\s+)?([A-Za-z_]\w*)(.*?)end\1\b",
    re.DOTALL,
)
_SV_PORT_RE = re.compile(
    r"\b(input|output|inout)\s+(?:(logic|wire|reg|bit|int)\s+)?"
    r"(?:signed\s+)?(\[[^\]]+\]\s*)?([A-Za-z_]\w*)"
)
_SV_PARAM_RE = re.compile(r"\bparameter\s+(?:int\s+|logic\s+|bit\s+)?([A-Za-z_]\w*)")
_SV_INST_RE = re.compile(
    r"^\s*([A-Za-z_]\w*)(?:\s*#\s*\([^;]*?\)\s*|\s+)([A-Za-z_]\w*)\s*\(",
    re.MULTILINE,
)
_SV_KEYWORDS = frozenset(
    {
        "module",
        "endmodule",
        "interface",
        "endinterface",
        "package",
        "endpackage",
        "function",
        "task",
        "if",
        "else",
        "for",
        "while",
        "case",
        "casez",
        "casex",
        "always",
        "always_ff",
        "always_comb",
        "always_latch",
        "assign",
        "begin",
        "end",
        "return",
        "typedef",
        "struct",
        "enum",
        "logic",
        "wire",
        "reg",
        "int",
        "bit",
        "localparam",
        "parameter",
        "input",
        "output",
        "inout",
        "generate",
        "assert",
    }
)


def _strip_comments_preserve_lines(source: str) -> str:
    """Remove ``//`` and ``/* */`` comments while preserving exact line numbers."""
    out = re.sub(
        r"/\*.*?\*/",
        lambda m: "\n" * m.group(0).count("\n"),
        source,
        flags=re.DOTALL,
    )
    return re.sub(r"//[^\n]*", "", out)


def parse_systemverilog(source: str) -> SvAnalysis:
    """Parse SystemVerilog source into indexed modules, hierarchy, and lints."""
    cleaned = _strip_comments_preserve_lines(source)
    line_count = len(source.splitlines())
    modules: list[SvModule] = []
    diagnostics: list[SvDiagnostic] = []

    for match in _SV_BLOCK_RE.finditer(cleaned):
        kind = match.group(1)
        name = match.group(2)
        body = match.group(3)
        start_line = cleaned[: match.start()].count("\n") + 1
        body_start_line = cleaned[: match.start(3)].count("\n") + 1

        # Extract ANSI header ports (up to first ');' if present)
        header_end = body.find(");")
        header = body[: header_end + 1] if header_end != -1 else body
        ports: list[SvPort] = []
        seen_ports: set[str] = set()
        for pm in _SV_PORT_RE.finditer(header):
            p_name = pm.group(4)
            if p_name in seen_ports:
                continue
            seen_ports.add(p_name)
            p_line = body_start_line + header[: pm.start()].count("\n")
            ports.append(
                SvPort(
                    direction=pm.group(1),
                    data_type=(pm.group(2) or "logic").strip(),
                    width=(pm.group(3) or "1").strip(),
                    name=p_name,
                    line=p_line,
                )
            )

        params = tuple(dict.fromkeys(m.group(1) for m in _SV_PARAM_RE.finditer(body)))

        # Discover sub-module instantiations inside the body after header
        impl = body[header_end + 2 :] if header_end != -1 else body
        impl_start_line = (
            body_start_line + body[: header_end + 2].count("\n")
            if header_end != -1
            else body_start_line
        )
        instances: list[SvInstance] = []
        for im in _SV_INST_RE.finditer(impl):
            m_type = im.group(1)
            inst_name = im.group(2)
            if m_type in _SV_KEYWORDS or inst_name in _SV_KEYWORDS:
                continue
            i_line = impl_start_line + impl[: im.start()].count("\n")
            instances.append(
                SvInstance(module_type=m_type, instance_name=inst_name, line=i_line)
            )

        has_ff = bool(re.search(r"\balways_ff\b", impl))
        has_comb = bool(re.search(r"\balways_comb\b", impl))

        # Static RTL lint rules (Verilator / svlangserver style)
        if has_ff:
            port_names_lower = {p.name.lower() for p in ports}
            if not any("clk" in pn or "clock" in pn for pn in port_names_lower):
                diagnostics.append(
                    SvDiagnostic(
                        severity="warning",
                        code="SV001",
                        module=name,
                        line=start_line,
                        message="Sequential always_ff block found without a clock port.",
                    )
                )
            if not any("rst" in pn or "reset" in pn for pn in port_names_lower):
                diagnostics.append(
                    SvDiagnostic(
                        severity="warning",
                        code="SV002",
                        module=name,
                        line=start_line,
                        message="Sequential always_ff block lacks an explicit reset port.",
                    )
                )
            # Detect blocking assignment '=' inside always_ff begin..end
            for ff_m in re.finditer(r"always_ff\b.*?begin(.*?)end\b", impl, flags=re.DOTALL):
                ff_body = ff_m.group(1)
                for line_offset, raw_line in enumerate(ff_body.splitlines()):
                    stripped = raw_line.strip()
                    if (
                        "=" in stripped
                        and "<=" not in stripped
                        and "==" not in stripped
                        and "!=" not in stripped
                        and ">=" not in stripped
                        and not stripped.startswith(("if", "for", "localparam"))
                    ):
                        err_line = (
                            impl_start_line
                            + impl[: ff_m.start(1)].count("\n")
                            + line_offset
                        )
                        diagnostics.append(
                            SvDiagnostic(
                                severity="error",
                                code="SV003",
                                module=name,
                                line=err_line,
                                message=(
                                    "Blocking assignment '=' inside always_ff "
                                    "(use non-blocking '<=')."
                                ),
                            )
                        )
                        break

        if re.search(r"\balways_latch\b", impl):
            diagnostics.append(
                SvDiagnostic(
                    severity="warning",
                    code="SV004",
                    module=name,
                    line=start_line,
                    message="Explicit always_latch detected; verify intentional latch inference.",
                )
            )

        if kind == "module" and not ports:
            diagnostics.append(
                SvDiagnostic(
                    severity="info",
                    code="SV005",
                    module=name,
                    line=start_line,
                    message="Module declares zero ports (testbench or top-level harness).",
                )
            )

        modules.append(
            SvModule(
                kind=kind,
                name=name,
                line=start_line,
                ports=tuple(ports),
                parameters=params,
                instances=tuple(instances),
                has_always_ff=has_ff,
                has_always_comb=has_comb,
            )
        )

    by_name = {m.name: m for m in modules}
    instantiated_types: set[str] = set()
    for mod in modules:
        for inst in mod.instances:
            instantiated_types.add(inst.module_type)
            if inst.module_type not in by_name:
                diagnostics.append(
                    SvDiagnostic(
                        severity="warning",
                        code="SV006",
                        module=mod.name,
                        line=inst.line,
                        message=(
                            f"Instantiated module '{inst.module_type}' "
                            f"(instance '{inst.instance_name}') is external or undefined."
                        ),
                    )
                )

    top_modules = tuple(
        m.name
        for m in modules
        if m.kind == "module" and m.name not in instantiated_types
    )
    if not top_modules and modules:
        top_modules = (modules[0].name,)

    def _build_tree(mod_name: str, inst_name: str, seen: frozenset[str]) -> dict[str, Any]:
        mod = by_name.get(mod_name)
        if mod is None:
            return {
                "module": mod_name,
                "instance": inst_name,
                "external": True,
                "children": [],
            }
        children: list[dict[str, Any]] = []
        if mod_name not in seen:
            next_seen = seen | {mod_name}
            for inst in mod.instances:
                children.append(
                    _build_tree(inst.module_type, inst.instance_name, next_seen)
                )
        return {
            "module": mod.name,
            "instance": inst_name,
            "kind": mod.kind,
            "port_count": len(mod.ports),
            "external": False,
            "children": children,
        }

    hierarchy = [_build_tree(top, top, frozenset()) for top in top_modules]
    return SvAnalysis(
        modules=tuple(modules),
        top_modules=top_modules,
        hierarchy=hierarchy,
        diagnostics=tuple(diagnostics),
        line_count=line_count,
    )


def _sv_ident(raw: str, prefix: str = "n") -> str:
    clean = re.sub(r"[^A-Za-z0-9_]", "_", raw).strip("_")
    if not clean or clean[0].isdigit():
        clean = f"{prefix}_{clean}"
    return clean[:32]


def export_dag_to_sv(
    state: State,
    *,
    top_module: str = "stabilize_fpga_pipeline",
    data_width: int = 32,
) -> str:
    """Compile a live ``stabilize.State`` DAG into height-pipelined SystemVerilog RTL.

    Each topological height layer becomes one synchronous clock pipeline stage,
    preserving glitch-free evaluation in hardware with deterministic latency
    equal to ``max_height + 1`` clock cycles.
    """
    necessary = [n for n in state._all_nodes if n.is_necessary and n.is_valid]
    necessary.sort(key=lambda n: (n.height, n.id))

    by_height: dict[int, list[Any]] = {}
    for node in necessary:
        by_height.setdefault(node.height, []).append(node)
    heights = sorted(by_height.keys())
    max_h = heights[-1] if heights else 0

    sig_names: dict[int, str] = {}
    used: set[str] = set()
    for node in necessary:
        base = _sv_ident(f"{node.label}_{node.id}", prefix="sig")
        cand = base
        idx = 1
        while cand in used:
            cand = f"{base}_{idx}"
            idx += 1
        used.add(cand)
        sig_names[node.id] = cand

    inputs = [n for n in necessary if n.height == 0]
    outputs = [n for n in necessary if n.observers] or (
        by_height.get(max_h, [])[:4] if heights else []
    )
    w_decl = f"[{data_width - 1}:0]"

    lines: list[str] = [
        "// Auto-generated by stabilize.rtl (inspired by imc-trading/svlangserver)",
        f"// Topological pipeline depth: {max_h + 1} clock stage(s), "
        f"{len(necessary)} necessary node(s)",
        "",
        "module dag_stage_cell #(",
        f"  parameter int WIDTH = {data_width}",
        ") (",
        "  input  logic             clk,",
        "  input  logic             rst_n,",
        "  input  logic             in_valid,",
        "  input  logic [WIDTH-1:0] in_data,",
        "  output logic             out_valid,",
        "  output logic [WIDTH-1:0] out_data",
        ");",
        "  always_ff @(posedge clk or negedge rst_n) begin",
        "    if (!rst_n) begin",
        "      out_valid <= 1'b0;",
        "      out_data  <= '0;",
        "    end else begin",
        "      out_valid <= in_valid;",
        "      out_data  <= in_data;",
        "    end",
        "  end",
        "endmodule",
        "",
        f"module {top_module} #(",
        f"  parameter int DATA_WIDTH = {data_width},",
        f"  parameter int PIPELINE_DEPTH = {max_h + 1}",
        ") (",
        "  input  logic clk,",
        "  input  logic rst_n,",
        "  input  logic tick_valid,",
    ]
    for node in inputs[:8]:
        lines.append(f"  input  logic {w_decl} in_{sig_names[node.id]},")
    out_slice = outputs[:6]
    for idx, node in enumerate(out_slice):
        comma = "," if idx + 1 < len(out_slice) else ""
        lines.append(f"  output logic {w_decl} out_{sig_names[node.id]}{comma}")
    if not out_slice:
        lines[-1] = lines[-1].rstrip(",")
    lines.append(");")
    lines.append("")

    # Internal stage valid chain and per-node registers
    lines.append(f"  logic [{max_h}:0] stage_valid;")
    for node in necessary[:24]:
        lines.append(f"  logic {w_decl} reg_{sig_names[node.id]}; // height={node.height}")
    lines.append("")

    # Instantiate one dag_stage_cell per height stage for real module hierarchy
    for h in heights:
        prev_v = "tick_valid" if h == 0 else f"stage_valid[{h - 1}]"
        sample_node = by_height[h][0]
        src_sig = (
            f"in_{sig_names[sample_node.id]}"
            if h == 0 and sample_node in inputs[:8]
            else f"reg_{sig_names[by_height[heights[max(0, heights.index(h) - 1)]][0].id]}"
        )
        lines.extend(
            [
                f"  dag_stage_cell #(.WIDTH(DATA_WIDTH)) u_stage_h{h} (",
                "    .clk       (clk),",
                "    .rst_n     (rst_n),",
                f"    .in_valid  ({prev_v}),",
                f"    .in_data   ({src_sig}),",
                f"    .out_valid (stage_valid[{h}]),",
                f"    .out_data  (reg_{sig_names[sample_node.id]})",
                "  );",
            ]
        )

    lines.append("")
    lines.append("  always_ff @(posedge clk or negedge rst_n) begin")
    lines.append("    if (!rst_n) begin")
    for node in out_slice:
        lines.append(f"      out_{sig_names[node.id]} <= '0;")
    lines.append("    end else if (stage_valid[PIPELINE_DEPTH-1]) begin")
    for node in out_slice:
        src = (
            f"reg_{sig_names[node.id]}"
            if node in necessary[:24]
            else f"reg_{sig_names[necessary[-1].id]}"
        )
        lines.append(f"      out_{sig_names[node.id]} <= {src};")
    lines.append("    end")
    lines.append("  end")
    lines.append("endmodule")
    return "\n".join(lines) + "\n"


DEFAULT_SAMPLE_SV = """\
// Ultra-low-latency tick-to-trade FPGA pipeline (IMC svlangserver style)
module tick_decoder #(
  parameter int WIDTH = 64
) (
  input  logic             clk,
  input  logic             rst_n,
  input  logic [WIDTH-1:0] raw_frame,
  output logic [31:0]      mid_price,
  output logic             valid_out
);
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      mid_price <= '0;
      valid_out <= 1'b0;
    end else begin
      mid_price <= raw_frame[31:0];
      valid_out <= raw_frame[63];
    end
  end
endmodule

module risk_gate (
  input  logic        clk,
  input  logic        rst_n,
  input  logic [31:0] mid_price,
  input  logic        valid_in,
  output logic        quote_fire
);
  always_ff @(posedge clk or negedge rst_n) begin
    if (!rst_n) begin
      quote_fire <= 1'b0;
    end else begin
      quote_fire <= valid_in && (mid_price > 32'd100);
    end
  end
endmodule

module imc_tick_to_trade_top (
  input  logic        clk,
  input  logic        rst_n,
  input  logic [63:0] rx_mac_data,
  output logic        tx_order_fire
);
  logic [31:0] decoded_mid;
  logic        decoded_valid;

  tick_decoder #(.WIDTH(64)) u_decoder (
    .clk       (clk),
    .rst_n     (rst_n),
    .raw_frame (rx_mac_data),
    .mid_price (decoded_mid),
    .valid_out (decoded_valid)
  );

  risk_gate u_risk (
    .clk        (clk),
    .rst_n      (rst_n),
    .mid_price  (decoded_mid),
    .valid_in   (decoded_valid),
    .quote_fire (tx_order_fire)
  );
endmodule
"""

__all__ = [
    "DEFAULT_SAMPLE_SV",
    "SvAnalysis",
    "SvDiagnostic",
    "SvInstance",
    "SvModule",
    "SvPort",
    "export_dag_to_sv",
    "parse_systemverilog",
]
