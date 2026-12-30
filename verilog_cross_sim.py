# -*- coding: utf-8 -*-
"""Optional Offline Event-Driven Verilog Cross-Verification (Icarus Verilog / ModelSim).

100% Python 3.12 standard library, zero external dependencies.

Security & Honesty Invariants:
  - NEVER compiles or executes raw LLM-supplied Verilog code!
  - Compiles ONLY an already validated canonical physical netlist lowered into
    sanitized structural Verilog paired with our trusted, whitelisted illustrative
    74HC propagation-delay model library (`TRUSTED_VERILOG_CHIPS`).
  - Runs offline (env var -> project-relative `runtime/iverilog/bin` -> PATH for
    Icarus Verilog; ModelSim `vlib`/`vlog`/`vsim` compatible) with `shell=False`,
    `CREATE_NO_WINDOW`, subprocess-local `PATH` prepending for bundled DLLs,
    strict timeout, and true streaming bounded output capture.
  - NEVER silently alters or clamps stimulus: missing built-in reference, empty
    outputs, unsupported chips (e.g. CD4007, SW, custom), cycles > max_cycles,
    unknown vector values, or manual clock vectors explicitly return `unverified`.
  - Cross-checks BOTH clock phases (CLK=0 and CLK=1) bit-for-bit; missing samples,
    output truncation, any X/Z, or any phase mismatch NEVER report `verified_match`.
  - Note: propagation delays in the trusted IC library are illustrative typical
    74HC parameters (not silicon-measured timing).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any

import chips as chips_mod
import runtime_config

# Trusted whitelisted physical chips whose Verilog port names & behavior strictly match chips.py.
# Excludes analog/MOSFET (`CD4007`), interactive 1-pin switch marker (`SW`), and custom pinout-only chips.
TRUSTED_VERILOG_CHIPS = frozenset({
    "74HC00", "74HC04", "74HC08", "74HC10", "74HC20", "74HC32", "74HC86",
    "74HC01", "74HC03", "74HC12",
    "74HC74", "74HC161", "74HC191", "74HC194",
    "74HC125", "74HC126", "74HC244", "74HC245", "74HC374", "74HC573",
    "74HC138", "74HC151", "74HC153", "74HC48",
    "LED", "RES", "PULLUP", "SEG7_CC", "SEG7_CA",
})

MAX_CROSS_SIM_CYCLES = 256
_PROJECT_ROOT = runtime_config.resolve_install_dir()
_BUNDLED_IVERILOG_BIN = _PROJECT_ROOT / "runtime" / "iverilog" / "bin"
_SUBPROC_CREATIONFLAGS = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
_DEFAULT_MAX_OUTPUT_BYTES = 262_144

# Illustrative typical 74HC @ 5V propagation-delay models (ns) on `timescale 1ns/1ps`.
# Combinational MSI blocks compute instantaneously inside `always @(*)` and apply continuous
# `assign #delay` on outputs so closely spaced input edges are NEVER dropped by blocking `#`!
_TRUSTED_VERILOG_LIB = r"""`timescale 1ns/1ps

module _dla_74hc00(input wire A, input wire B, output wire Y);
  assign #8 Y = ~(A & B);
endmodule

module _dla_74hc04(input wire A, output wire Y);
  assign #7 Y = ~A;
endmodule

module _dla_74hc08(input wire A, input wire B, output wire Y);
  assign #8 Y = (A & B);
endmodule

module _dla_74hc10(input wire A, input wire B, input wire C, output wire Y);
  assign #9 Y = ~(A & B & C);
endmodule

module _dla_74hc20(input wire A, input wire B, input wire C, input wire D, output wire Y);
  assign #10 Y = ~(A & B & C & D);
endmodule

module _dla_74hc32(input wire A, input wire B, output wire Y);
  assign #8 Y = (A | B);
endmodule

module _dla_74hc86(input wire A, input wire B, output wire Y);
  assign #9 Y = (A ^ B);
endmodule

module _dla_74hc01(input wire A, input wire B, output wire Y);
  assign #9 Y = (A & B) === 1'b1 ? 1'b0 : ((A & B) === 1'b0 ? 1'bz : 1'bx);
endmodule

module _dla_74hc03(input wire A, input wire B, output wire Y);
  assign #9 Y = (A & B) === 1'b1 ? 1'b0 : ((A & B) === 1'b0 ? 1'bz : 1'bx);
endmodule

module _dla_74hc12(input wire A, input wire B, input wire C, output wire Y);
  assign #10 Y = (A & B & C) === 1'b1 ? 1'b0 : ((A & B & C) === 1'b0 ? 1'bz : 1'bx);
endmodule

module _dla_pullup(output wire OUT);
  pullup (OUT);
endmodule

module _dla_res(inout wire P1, inout wire P2);
  tran (P1, P2);
endmodule

module _dla_led(input wire A, input wire K);
endmodule

module _dla_seg7_cc(input wire a, input wire b, input wire c, input wire d, input wire e, input wire f, input wire g, input wire dp, input wire COM);
endmodule

module _dla_seg7_ca(input wire a, input wire b, input wire c, input wire d, input wire e, input wire f, input wire g, input wire dp, input wire COM);
endmodule

module _dla_74hc125(input wire OE_N, input wire A, output wire Y);
  assign #9 Y = (OE_N === 1'b0) ? A : ((OE_N === 1'b1) ? 1'bz : 1'bx);
endmodule

module _dla_74hc126(input wire OE, input wire A, output wire Y);
  assign #9 Y = (OE === 1'b1) ? A : ((OE === 1'b0) ? 1'bz : 1'bx);
endmodule

module _dla_74hc244(
  input wire OE_N,
  input wire A0, input wire A1, input wire A2, input wire A3,
  output wire Y0, output wire Y1, output wire Y2, output wire Y3
);
  assign #10 {Y3, Y2, Y1, Y0} = (OE_N === 1'b0) ? {A3, A2, A1, A0} : ((OE_N === 1'b1) ? 4'bzzzz : 4'bxxxx);
endmodule

module _dla_74hc245(
  input wire OE_N, input wire DIR,
  inout wire A0, inout wire A1, inout wire A2, inout wire A3, inout wire A4, inout wire A5, inout wire A6, inout wire A7,
  inout wire B0, inout wire B1, inout wire B2, inout wire B3, inout wire B4, inout wire B5, inout wire B6, inout wire B7
);
  assign #10 {B7,B6,B5,B4,B3,B2,B1,B0} = (OE_N === 1'b0 && DIR === 1'b1) ? {A7,A6,A5,A4,A3,A2,A1,A0} : 8'bzzzzzzzz;
  assign #10 {A7,A6,A5,A4,A3,A2,A1,A0} = (OE_N === 1'b0 && DIR === 1'b0) ? {B7,B6,B5,B4,B3,B2,B1,B0} : 8'bzzzzzzzz;
endmodule

module _dla_74hc138(
  input wire A, input wire B, input wire C,
  input wire G1, input wire G2A_N, input wire G2B_N,
  output wire Y0_N, output wire Y1_N, output wire Y2_N, output wire Y3_N,
  output wire Y4_N, output wire Y5_N, output wire Y6_N, output wire Y7_N
);
  reg [7:0] y_comb;
  always @(*) begin
    if (G1 === 1'b0 || G2A_N === 1'b1 || G2B_N === 1'b1) y_comb = 8'hff;
    else if (G1 === 1'b1 && G2A_N === 1'b0 && G2B_N === 1'b0 && (^({C,B,A}) !== 1'bx)) begin
      y_comb = 8'hff;
      y_comb[{C,B,A}] = 1'b0;
    end else y_comb = 8'hxx;
  end
  assign #12 {Y7_N, Y6_N, Y5_N, Y4_N, Y3_N, Y2_N, Y1_N, Y0_N} = y_comb;
endmodule

module _dla_74hc151(
  input wire S0, input wire S1, input wire S2, input wire E_N,
  input wire I0, input wire I1, input wire I2, input wire I3,
  input wire I4, input wire I5, input wire I6, input wire I7,
  output wire Y, output wire Y_N
);
  reg [7:0] din;
  reg y_comb;
  reg yn_comb;
  always @(*) begin
    din = {I7, I6, I5, I4, I3, I2, I1, I0};
    if (E_N === 1'b1) begin
      y_comb = 1'b0;
      yn_comb = 1'b1;
    end else if (E_N === 1'b0 && (^({S2,S1,S0}) !== 1'bx)) begin
      y_comb = din[{S2,S1,S0}];
      if (y_comb === 1'bz) y_comb = 1'bx;
      yn_comb = ~y_comb;
    end else begin
      y_comb = 1'bx;
      yn_comb = 1'bx;
    end
  end
  assign #12 Y = y_comb;
  assign #12 Y_N = yn_comb;
endmodule

module _dla_74hc153(
  input wire S0, input wire S1, input wire E_N,
  input wire I0, input wire I1, input wire I2, input wire I3,
  output wire Y
);
  reg [3:0] din;
  reg y_comb;
  always @(*) begin
    din = {I3, I2, I1, I0};
    if (E_N === 1'b1) y_comb = 1'b0;
    else if (E_N === 1'b0 && (^({S1,S0}) !== 1'bx)) begin
      y_comb = din[{S1,S0}];
      if (y_comb === 1'bz) y_comb = 1'bx;
    end else y_comb = 1'bx;
  end
  assign #12 Y = y_comb;
endmodule

module _dla_74hc48(
  input wire A, input wire B, input wire C, input wire D,
  input wire LT_N, input wire RBI_N, input wire BI_RBO_N,
  output wire a, output wire b, output wire c, output wire d, output wire e, output wire f, output wire g
);
  reg [6:0] seg_comb;
  always @(*) begin
    if (BI_RBO_N === 1'b0) seg_comb = 7'b0000000;
    else if (LT_N === 1'b0) seg_comb = 7'b1111111;
    else if (RBI_N === 1'b0 && {D,C,B,A} === 4'd0) seg_comb = 7'b0000000;
    else begin
      case ({D,C,B,A})
        4'd0: seg_comb = 7'b1111110; 4'd1: seg_comb = 7'b0110000; 4'd2: seg_comb = 7'b1101101; 4'd3: seg_comb = 7'b1111001;
        4'd4: seg_comb = 7'b0110011; 4'd5: seg_comb = 7'b1011011; 4'd6: seg_comb = 7'b1011111; 4'd7: seg_comb = 7'b1110000;
        4'd8: seg_comb = 7'b1111111; 4'd9: seg_comb = 7'b1111011; 4'd10: seg_comb = 7'b0001101; 4'd11: seg_comb = 7'b0011001;
        4'd12: seg_comb = 7'b0100011; 4'd13: seg_comb = 7'b1001011; 4'd14: seg_comb = 7'b0001111; 4'd15: seg_comb = 7'b0000000;
        default: seg_comb = 7'bxxxxxxx;
      endcase
    end
  end
  assign #14 {a,b,c,d,e,f,g} = seg_comb;
endmodule

module _dla_74hc74(
  input wire D, input wire CLK, input wire PRE_N, input wire CLR_N,
  output wire Q, output wire Q_N
);
  reg q_reg;
  reg prev_clk;
  initial begin
    q_reg = 1'b0;
    prev_clk = 1'bx;
  end
  always @(CLK) prev_clk <= CLK;
  always @(posedge CLK or negedge PRE_N or negedge CLR_N) begin
    if (PRE_N === 1'b0 && CLR_N === 1'b0) q_reg <= 1'b1;
    else if (PRE_N === 1'b0) q_reg <= 1'b1;
    else if (CLR_N === 1'b0) q_reg <= 1'b0;
    else if (CLK === 1'b1 && prev_clk === 1'b0) q_reg <= D;
  end
  assign #14 Q = (PRE_N === 1'b0 && CLR_N === 1'b0) ? 1'b1 : q_reg;
  assign #14 Q_N = (PRE_N === 1'b0 && CLR_N === 1'b0) ? 1'b1 : ~q_reg;
endmodule

module _dla_74hc161(
  input wire CLK, input wire CLR_N, input wire LD_N, input wire ENP, input wire ENT,
  input wire D0, input wire D1, input wire D2, input wire D3,
  output wire Q0, output wire Q1, output wire Q2, output wire Q3, output wire RCO
);
  reg [3:0] q_reg;
  reg prev_clk;
  initial begin
    q_reg = 4'd0;
    prev_clk = 1'bx;
  end
  always @(CLK) prev_clk <= CLK;
  always @(posedge CLK or negedge CLR_N) begin
    if (CLR_N === 1'b0) q_reg <= 4'd0;
    else if (CLK === 1'b1 && prev_clk === 1'b0) begin
      if (LD_N === 1'b0) q_reg <= {D3, D2, D1, D0};
      else if (LD_N === 1'b1 && ENP === 1'b1 && ENT === 1'b1) q_reg <= q_reg + 4'd1;
      else if (LD_N === 1'bx || ENP === 1'bx || ENT === 1'bx) q_reg <= 4'bxxxx;
    end
  end
  assign #15 {Q3, Q2, Q1, Q0} = q_reg;
  assign #16 RCO = (q_reg === 4'hF && ENT === 1'b1) ? 1'b1 : ((ENT === 1'b0 || q_reg !== 4'hF) ? 1'b0 : 1'bx);
endmodule

module _dla_74hc191(
  input wire CLK, input wire LOAD_N, input wire CTEN_N, input wire D_U,
  input wire D0, input wire D1, input wire D2, input wire D3,
  output wire Q0, output wire Q1, output wire Q2, output wire Q3,
  output wire MAX_MIN, output wire RCO_N
);
  reg [3:0] q_reg;
  reg prev_clk;
  initial begin
    q_reg = 4'd0;
    prev_clk = 1'bx;
  end
  always @(CLK) prev_clk <= CLK;
  always @(posedge CLK or negedge LOAD_N) begin
    if (LOAD_N === 1'b0) q_reg <= {D3, D2, D1, D0};
    else if (CLK === 1'b1 && prev_clk === 1'b0 && CTEN_N === 1'b0) begin
      if (D_U === 1'b0) q_reg <= q_reg + 4'd1;
      else if (D_U === 1'b1) q_reg <= q_reg - 4'd1;
      else q_reg <= 4'bxxxx;
    end
  end
  wire [3:0] q_eff = (LOAD_N === 1'b0) ? {D3, D2, D1, D0} : q_reg;
  wire mm_i = (D_U === 1'b0) ? (q_eff === 4'hF) : ((D_U === 1'b1) ? (q_eff === 4'h0) : 1'bx);
  assign #15 {Q3, Q2, Q1, Q0} = q_eff;
  assign #16 MAX_MIN = mm_i;
  assign #16 RCO_N = ~(mm_i & ~CTEN_N & ~CLK);
endmodule

module _dla_74hc194(
  input wire CLK, input wire CLR_N, input wire S0, input wire S1, input wire DSR, input wire DSL,
  input wire D0, input wire D1, input wire D2, input wire D3,
  output wire Q0, output wire Q1, output wire Q2, output wire Q3
);
  reg [3:0] q_reg;
  reg prev_clk;
  initial begin
    q_reg = 4'd0;
    prev_clk = 1'bx;
  end
  always @(CLK) prev_clk <= CLK;
  always @(posedge CLK or negedge CLR_N) begin
    if (CLR_N === 1'b0) q_reg <= 4'd0;
    else if (CLK === 1'b1 && prev_clk === 1'b0) begin
      if (S1 === 1'b1 && S0 === 1'b1) q_reg <= {D3, D2, D1, D0};
      else if (S1 === 1'b0 && S0 === 1'b1) q_reg <= {q_reg[2:0], DSR};
      else if (S1 === 1'b1 && S0 === 1'b0) q_reg <= {DSL, q_reg[3:1]};
    end
  end
  assign #15 {Q3, Q2, Q1, Q0} = q_reg;
endmodule

module _dla_74hc374(
  input wire CLK, input wire OE_N,
  input wire D0, input wire D1, input wire D2, input wire D3, input wire D4, input wire D5, input wire D6, input wire D7,
  output wire Q0, output wire Q1, output wire Q2, output wire Q3, output wire Q4, output wire Q5, output wire Q6, output wire Q7
);
  reg [7:0] q_reg;
  reg prev_clk;
  initial begin
    q_reg = 8'd0;
    prev_clk = 1'bx;
  end
  always @(CLK) prev_clk <= CLK;
  always @(posedge CLK) if (CLK === 1'b1 && prev_clk === 1'b0) q_reg <= {D7,D6,D5,D4,D3,D2,D1,D0};
  assign #14 {Q7,Q6,Q5,Q4,Q3,Q2,Q1,Q0} = (OE_N === 1'b0) ? q_reg : ((OE_N === 1'b1) ? 8'bzzzzzzzz : 8'bxxxxxxxx);
endmodule

module _dla_74hc573(
  input wire LE, input wire OE_N,
  input wire D0, input wire D1, input wire D2, input wire D3, input wire D4, input wire D5, input wire D6, input wire D7,
  output wire Q0, output wire Q1, output wire Q2, output wire Q3, output wire Q4, output wire Q5, output wire Q6, output wire Q7
);
  reg [7:0] q_reg;
  initial q_reg = 8'd0;
  always @(*) if (LE === 1'b1) q_reg = {D7,D6,D5,D4,D3,D2,D1,D0};
  assign #14 {Q7,Q6,Q5,Q4,Q3,Q2,Q1,Q0} = (OE_N === 1'b0) ? q_reg : ((OE_N === 1'b1) ? 8'bzzzzzzzz : 8'bxxxxxxxx);
endmodule
"""


def _resolve_exe(env_key: str, default_name: str, *, bundled_dir: Path | None = None) -> str | None:
    """Resolve executable strictly in order: env var -> project-relative bundled dir -> PATH."""
    env_val = os.environ.get(env_key, "").strip()
    if env_val and Path(env_val).is_file():
        return env_val
    if bundled_dir is not None:
        for cand_name in (f"{default_name}.exe", default_name):
            cand = bundled_dir / cand_name
            if cand.is_file():
                return str(cand)
    return shutil.which(default_name)


def _run_hidden_subproc(
    argv: list[str],
    *,
    cwd: str,
    timeout_s: int,
    max_output_bytes: int = _DEFAULT_MAX_OUTPUT_BYTES,
) -> tuple[int, str, str, bool]:
    """Run subprocess with no console window, subprocess-local DLL PATH prepend, timeout, and bounded streaming capture."""
    env = dict(os.environ)
    exe_parent = str(Path(argv[0]).resolve().parent)
    old_path = env.get("PATH", "")
    env["PATH"] = f"{exe_parent}{os.pathsep}{old_path}" if old_path else exe_parent

    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        shell=False,
        creationflags=_SUBPROC_CREATIONFLAGS,
    )
    out_buf = bytearray()
    err_buf = bytearray()
    trunc_flag = [False]

    def _drain(stream: Any, target: bytearray) -> None:
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                rem = max_output_bytes - len(target)
                if rem > 0:
                    target.extend(chunk[:rem])
                    if len(chunk) > rem:
                        trunc_flag[0] = True
                else:
                    trunc_flag[0] = True
        finally:
            try:
                stream.close()
            except Exception:
                pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, out_buf), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, err_buf), daemon=True)
    t_out.start()
    t_err.start()
    try:
        rc = proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
        t_out.join(timeout=2)
        t_err.join(timeout=2)
        raise
    t_out.join(timeout=5)
    t_err.join(timeout=5)
    return (
        rc,
        bytes(out_buf).decode("utf-8", errors="replace"),
        bytes(err_buf).decode("utf-8", errors="replace"),
        trunc_flag[0],
    )


def detect_external_simulators() -> dict[str, dict[str, Any]]:
    """Detect available offline Verilog simulators (Icarus Verilog first, ModelSim second)."""
    iverilog = _resolve_exe("DLA_IVERILOG_BIN", "iverilog", bundled_dir=_BUNDLED_IVERILOG_BIN)
    vvp = _resolve_exe("DLA_VVP_BIN", "vvp", bundled_dir=_BUNDLED_IVERILOG_BIN)
    vlib = _resolve_exe("DLA_VLIB_BIN", "vlib")
    vlog = _resolve_exe("DLA_VLOG_BIN", "vlog")
    vsim = _resolve_exe("DLA_VSIM_BIN", "vsim")
    return {
        "iverilog": {
            "available": bool(iverilog and vvp),
            "iverilog": iverilog,
            "vvp": vvp,
            "bundled_dir": str(_BUNDLED_IVERILOG_BIN),
        },
        "modelsim": {
            "available": bool(vlib and vlog and vsim),
            "vlib": vlib,
            "vlog": vlog,
            "vsim": vsim,
        },
    }


def check_netlist_cross_sim_support(netlist: dict[str, Any]) -> tuple[bool, list[str]]:
    """Return (supported, unsupported_chips) against the trusted Verilog IC whitelist."""
    unsupported: list[str] = []
    for c in (netlist.get("components") or []):
        if not isinstance(c, dict):
            continue
        cname = str(c.get("chip") or "").strip().upper()
        ch = chips_mod.get_chip(cname)
        canon = ch["name"] if ch else cname
        if canon not in TRUSTED_VERILOG_CHIPS and canon not in unsupported:
            unsupported.append(canon)
    return (len(unsupported) == 0), unsupported


def _detect_unreset_derived_clock_notice(norm: dict[str, Any]) -> str | None:
    """Notice when a sequential IC uses a derived/inverted clock without hardware reset (power-on X->1 edge caveat)."""
    inputs = [i for i in (norm.get("inputs") or []) if isinstance(i, dict) and i.get("name")]
    clk_in_names = {str(i["name"]) for i in inputs if str(i.get("kind") or "") == "clock"}
    rst_in_names = {str(i["name"]) for i in inputs if str(i.get("kind") or "") in ("reset", "reset_n")}
    pin_to_net: dict[tuple[str, str], str] = {}
    clk_nets: set[str] = set()
    rst_nets: set[str] = set()
    for net in (norm.get("nets") or []):
        if not isinstance(net, dict):
            continue
        nm = str(net.get("name") or "")
        for nd in (net.get("nodes") or []):
            s = str(nd)
            if "." in s:
                cid, pname = s.split(".", 1)
                pin_to_net[(cid, pname)] = nm
            else:
                if s in clk_in_names:
                    clk_nets.add(nm)
                if s in rst_in_names:
                    rst_nets.add(nm)
    flagged: list[str] = []
    for c in (norm.get("components") or []):
        if not isinstance(c, dict):
            continue
        cid = str(c.get("id") or "")
        ch = chips_mod.get_chip(str(c.get("chip") or ""))
        if not ch or ch["name"] not in ("74HC74", "74HC161", "74HC191", "74HC194", "74HC374"):
            continue
        cnet = pin_to_net.get((cid, "CLK"))
        if cnet and cnet not in clk_nets:
            rpins = ("CLR_N", "PRE_N") if ch["name"] == "74HC74" else (("LOAD_N",) if ch["name"] == "74HC191" else ("CLR_N",))
            has_rst = any(pin_to_net.get((cid, rp)) in rst_nets for rp in rpins)
            if not has_rst:
                flagged.append(cid)
    if flagged:
        return f"器件 {flagged} 使用派生时钟且无独立硬件复位，上电瞬态派生时钟由 X→1/0→1 时在事件仿真器中可能产生额外初态跳变"
    return None


def generate_trusted_verilog_testbench(
    netlist: dict[str, Any],
    *,
    cycles: int = 16,
    reset_cycles: int = 1,
    vectors: list[dict[str, Any]] | None = None,
    vector_layout: str = "auto",
    half_period_ns: int = 100,
    glitch_threshold_ns: int = 45,
) -> tuple[str, dict[str, Any]]:
    """Lower a canonical physical netlist + controlled stimulus into trusted Verilog-2005 testbench.

    Uses strictly sanitized synthetic identifiers (`n_0`, `u_0`, `in_0`, `out_0`) and exact
    case-sensitive canonical pin names so no raw string can inject Verilog and `74HC48.A` vs `.a`
    never collide. Reset phase holds CLK=0 throughout `reset_cycles` matching `simulator.py`.
    """
    norm = chips_mod.normalize_netlist(netlist)
    comps = [c for c in (norm.get("components") or []) if isinstance(c, dict)]
    inputs = [i for i in (norm.get("inputs") or []) if isinstance(i, dict) and i.get("name")]
    outputs = [o for o in (norm.get("outputs") or []) if isinstance(o, dict) and o.get("name")]
    nets = [n for n in (norm.get("nets") or []) if isinstance(n, dict) and n.get("name")]

    comp_by_id = {str(c["id"]): c for c in comps if c.get("id")}
    net_map: dict[str, str] = {"VCC": "1'b1", "GND": "1'b0"}
    net_idx = 0
    for net in nets:
        nm = str(net["name"])
        if nm not in net_map:
            net_map[nm] = f"n_{net_idx}"
            net_idx += 1

    # Case-sensitive canonical pin mapping (protects 74HC48 A/B/C/D vs a/b/c/d!)
    pin_to_net: dict[tuple[str, str], str] = {}
    in_to_net: dict[str, str] = {}
    in_names_set = {str(i["name"]) for i in inputs}
    for net in nets:
        nm = str(net["name"])
        for nd in (net.get("nodes") or []):
            s = str(nd)
            if "." in s:
                cid, pname = s.split(".", 1)
                comp_d = comp_by_id.get(cid)
                canon_p = pname
                if comp_d is not None:
                    ch_d = chips_mod.get_chip(str(comp_d.get("chip") or ""))
                    upins = ((ch_d or {}).get("units") or {}).get(str(comp_d.get("unit") or "A"), {})
                    if pname not in upins:
                        pi = chips_mod.resolve_pin(comp_d, pname)
                        if pi and pi.get("canon_name"):
                            canon_p = str(pi["canon_name"])
                pin_to_net[(cid, canon_p)] = nm
            elif s in in_names_set:
                in_to_net[s] = nm

    for inp in inputs:
        inm = str(inp["name"])
        if inm not in in_to_net:
            if inm not in net_map:
                net_map[inm] = f"n_{net_idx}"
                net_idx += 1
            in_to_net[inm] = inm

    in_reg_map: dict[str, str] = {str(inp["name"]): f"in_{idx}" for idx, inp in enumerate(inputs)}
    out_names: list[str] = [str(o["name"]) for o in outputs]
    out_wire_exprs: list[str] = [net_map.get(str(o.get("net") or o["name"]), "1'bx") for o in outputs]

    lines: list[str] = [_TRUSTED_VERILOG_LIB, "", "module _dla_tb;"]
    for idx in range(net_idx):
        lines.append(f"  wire n_{idx};")
    for idx, inp in enumerate(inputs):
        lines.append(f"  reg in_{idx};")
        nm = in_to_net[str(inp["name"])]
        if nm not in ("VCC", "GND"):
            lines.append(f"  assign {net_map[nm]} = in_{idx};")

    for u_idx, comp in enumerate(comps):
        cid = str(comp["id"])
        ch = chips_mod.get_chip(str(comp["chip"]))
        if not ch or ch["name"] not in TRUSTED_VERILOG_CHIPS:
            raise ValueError(f"Unsupported chip for Verilog cross-sim: {comp.get('chip')}")
        cname = ch["name"]
        mod_nm = f"_dla_{cname.lower()}"
        unit_pins = (ch.get("units") or {}).get(str(comp.get("unit") or "A"), {})
        port_exprs: list[str] = []
        for pname, pinfo in unit_pins.items():
            net_nm = pin_to_net.get((cid, pname))
            if net_nm is not None and net_nm in net_map:
                sig = net_map[net_nm]
            else:
                sig = "" if pinfo.get("dir") == "out" else "1'bx"
            port_exprs.append(f".{pname}({sig})")
        lines.append(f"  {mod_nm} u_{u_idx} ({', '.join(port_exprs)});")

    for o_idx, wexpr in enumerate(out_wire_exprs):
        lines.append(f"  wire out_{o_idx} = {wexpr};")
    lines.append("  reg monitor_active;")
    lines.append(f"  integer glitch_thresh_ns = {int(glitch_threshold_ns)};")
    # Integer nanosecond timestamps ($time is in timescale units = 1ns; printed with %0d so NEVER scaled to ps!)
    for o_idx in range(len(out_names)):
        lines.extend([
            f"  integer last_t_{o_idx};",
            f"  integer dt_{o_idx};",
            f"  reg prev_v_{o_idx};",
            f"  reg curr_v_{o_idx};",
            f"  always @(out_{o_idx}) begin",
            f"    if (monitor_active) begin",
            f"      dt_{o_idx} = $time - last_t_{o_idx};",
            f"      if (dt_{o_idx} > 0 && dt_{o_idx} < glitch_thresh_ns && out_{o_idx} === prev_v_{o_idx} && curr_v_{o_idx} !== prev_v_{o_idx}) begin",
            f"        $display(\"GLITCH {o_idx} %0d %0d %b %b %b\", last_t_{o_idx}, dt_{o_idx}, prev_v_{o_idx}, curr_v_{o_idx}, out_{o_idx});",
            f"      end",
            f"      prev_v_{o_idx} = curr_v_{o_idx};",
            f"      curr_v_{o_idx} = out_{o_idx};",
            f"      last_t_{o_idx} = $time;",
            f"    end else begin",
            f"      prev_v_{o_idx} = out_{o_idx};",
            f"      curr_v_{o_idx} = out_{o_idx};",
            f"      last_t_{o_idx} = $time;",
            f"    end",
            f"  end",
        ])

    clock_names = [str(i["name"]) for i in inputs if str(i.get("kind") or "signal") == "clock"]
    reset_n_names = [str(i["name"]) for i in inputs if str(i.get("kind") or "") == "reset_n"]
    reset_p_names = [str(i["name"]) for i in inputs if str(i.get("kind") or "") == "reset"]
    default_in = {
        str(i["name"]): (1 if str(i.get("kind") or "") == "reset_n" else int(i.get("default", 0) or 0))
        for i in inputs
    }

    total_cycles = int(cycles)
    rc = max(0, int(reset_cycles))
    vecs = vectors if isinstance(vectors, list) else None
    vl_norm = str(vector_layout or "auto").strip().lower()
    if vecs is not None:
        if vl_norm == "reset_and_run":
            vecs_inc_rst = True
        elif vl_norm == "run_only":
            vecs_inc_rst = False
        else:
            vecs_inc_rst = rc > 0 and len(vecs) >= (rc + total_cycles)
    else:
        vecs_inc_rst = False

    def _drive_in_lines(vals: dict[str, int]) -> list[str]:
        return [f"    {in_reg_map[nm]} = 1'b{1 if int(vals.get(nm, 0)) else 0};" for nm in in_reg_map]

    hp = max(40, int(half_period_ns))
    sample_wait = max(10, hp - 10)
    tail_wait = hp - sample_wait
    out_fmt = "".join("%b" for _ in out_names)
    out_args = ", ".join(f"out_{i}" for i in range(len(out_names)))

    lines.append("  initial begin")
    lines.append("    $timeformat(-9, 0, \"\", 1);")
    lines.append("    monitor_active = 1'b0;")

    # Reset phase: EXACT match with simulator.py — hold CLK=0 throughout reset_cycles (NO spurious rising edge!)
    if rc > 0:
        for r_i in range(rc):
            rv = dict(default_in)
            if vecs is not None and vecs_inc_rst and r_i < len(vecs) and isinstance(vecs[r_i], dict):
                for k, v in vecs[r_i].items():
                    if k in rv:
                        rv[k] = int(v)
            for rn in reset_n_names:
                rv[rn] = 0
            for rp in reset_p_names:
                rv[rp] = 1
            for ck in clock_names:
                rv[ck] = 0
            lines.extend(_drive_in_lines(rv))
            lines.append(f"    #{hp};")
    else:
        # Settle initial inputs with CLK=0 before run phase (matching simulator.py initial settle)
        init_vals = dict(default_in)
        if vecs is not None and len(vecs) > 0 and isinstance(vecs[0], dict):
            for k, v in vecs[0].items():
                if k in init_vals and k not in clock_names:
                    init_vals[k] = int(v)
        for ck in clock_names:
            init_vals[ck] = 0
        lines.extend(_drive_in_lines(init_vals))
        lines.append(f"    #{hp};")

    # Pre-run base settle with reset deasserted and CLK=0 (matching simulator.py run_base settle before cycle 0)
    run_base = dict(default_in)
    first_run_idx = rc if vecs_inc_rst else 0
    if vecs is not None and first_run_idx < len(vecs) and isinstance(vecs[first_run_idx], dict):
        for k, v in vecs[first_run_idx].items():
            if k in run_base and k not in clock_names:
                run_base[k] = int(v)
    for ck in clock_names:
        run_base[ck] = 0
    lines.extend(_drive_in_lines(run_base))
    lines.append(f"    #{hp};")

    # Run phase: sample exact chronological half-cycles [CLK=0 (pre-edge), CLK=1 (high-phase)]
    lines.append("    monitor_active = 1'b1;")
    for cyc in range(total_cycles):
        cv = dict(default_in)
        v_idx = (rc + cyc) if vecs_inc_rst else cyc
        if vecs is not None and v_idx < len(vecs) and isinstance(vecs[v_idx], dict):
            for k, v in vecs[v_idx].items():
                if k in cv:
                    cv[k] = int(v)
        # Half-cycle 0: CLK = 0 (pre-edge settled state)
        for ck in clock_names:
            cv[ck] = 0
        lines.extend(_drive_in_lines(cv))
        lines.append(f"    #{sample_wait};")
        lines.append(f"    $display(\"HC {cyc * 2} 0 {out_fmt}\", {out_args});")
        lines.append(f"    #{tail_wait};")
        # Half-cycle 1: CLK = 1 (post-rising-edge high phase)
        for ck in clock_names:
            cv[ck] = 1
        lines.extend(_drive_in_lines(cv))
        lines.append(f"    #{sample_wait};")
        lines.append(f"    $display(\"HC {cyc * 2 + 1} 1 {out_fmt}\", {out_args});")
        lines.append(f"    #{tail_wait};")

    lines.append("    $finish;")
    lines.append("  end")
    lines.append("endmodule")
    meta = {
        "outputs": out_names,
        "cycles": total_cycles,
        "reset_cycles": rc,
        "half_period_ns": hp,
        "glitch_threshold_ns": int(glitch_threshold_ns),
        "unreset_derived_clock_notice": _detect_unreset_derived_clock_notice(norm),
    }
    return "\n".join(lines) + "\n", meta


def parse_verilog_sim_output(
    stdout_text: str,
    output_names: list[str],
    *,
    builtin_half_cycle_sequences: dict[str, str] | None = None,
    expected_half_cycles: int | None = None,
    output_truncated: bool = False,
) -> dict[str, Any]:
    """Parse `HC ...` and `GLITCH ...` lines from Icarus/ModelSim stdout and strictly cross-check."""
    if not output_names:
        return {
            "status": "unverified",
            "half_cycles_sampled": 0,
            "expected_half_cycles": 0,
            "half_cycle_sequences": {},
            "matches_builtin": False,
            "mismatches": [],
            "unknown_outputs": [],
            "glitch_count": 0,
            "glitches": [],
            "reason": "网表无声明输出端口，无法执行两相输出波形交叉验证",
        }
    if not isinstance(builtin_half_cycle_sequences, dict) or not builtin_half_cycle_sequences:
        return {
            "status": "unverified",
            "half_cycles_sampled": 0,
            "expected_half_cycles": int(expected_half_cycles or 0),
            "half_cycle_sequences": {},
            "matches_builtin": False,
            "mismatches": [],
            "unknown_outputs": [],
            "glitch_count": 0,
            "glitches": [],
            "reason": "缺少内置仿真半周期基准波形，交叉验证未完成（不视作通过）",
        }

    hc_rows: dict[int, tuple[int, str]] = {}
    phase_errors: list[dict[str, Any]] = []
    glitches: list[dict[str, Any]] = []

    for raw_line in (stdout_text or "").splitlines():
        line = raw_line.strip()
        if line.startswith("# "):
            line = line[2:].strip()
        m_hc = re.match(r"^HC\s+(\d{1,12})\s+([01])\s+([01xXzZ]+)$", line)
        if m_hc:
            hc_idx = int(m_hc.group(1))
            clk_phase = int(m_hc.group(2))
            bits = m_hc.group(3).upper()
            expected_phase = hc_idx % 2
            if clk_phase != expected_phase:
                phase_errors.append({"half_cycle": hc_idx, "expected_phase": expected_phase, "actual_phase": clk_phase})
            elif len(bits) != len(output_names):
                phase_errors.append({"half_cycle": hc_idx, "reason": f"输出位宽不匹配 ({len(bits)} != {len(output_names)})"})
            elif hc_idx in hc_rows:
                phase_errors.append({"half_cycle": hc_idx, "reason": "重复半周期索引"})
            else:
                hc_rows[hc_idx] = (clk_phase, bits)
            continue
        if re.match(r"^HC(?:[^A-Za-z]|$)", line):
            phase_errors.append({"line": line[:120], "reason": "非法或格式错误的 HC 采样行"})
            continue
        m_gl = re.match(r"^GLITCH\s+(\d{1,12})\s+(\d{1,12})\s+(\d{1,12})\s+([01xXzZ])\s+([01xXzZ])\s+([01xXzZ])$", line)
        if m_gl:
            o_idx = int(m_gl.group(1))
            if 0 <= o_idx < len(output_names):
                glitches.append({
                    "output": output_names[o_idx],
                    "time_ns": int(m_gl.group(2)),
                    "width_ns": int(m_gl.group(3)),
                    "transition": f"{m_gl.group(4).upper()}->{m_gl.group(5).upper()}->{m_gl.group(6).upper()}",
                })
            else:
                phase_errors.append({"line": line[:120], "reason": f"GLITCH 输出索引越界 ({o_idx})"})
            continue
        if re.match(r"^GLITCH(?:[^A-Za-z]|$)", line):
            phase_errors.append({"line": line[:120], "reason": "非法或格式错误的 GLITCH 行"})
            continue

    target_hc = expected_half_cycles if (isinstance(expected_half_cycles, int) and expected_half_cycles > 0) else (
        max(hc_rows.keys()) + 1 if hc_rows else 0
    )
    missing_indices = [k for k in range(target_hc) if k not in hc_rows]
    # P1-03: Strict index-set equality — extra or out-of-range HC samples (e.g. HC 2 0 X when expected=2) MUST NOT be ignored!
    extra_indices = sorted(k for k in hc_rows.keys() if k < 0 or k >= target_hc)
    hc_seqs: dict[str, list[str]] = {nm: [] for nm in output_names}
    for k in range(target_hc):
        row = hc_rows.get(k)
        if row is None:
            for nm in output_names:
                hc_seqs[nm].append("?")
        else:
            _, bits = row
            for idx, nm in enumerate(output_names):
                hc_seqs[nm].append(bits[idx])

    ext_hc_map = {nm: "".join(chars) for nm, chars in hc_seqs.items()}
    unknown_outputs: list[dict[str, Any]] = []
    for nm, seq_s in ext_hc_map.items():
        if "X" in seq_s or "Z" in seq_s:
            first_u = next(i for i, ch in enumerate(seq_s) if ch in ("X", "Z"))
            unknown_outputs.append({
                "output": nm,
                "first_unknown_half_cycle": first_u,
                "cycle": first_u // 2,
                "clk_phase": first_u % 2,
                "value": seq_s[first_u],
            })

    mismatches: list[dict[str, Any]] = []
    for nm in output_names:
        b_seq = str(builtin_half_cycle_sequences.get(nm) or "").upper()
        e_seq = ext_hc_map.get(nm, "")
        if len(b_seq) != len(e_seq) or len(b_seq) == 0:
            mismatches.append({
                "output": nm,
                "reason": "两相波形采样长度不一致或缺少内置基准",
                "builtin_len": len(b_seq),
                "external_len": len(e_seq),
            })
            continue
        for k in range(len(b_seq)):
            if b_seq[k] != e_seq[k]:
                mismatches.append({
                    "output": nm,
                    "first_mismatch_half_cycle": k,
                    "cycle": k // 2,
                    "clk_phase": k % 2,
                    "builtin": b_seq[k],
                    "external": e_seq[k],
                    "builtin_prefix": b_seq[:32],
                    "external_prefix": e_seq[:32],
                })
                break

    hc_count = len(hc_rows)
    incomplete_or_bad = bool(output_truncated or phase_errors or missing_indices or extra_indices or hc_count != target_hc or hc_count == 0)
    if incomplete_or_bad:
        status = "unverified"
    elif mismatches or unknown_outputs:
        status = "mismatch"
    elif glitches:
        status = "verified_with_glitches"
    else:
        status = "verified_match"

    out_d: dict[str, Any] = {
        "status": status,
        "half_cycles_sampled": hc_count,
        "expected_half_cycles": target_hc,
        "half_cycle_sequences": ext_hc_map,
        "matches_builtin": bool((not incomplete_or_bad) and (not mismatches) and (not unknown_outputs)),
        "mismatches": mismatches[:8],
        "unknown_outputs": unknown_outputs[:8],
        "glitch_count": len(glitches),
        "glitches": glitches[:16],
        "timing_model_note": "外部事件仿真采用示意性 74HC 典型传播延迟模型（非硅片实测延迟）",
    }
    if extra_indices:
        out_d["extra_half_cycles"] = extra_indices[:16]
    if missing_indices:
        out_d["missing_half_cycles"] = missing_indices[:16]
    if phase_errors:
        out_d["phase_errors"] = phase_errors[:8]
    if output_truncated:
        out_d["output_truncated"] = True
    if status == "unverified":
        out_d["reason"] = (
            "外部仿真输出被截断、缺样或相位序列不完整，不能判定通过"
            if (output_truncated or missing_indices or phase_errors)
            else "外部仿真未输出任何有效半周期采样，不能判定通过"
        )
    elif unknown_outputs and not mismatches:
        out_d["reason"] = f"外部事件仿真输出含未知态 X/Z ({[u['output'] for u in unknown_outputs]})，不能判定通过"
    return out_d


def run_external_verilog_cross_verify(
    netlist: dict[str, Any],
    *,
    backend: str = "auto",
    cycles: int = 16,
    reset_cycles: int = 1,
    vectors: list[dict[str, Any]] | None = None,
    vector_layout: str = "auto",
    builtin_half_cycle_sequences: dict[str, str] | None = None,
    timeout_s: int = 20,
    half_period_ns: int = 100,
    glitch_threshold_ns: int = 45,
) -> dict[str, Any]:
    """Run optional offline Icarus Verilog / ModelSim event-driven cross-verification.

    Never fakes pass and never silently alters or clamps stimulus.
    """
    supported, unsupported_chips = check_netlist_cross_sim_support(netlist)
    if not supported:
        return {
            "status": "unverified",
            "available": False,
            "supported": False,
            "backend": None,
            "unsupported_chips": unsupported_chips,
            "reason": f"网表包含专业事件仿真白名单暂不支持的器件 {unsupported_chips}，交叉验证未执行（不视作通过）",
        }

    norm = chips_mod.normalize_netlist(netlist)
    outputs = [o for o in (norm.get("outputs") or []) if isinstance(o, dict) and o.get("name")]
    inputs = [i for i in (norm.get("inputs") or []) if isinstance(i, dict) and i.get("name")]
    clock_names = {str(i["name"]) for i in inputs if str(i.get("kind") or "") == "clock"}

    # Strict preconditions: NEVER silently alter/clamp stimulus or skip missing reference!
    if not outputs:
        return {"status": "unverified", "available": False, "supported": True, "backend": None, "reason": "网表无输出端口，交叉验证未执行"}
    if not clock_names:
        return {"status": "unverified", "available": False, "supported": True, "backend": None, "reason": "当前外部交叉验证仅覆盖带自动时钟的时序电路，非时钟电路未执行"}
    if not isinstance(builtin_half_cycle_sequences, dict) or not builtin_half_cycle_sequences:
        return {"status": "unverified", "available": False, "supported": True, "backend": None, "reason": "缺少内置仿真半周期基准波形，交叉验证未执行（不视作通过）"}
    if int(cycles) < 1 or int(cycles) > MAX_CROSS_SIM_CYCLES:
        return {
            "status": "unverified",
            "available": False,
            "supported": True,
            "backend": None,
            "reason": f"请求周期数 cycles={cycles} 超出外部交叉验证上限 (1..{MAX_CROSS_SIM_CYCLES})，未截断激励，交叉验证未执行",
        }
    if isinstance(vectors, list):
        for v_idx, v in enumerate(vectors):
            if not isinstance(v, dict):
                return {"status": "unverified", "available": False, "supported": True, "backend": None, "reason": f"vectors[{v_idx}] 格式非法，交叉验证未执行"}
            for k, val in v.items():
                if k in clock_names:
                    return {"status": "unverified", "available": False, "supported": True, "backend": None, "reason": f"vectors 包含手动时钟激励 '{k}'，外部交叉验证暂不覆写手动时钟，未执行"}
                if isinstance(val, bool) or val not in (0, 1, "0", "1"):
                    return {"status": "unverified", "available": False, "supported": True, "backend": None, "reason": f"vectors[{v_idx}]['{k}']={val!r} 含非 0/1 未知值，未静默改写，交叉验证未执行"}

    detected = detect_external_simulators()
    req_backend = str(backend or "auto").strip().lower()
    chosen: str | None = None
    if req_backend == "iverilog":
        chosen = "iverilog" if detected["iverilog"]["available"] else None
    elif req_backend == "modelsim":
        chosen = "modelsim" if detected["modelsim"]["available"] else None
    else:
        if detected["iverilog"]["available"]:
            chosen = "iverilog"
        elif detected["modelsim"]["available"]:
            chosen = "modelsim"

    if chosen is None:
        return {
            "status": "unverified",
            "available": False,
            "supported": True,
            "backend": None,
            "checked_backends": ["iverilog", "modelsim"] if req_backend == "auto" else [req_backend],
            "reason": "未检测到本地离线 Icarus Verilog (iverilog/vvp) 或 ModelSim (vlib/vlog/vsim)，专业事件仿真交叉验证未执行（不视作通过）",
        }

    tb_src, meta = generate_trusted_verilog_testbench(
        norm,
        cycles=int(cycles),
        reset_cycles=int(reset_cycles),
        vectors=vectors,
        vector_layout=vector_layout,
        half_period_ns=half_period_ns,
        glitch_threshold_ns=glitch_threshold_ns,
    )

    sim_truncated = False
    try:
        with tempfile.TemporaryDirectory(prefix="dla_xsim_") as td:
            td_path = Path(td)
            tb_file = td_path / "tb.v"
            tb_file.write_text(tb_src, encoding="utf-8")

            if chosen == "iverilog":
                out_vvp = td_path / "sim.vvp"
                c_rc, c_out, c_err, _ = _run_hidden_subproc(
                    [str(detected["iverilog"]["iverilog"]), "-g2005", "-o", str(out_vvp), str(tb_file)],
                    cwd=td,
                    timeout_s=timeout_s,
                )
                if c_rc != 0:
                    return {
                        "status": "unverified",
                        "available": True,
                        "supported": True,
                        "backend": "iverilog",
                        "reason": f"iverilog 编译失败 (rc={c_rc}): {(c_err or c_out)[:300]}",
                    }
                r_rc, sim_stdout, r_err, sim_truncated = _run_hidden_subproc(
                    [str(detected["iverilog"]["vvp"]), str(out_vvp)],
                    cwd=td,
                    timeout_s=timeout_s,
                )
                if r_rc != 0:
                    return {
                        "status": "unverified",
                        "available": True,
                        "supported": True,
                        "backend": "iverilog",
                        "reason": f"vvp 运行失败 (rc={r_rc}): {(r_err or sim_stdout)[:300]}",
                    }
            else:
                for argv, stage in (
                    ([str(detected["modelsim"]["vlib"]), "work"], "vlib"),
                    ([str(detected["modelsim"]["vlog"]), "-quiet", str(tb_file)], "vlog"),
                ):
                    p_rc, p_out, p_err, _ = _run_hidden_subproc(argv, cwd=td, timeout_s=timeout_s)
                    if p_rc != 0:
                        return {
                            "status": "unverified",
                            "available": True,
                            "supported": True,
                            "backend": "modelsim",
                            "reason": f"ModelSim {stage} 失败 (rc={p_rc}): {(p_err or p_out)[:300]}",
                        }
                r_rc, sim_stdout, r_err, sim_truncated = _run_hidden_subproc(
                    [str(detected["modelsim"]["vsim"]), "-c", "-quiet", "_dla_tb", "-do", "run -all; quit -f"],
                    cwd=td,
                    timeout_s=timeout_s,
                )
                if r_rc != 0:
                    return {
                        "status": "unverified",
                        "available": True,
                        "supported": True,
                        "backend": "modelsim",
                        "reason": f"ModelSim vsim 运行失败 (rc={r_rc}): {(r_err or sim_stdout)[:300]}",
                    }
    except subprocess.TimeoutExpired:
        return {
            "status": "unverified",
            "available": True,
            "supported": True,
            "backend": chosen,
            "reason": f"{chosen} 事件仿真超时 ({timeout_s}s)，交叉验证未完成（不视作通过）",
        }
    except Exception as exc:
        return {
            "status": "unverified",
            "available": True,
            "supported": True,
            "backend": chosen,
            "reason": f"{chosen} 执行异常: {exc}",
        }

    parsed = parse_verilog_sim_output(
        sim_stdout,
        meta["outputs"],
        builtin_half_cycle_sequences=builtin_half_cycle_sequences,
        expected_half_cycles=meta["cycles"] * 2,
        output_truncated=sim_truncated,
    )
    res_out: dict[str, Any] = {
        "available": True,
        "supported": True,
        "backend": chosen,
        "half_period_ns": meta["half_period_ns"],
        "glitch_threshold_ns": meta["glitch_threshold_ns"],
        **parsed,
    }
    if meta.get("unreset_derived_clock_notice"):
        res_out["unreset_derived_clock_notice"] = meta["unreset_derived_clock_notice"]
    return res_out


__all__ = [
    "TRUSTED_VERILOG_CHIPS",
    "MAX_CROSS_SIM_CYCLES",
    "detect_external_simulators",
    "check_netlist_cross_sim_support",
    "generate_trusted_verilog_testbench",
    "parse_verilog_sim_output",
    "run_external_verilog_cross_verify",
]
