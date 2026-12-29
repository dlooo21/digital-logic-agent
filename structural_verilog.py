# -*- coding: utf-8 -*-
"""Restricted Structural Verilog Named-Port IC Instance Parser & Lowering Engine.

100% Python 3.12 standard library, zero external dependencies.

Security & Physical Integrity Invariants:
  - Accepts ONLY restricted structural Verilog: optional module/endmodule header,
    input/output/wire declarations, pure alias `assign` (no logic operators, no duplicate
    or multi-driver LHS, no input LHS, no self/cyclic alias), and named-port physical IC
    instances from the project chip library (`chips.py`).
  - Hard-rejects ALL behavioral/RTL/testbench constructs (`always`, `initial`, `reg`,
    `logic`, `if`, `case`, `for`, `function`, `task`, `#delay`, `$` system tasks,
    preprocessor directives, built-in Verilog gate primitives, positional port lists,
    and operator expressions inside port bindings or `assign`).
  - Rejects vector/scalar collisions (e.g. `wire [3:0] x;` + `wire x_1;`), out-of-bounds
    bit-selects, and bare vectors connected to scalar IC pins.
  - Preserves exact case-sensitive canonical pin names (e.g. `74HC48.A` vs `74HC48.a`)
    and catches duplicate logic or power pins.
  - Always lowers into the single canonical physical netlist dict verified through
    `chips.normalize_netlist`, physical inventory limits, ERC, and oscillation gates.
"""

from __future__ import annotations

import re
from typing import Any

import chips as chips_mod

_FORBIDDEN_KEYWORDS = frozenset({
    "always", "always_comb", "always_ff", "always_latch", "initial", "final",
    "reg", "logic", "bit", "byte", "shortint", "int", "longint", "integer", "real", "realtime", "time",
    "if", "else", "case", "casex", "casez", "default", "for", "while", "repeat", "forever", "do",
    "begin", "end", "fork", "join", "join_any", "join_none",
    "function", "endfunction", "task", "endtask",
    "generate", "endgenerate", "genvar",
    "posedge", "negedge", "edge", "wait", "event",
    "specify", "endspecify", "specparam", "defparam",
    "primitive", "endprimitive", "table", "endtable",
    "force", "release", "deassign", "disable", "assert", "property", "sequence",
    # Built-in Verilog primitives (must use real library ICs so BOM & inventory stay truthful!)
    "and", "nand", "or", "nor", "xor", "xnor", "not", "buf",
    "bufif0", "bufif1", "notif0", "notif1",
    "pmos", "nmos", "cmos", "rpmos", "rnmos", "rcmos",
    "tran", "tranif0", "tranif1", "rtran", "rtranif0", "rtranif1",
    "pullup", "pulldown", "supply0", "supply1",
})

_VERILOG_CONST_ZERO = frozenset({"0", "1'B0", "1'D0", "1'H0", "'0"})
_VERILOG_CONST_ONE = frozenset({"1", "1'B1", "1'D1", "1'H1", "'1"})

_SCALAR_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]*$")
_BIT_SELECT_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s*\[\s*(\d+)\s*\]$")
_RANGE_RE = re.compile(r"^\[\s*(\d+)\s*:\s*(\d+)\s*\]$")

_CLK_NAME_RE = re.compile(r"^(?:CLK|CLOCK|CP|CK)(?:$|[_0-9])", re.IGNORECASE)
_RST_N_NAME_RE = re.compile(r"^(?:RST|RESET|CLR|MR|SRST|ARST)[A-Z0-9_]*_N$|^N_?(?:RST|RESET|CLR)$", re.IGNORECASE)
_RST_P_NAME_RE = re.compile(r"^(?:RST|RESET|CLR|MR)(?:$|[_0-9])", re.IGNORECASE)


class StructuralVerilogError(ValueError):
    def __init__(self, code: str, message: str, *, line: int | None = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.line = line


def _normalize_signal_token(
    raw: str,
    *,
    bus_ranges: dict[str, tuple[int, int]] | None = None,
    scalar_decls: set[str] | None = None,
) -> str:
    """Normalize a scalar net name, validated bit-select `Q[0]` -> `Q_0`, or rail/constant literal."""
    s = raw.strip()
    if not s:
        raise StructuralVerilogError("EMPTY_PORT_CONNECTION", "命名端口括号内不能为空，未连接脚请省略或接 1'b0/1'b1/VCC/GND")
    if any(ch in s for ch in ("&", "|", "^", "~", "!", "+", "-", "*", "/", "%", "?", ":", "{", "}", "<", ">", "=", "@", "#")):
        raise StructuralVerilogError(
            "NON_STRUCTURAL_PORT_EXPR",
            f"端口连接 '{s}' 包含逻辑运算符或非结构化表达式；反相/组合逻辑必须实例化真实芯片门（如 74HC04/74HC00）",
        )
    u = s.upper()
    if u in _VERILOG_CONST_ZERO:
        return "GND"
    if u in _VERILOG_CONST_ONE:
        return "VCC"
    pwr = chips_mod.normalize_power_name(s)
    if pwr is not None:
        return pwr
    m_bs = _BIT_SELECT_RE.match(s)
    if m_bs:
        base = m_bs.group(1)
        idx = int(m_bs.group(2))
        br = bus_ranges or {}
        if base in br:
            hi, lo = br[base]
            lo_b, hi_b = (lo, hi) if hi >= lo else (hi, lo)
            if not (lo_b <= idx <= hi_b):
                raise StructuralVerilogError(
                    "BUS_INDEX_OUT_OF_RANGE",
                    f"位选 '{s}' 越界：总线 '{base}' 声明范围为 [{hi}:{lo}]",
                )
        elif base in (scalar_decls or set()):
            raise StructuralVerilogError(
                "BUS_INDEX_OUT_OF_RANGE",
                f"不能对标量信号 '{base}' 使用位选 '{s}'",
            )
        else:
            raise StructuralVerilogError(
                "UNDECLARED_BUS",
                f"位选 '{s}' 引用了未声明的向量总线 '{base}'（请先声明 wire [msb:lsb] {base};）",
            )
        canon = f"{base}_{idx}"
        if canon in (scalar_decls or set()):
            raise StructuralVerilogError(
                "BUS_SCALAR_NAME_COLLISION",
                f"总线位选 '{s}' 归一化后与已声明标量 '{canon}' 重名冲突，请改用不冲突的名称",
            )
        return canon
    if "[" in s or "]" in s:
        raise StructuralVerilogError("INVALID_SIGNAL_IDENTIFIER", f"不支持的位选或切片格式 '{s}'（仅支持常量单位选如 Q[0]）")
    if _SCALAR_IDENT_RE.match(s) and "$" not in s:
        if bus_ranges and s in bus_ranges:
            hi, lo = bus_ranges[s]
            raise StructuralVerilogError(
                "BARE_VECTOR_IN_SCALAR_PORT",
                f"不能把向量总线 '{s}[{hi}:{lo}]' 直接连到标量端口或标量 assign；请使用单位选如 {s}[{lo}]",
            )
        return s
    raise StructuralVerilogError(
        "INVALID_SIGNAL_IDENTIFIER",
        f"非法的信号/网络名 '{s}'（仅支持标量标识符、一维位选如 Q[0] 或电源常量 VCC/GND/1'b1/1'b0）",
    )


def _resolve_verilog_chip_model(raw_type: str) -> dict[str, Any] | None:
    tok = raw_type.strip()
    if tok.startswith("\\"):
        tok = tok[1:].strip()
    candidates = [tok]
    u = tok.upper()
    for prefix in ("IC_", "CHIP_", "DEV_", "M_", "U_"):
        if u.startswith(prefix) and len(tok) > len(prefix):
            candidates.append(tok[len(prefix):])
    for cand in candidates:
        ch = chips_mod.get_chip(cand)
        if ch is not None:
            return ch
    return None


def _strip_comments_and_extract_annotations(src: str) -> tuple[str, dict[str, str]]:
    annotations: dict[str, str] = {}
    out: list[str] = []
    i = 0
    n = len(src)
    while i < n:
        ch = src[i]
        nxt = src[i + 1] if i + 1 < n else ""
        if ch == "/" and nxt == "/":
            end = src.find("\n", i + 2)
            comment = src[i + 2:] if end < 0 else src[i + 2:end]
            m_ann = re.search(r"\b(clock|reset_n|reset|signal)\b", comment, re.IGNORECASE)
            if m_ann:
                tail = "".join(out).rsplit("\n", 1)[-1]
                ids = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", tail)
                if ids:
                    annotations[ids[-1].upper()] = m_ann.group(1).lower()
            if end < 0:
                break
            out.append("\n")
            i = end + 1
        elif ch == "/" and nxt == "*":
            end = src.find("*/", i + 2)
            if end < 0:
                raise StructuralVerilogError("UNTERMINATED_COMMENT", "检测到未闭合的 /* ... */ 块注释")
            comment = src[i + 2:end]
            m_ann = re.search(r"\b(clock|reset_n|reset|signal)\b", comment, re.IGNORECASE)
            if m_ann:
                ahead = re.match(r"\s*(?:wire\s+)?(?:\[\s*\d+\s*:\s*\d+\s*\]\s*)?([A-Za-z_][A-Za-z0-9_]*)", src[end + 2:])
                if ahead:
                    annotations[ahead.group(1).upper()] = m_ann.group(1).lower()
            out.append(" " * (comment.count("\n") == 0) + "\n" * comment.count("\n"))
            i = end + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out), annotations


def _precheck_forbidden_constructs(cleaned: str) -> None:
    if "`" in cleaned:
        raise StructuralVerilogError(
            "FORBIDDEN_VERILOG_CONSTRUCT",
            "受限结构化 Verilog 禁止预处理指令（如 `include / `define / `timescale）",
        )
    if re.search(r"\$[A-Za-z_][A-Za-z0-9_]*", cleaned):
        raise StructuralVerilogError(
            "FORBIDDEN_VERILOG_CONSTRUCT",
            "受限结构化 Verilog 禁止系统任务/函数调用（如 $display / $finish / $system）",
        )
    if re.search(r"#\s*\d", cleaned):
        raise StructuralVerilogError(
            "FORBIDDEN_VERILOG_CONSTRUCT",
            "受限结构化 Verilog 禁止 #delay 时序延迟语句",
        )
    no_strings = re.sub(r'"[^"]*"', '""', cleaned)
    for m in re.finditer(r"(?<![.\\A-Za-z0-9_])([A-Za-z_][A-Za-z0-9_]*)(?![A-Za-z0-9_])", no_strings):
        kw = m.group(1).lower()
        if kw in _FORBIDDEN_KEYWORDS:
            raise StructuralVerilogError(
                "FORBIDDEN_VERILOG_CONSTRUCT",
                f"受限结构化 Verilog 禁止行为级/仿真/内置门原语关键字 '{m.group(1)}'；"
                "请仅使用芯片库器件的命名端口例化（如 IC_74HC161 U1 (.CLK(CLK), ...);）",
            )


def _split_top_level_statements(body: str) -> list[str]:
    stmts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_quote = False
    for ch in body:
        if ch == '"':
            in_quote = not in_quote
            buf.append(ch)
            continue
        if in_quote:
            buf.append(ch)
            continue
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise StructuralVerilogError("SYNTAX_ERROR", "括号不匹配：出现多余的 ')'")
            buf.append(ch)
        elif ch == ";" and depth == 0:
            s = "".join(buf).strip()
            if s:
                stmts.append(s)
            buf = []
        else:
            buf.append(ch)
    if in_quote:
        raise StructuralVerilogError("SYNTAX_ERROR", "字符串引号未闭合")
    if depth != 0:
        raise StructuralVerilogError("SYNTAX_ERROR", "括号不匹配：存在未闭合的 '('")
    tail = "".join(buf).strip()
    if tail and tail.lower() != "endmodule":
        raise StructuralVerilogError("SYNTAX_ERROR", f"语句末尾缺少分号 ';'：{tail[:60]!r}")
    return stmts


def _extract_balanced_parens(text: str, open_idx: int) -> tuple[str, int]:
    """Given text[open_idx] == '(', return (inner_str, close_idx) respecting nested parens and quotes."""
    if open_idx >= len(text) or text[open_idx] != "(":
        raise StructuralVerilogError("SYNTAX_ERROR", "缺少 '('")
    depth = 0
    in_quote = False
    for i in range(open_idx, len(text)):
        ch = text[i]
        if ch == '"':
            in_quote = not in_quote
        elif not in_quote:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return text[open_idx + 1 : i], i
    raise StructuralVerilogError("SYNTAX_ERROR", "括号不匹配：缺少闭合 ')'")


def _split_top_level_commas(blob: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    in_quote = False
    for ch in blob:
        if ch == '"':
            in_quote = not in_quote
            buf.append(ch)
        elif in_quote:
            buf.append(ch)
        elif ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth -= 1
            buf.append(ch)
        elif ch == "," and depth == 0:
            s = "".join(buf).strip()
            if s:
                parts.append(s)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _expand_decl_items(
    rest: str,
    *,
    bus_ranges: dict[str, tuple[int, int]],
    scalar_decls: set[str],
) -> list[str]:
    """Parse optional `[msb:lsb]` range + comma-separated signal list, tracking bus/scalar collisions."""
    s = rest.strip()
    if s.lower().startswith("wire ") or s.lower().startswith("wire\t") or s.lower().startswith("wire["):
        s = s[4:].strip()
    bit_range: tuple[int, int] | None = None
    bits: list[int] | None = None
    if s.startswith("["):
        r_end = s.find("]")
        if r_end < 0:
            raise StructuralVerilogError("SYNTAX_ERROR", f"位宽声明缺少 ']'：{rest!r}")
        m_r = _RANGE_RE.match(s[:r_end + 1])
        if not m_r:
            raise StructuralVerilogError("SYNTAX_ERROR", f"不支持的位宽格式 '{s[:r_end + 1]}'，仅支持常量整数 [msb:lsb]")
        hi, lo = int(m_r.group(1)), int(m_r.group(2))
        if abs(hi - lo) > 31:
            raise StructuralVerilogError("SYNTAX_ERROR", f"位宽过大 '{s[:r_end + 1]}'（单总线最多 32 位）")
        bit_range = (hi, lo)
        step = -1 if hi >= lo else 1
        bits = list(range(hi, lo + step, step))
        s = s[r_end + 1:].strip()

    names: list[str] = []
    for raw_part in s.split(","):
        nm = raw_part.strip()
        if not nm:
            continue
        if "=" in nm:
            raise StructuralVerilogError(
                "FORBIDDEN_VERILOG_CONSTRUCT",
                f"声明 '{nm}' 不允许内联初始化赋值；请使用独立芯片例化或纯别名 assign",
            )
        if not _SCALAR_IDENT_RE.match(nm):
            raise StructuralVerilogError("INVALID_SIGNAL_IDENTIFIER", f"非法端口/网络声明名 '{nm}'")
        if bits is None:
            # Check collision against already-expanded bus element names
            for bname, (bhi, blo) in bus_ranges.items():
                blo_b, bhi_b = (blo, bhi) if bhi >= blo else (bhi, blo)
                if nm.startswith(f"{bname}_"):
                    suf = nm[len(bname) + 1:]
                    if suf.isdigit() and blo_b <= int(suf) <= bhi_b:
                        raise StructuralVerilogError(
                            "BUS_SCALAR_NAME_COLLISION",
                            f"标量声明 '{nm}' 与向量总线 '{bname}[{bhi}:{blo}]' 的位选 '{bname}[{suf}]' 归一化重名冲突",
                        )
            if nm in bus_ranges:
                raise StructuralVerilogError("BUS_SCALAR_NAME_COLLISION", f"信号 '{nm}' 同时被声明为标量与向量总线")
            scalar_decls.add(nm)
            names.append(nm)
        else:
            if nm in scalar_decls:
                raise StructuralVerilogError("BUS_SCALAR_NAME_COLLISION", f"信号 '{nm}' 同时被声明为标量与向量总线")
            if nm in bus_ranges and bus_ranges[nm] != bit_range:
                raise StructuralVerilogError("BUS_SCALAR_NAME_COLLISION", f"向量总线 '{nm}' 重复声明了不同位宽")
            assert bit_range is not None
            bus_ranges[nm] = bit_range
            for b in bits:
                expanded = f"{nm}_{b}"
                if expanded in scalar_decls:
                    raise StructuralVerilogError(
                        "BUS_SCALAR_NAME_COLLISION",
                        f"向量总线 '{nm}[{bit_range[0]}:{bit_range[1]}]' 的位选 '{nm}[{b}]' 与标量 '{expanded}' 归一化重名冲突",
                    )
                names.append(expanded)
    return names


def _infer_input_kind(name: str, explicit_kinds: dict[str, str], annotations: dict[str, str]) -> str:
    u = name.upper()
    if u in explicit_kinds:
        k = explicit_kinds[u]
        if k in ("clock", "reset_n", "reset", "signal"):
            return k
    if u in annotations:
        k = annotations[u]
        if k in ("clock", "reset_n", "reset", "signal"):
            return k
    if _CLK_NAME_RE.match(name):
        return "clock"
    if _RST_N_NAME_RE.match(name):
        return "reset_n"
    if _RST_P_NAME_RE.match(name):
        return "reset"
    return "signal"


def _parse_ansi_module_ports(
    port_blob: str,
    *,
    bus_ranges: dict[str, tuple[int, int]],
    scalar_decls: set[str],
) -> tuple[list[str], list[str], list[str]]:
    s = port_blob.strip()
    if not s:
        return [], [], []
    parts = [p.strip() for p in s.split(",") if p.strip()]
    ansi_in: list[str] = []
    ansi_out: list[str] = []
    bare: list[str] = []
    cur_dir: str | None = None
    cur_range = ""
    for p in parts:
        m_dir = re.match(r"^(input|output|inout)\b(.*)$", p, re.IGNORECASE | re.DOTALL)
        if m_dir:
            d = m_dir.group(1).lower()
            if d == "inout":
                raise StructuralVerilogError("UNSUPPORTED_PORT_DIR", "顶层模块端口暂不支持 inout，请使用 input / output")
            cur_dir = d
            rest = m_dir.group(2).strip()
            if rest.lower().startswith("wire ") or rest.lower().startswith("wire["):
                rest = rest[4:].strip()
            m_rng = re.match(r"^(\[\s*\d+\s*:\s*\d+\s*\])\s*(.*)$", rest)
            if m_rng:
                cur_range = m_rng.group(1)
                rest = m_rng.group(2).strip()
            else:
                cur_range = ""
            expanded = _expand_decl_items(f"{cur_range} {rest}".strip(), bus_ranges=bus_ranges, scalar_decls=scalar_decls)
            if cur_dir == "input":
                ansi_in.extend(expanded)
            else:
                ansi_out.extend(expanded)
        elif cur_dir is not None:
            expanded = _expand_decl_items(f"{cur_range} {p}".strip(), bus_ranges=bus_ranges, scalar_decls=scalar_decls)
            if cur_dir == "input":
                ansi_in.extend(expanded)
            else:
                ansi_out.extend(expanded)
        else:
            if not _SCALAR_IDENT_RE.match(p):
                raise StructuralVerilogError("SYNTAX_ERROR", f"模块端口列表包含非法项 '{p}'")
            bare.append(p)
    return ansi_in, ansi_out, bare


def _parse_instance_statement(
    stmt: str,
    *,
    bus_ranges: dict[str, tuple[int, int]],
    scalar_decls: set[str],
) -> tuple[dict[str, Any], list[tuple[str, str, str]]]:
    """Parse `<CHIP> [#(.UNIT("A"), ...)] <INST_ID> ( .PIN(NET), ... )` with balanced parens.

    Returns (comp_dict, [(canon_pin, pin_dir, norm_net), ...]).
    """
    s = stmt.strip()
    m_chip = re.match(r"^(\\[A-Za-z0-9_]+|[A-Za-z0-9_]+)\s*", s)
    if not m_chip:
        raise StructuralVerilogError(
            "SYNTAX_ERROR",
            f"无法解析芯片例化语句：{s[:90]!r}；正确格式示例：IC_74HC161 U1 (.CLK(CLK), .CLR_N(1'b1), .Q0(Q0));",
        )
    raw_chip = m_chip.group(1)
    pos = m_chip.end()

    # Optional balanced parameter override `#(.UNIT("A"), .VALUE("330"), .LABEL("U1"))`
    raw_params: str | None = None
    if pos < len(s) and s[pos] == "#":
        pos += 1
        while pos < len(s) and s[pos].isspace():
            pos += 1
        if pos >= len(s) or s[pos] != "(":
            raise StructuralVerilogError("SYNTAX_ERROR", f"器件类型 '{raw_chip}' 后的 '#' 必须紧跟命名参数括号 #(.UNIT(\"A\"))")
        raw_params, close_p = _extract_balanced_parens(s, pos)
        pos = close_p + 1
        while pos < len(s) and s[pos].isspace():
            pos += 1

    m_inst = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*", s[pos:])
    if not m_inst:
        raise StructuralVerilogError(
            "SYNTAX_ERROR",
            f"无法解析芯片实例名：{s[:90]!r}；正确格式示例：IC_74HC161 U1 (.CLK(CLK), ...);",
        )
    inst_id = m_inst.group(1)
    pos += m_inst.end()
    if pos >= len(s) or s[pos] != "(":
        raise StructuralVerilogError("SYNTAX_ERROR", f"器件实例 '{inst_id}' 缺少端口列表 '(...)'")
    raw_ports, close_ports = _extract_balanced_parens(s, pos)
    if s[close_ports + 1:].strip():
        raise StructuralVerilogError("SYNTAX_ERROR", f"器件实例 '{inst_id}' 端口列表后出现多余内容：{s[close_ports + 1:].strip()[:40]!r}")

    chip_info = _resolve_verilog_chip_model(raw_chip)
    if chip_info is None:
        raise StructuralVerilogError(
            "UNKNOWN_CHIP",
            f"未知器件型号 '{raw_chip}'；请先调用 lookup_chip 核对芯片库内可用型号（可用 IC_74HC161 或 74HC161 形式）",
        )

    unit_override = ""
    value_override = ""
    label_override = ""
    if raw_params is not None and raw_params.strip():
        p_items = _split_top_level_commas(raw_params)
        if not p_items:
            raise StructuralVerilogError("SYNTAX_ERROR", f"器件 {inst_id} 参数块 '#({raw_params})' 不能为空")
        seen_pkeys: set[str] = set()
        for pi in p_items:
            m_pm = re.fullmatch(r"\.\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(([^()]*)\)", pi, re.DOTALL)
            if not m_pm:
                raise StructuralVerilogError("SYNTAX_ERROR", f"器件 {inst_id} 参数 '{pi}' 必须使用命名格式如 .UNIT(\"A\")")
            pk = m_pm.group(1).strip().upper()
            if pk in seen_pkeys:
                raise StructuralVerilogError("DUPLICATE_PARAM", f"器件 {inst_id} 重复指定参数 '.{pk}'")
            seen_pkeys.add(pk)
            pv = m_pm.group(2).strip().strip('"').strip("'")
            if pk == "UNIT":
                unit_override = pv.upper()
            elif pk == "VALUE":
                value_override = pv
            elif pk == "LABEL":
                label_override = pv
            else:
                raise StructuralVerilogError("UNSUPPORTED_PARAM", f"器件 {inst_id} 不支持的参数 '.{m_pm.group(1)}'")

    ports_s = raw_ports.strip()
    if not ports_s:
        raise StructuralVerilogError("EMPTY_INSTANCE_PORTS", f"器件 {inst_id} ({chip_info['name']}) 缺少端口连接列表")
    port_items = _split_top_level_commas(ports_s)
    bindings: list[tuple[str, str, str]] = []
    seen_pins_exact: set[str] = set()
    seen_pwr_rails: set[str] = set()

    units_map = chip_info.get("units") or {}
    if not unit_override:
        _, inferred_unit = chips_mod.split_comp_id(inst_id)
        if inferred_unit and inferred_unit in units_map:
            unit_override = inferred_unit
        elif "A" in units_map and len(units_map) == 1:
            unit_override = "A"
        elif len(units_map) == 1:
            unit_override = next(iter(units_map.keys()))
        else:
            raise StructuralVerilogError(
                "MISSING_UNIT",
                f"多单元芯片 {chip_info['name']} 实例 '{inst_id}' 未指明单元号；"
                f"请用后缀命名（如 {inst_id}A）或传 #(.UNIT(\"A\"))，可选单元: {sorted(units_map.keys())}",
            )
    if unit_override not in units_map:
        raise StructuralVerilogError(
            "INVALID_UNIT",
            f"器件 {inst_id} ({chip_info['name']}) 单元 '{unit_override}' 无效，可选单元: {sorted(units_map.keys())}",
        )

    comp_dict: dict[str, Any] = {
        "id": inst_id,
        "chip": chip_info["name"],
        "unit": unit_override,
        "label": label_override or inst_id,
        "value": value_override,
    }
    unit_pins = units_map[unit_override]

    for item in port_items:
        m_pb = re.fullmatch(r"\.\s*([A-Za-z_][A-Za-z0-9_]*)\s*\(([^()]*)\)", item, re.DOTALL)
        if not m_pb:
            raise StructuralVerilogError(
                "POSITIONAL_PORT_FORBIDDEN",
                f"器件 {inst_id} 端口连接 '{item}' 必须使用命名端口格式 .PIN(NET)，禁止位置连接或嵌套表达式",
            )
        raw_pin = m_pb.group(1).strip()
        raw_sig = m_pb.group(2).strip()
        if raw_pin.upper() in ("VCC", "VDD", "GND", "VSS"):
            rail_k = "VCC" if raw_pin.upper() in ("VCC", "VDD") else "GND"
            if rail_k in seen_pwr_rails:
                raise StructuralVerilogError("DUPLICATE_INSTANCE_PIN", f"器件 {inst_id} 重复连接了供电脚 '{rail_k}'")
            seen_pwr_rails.add(rail_k)
            norm_s = _normalize_signal_token(raw_sig, bus_ranges=bus_ranges, scalar_decls=scalar_decls)
            if rail_k == "VCC" and norm_s != "VCC":
                raise StructuralVerilogError("POWER_PIN_POLARITY", f"器件 {inst_id} 电源脚 .{raw_pin} 只能接 VCC/1'b1，不能接 '{raw_sig}'")
            if rail_k == "GND" and norm_s != "GND":
                raise StructuralVerilogError("POWER_PIN_POLARITY", f"器件 {inst_id} 地脚 .{raw_pin} 只能接 GND/1'b0，不能接 '{raw_sig}'")
            continue

        # Exact-case match FIRST (critical for 74HC48 where A/B/C/D inputs and a/b/c/d outputs coexist!),
        # then fall back to chips.resolve_pin() for case-insensitive aliases when unambiguous.
        if raw_pin in unit_pins:
            canon_pin = raw_pin
            pinfo = unit_pins[raw_pin]
        else:
            pinfo_r = chips_mod.resolve_pin(comp_dict, raw_pin)
            if pinfo_r is None:
                avail = sorted(unit_pins.keys())
                raise StructuralVerilogError(
                    "UNKNOWN_PIN",
                    f"器件 {inst_id} ({chip_info['name']} 单元 {unit_override}) 不存在引脚 '{raw_pin}'；可用引脚: {avail}",
                )
            canon_pin = str(pinfo_r.get("canon_name") or raw_pin)
            pinfo = pinfo_r

        if canon_pin in seen_pins_exact:
            raise StructuralVerilogError(
                "DUPLICATE_INSTANCE_PIN",
                f"器件 {inst_id} 重复连接了同一引脚 '{canon_pin}'",
            )
        seen_pins_exact.add(canon_pin)
        norm_net = _normalize_signal_token(raw_sig, bus_ranges=bus_ranges, scalar_decls=scalar_decls)
        bindings.append((canon_pin, str(pinfo.get("dir") or "in"), norm_net))

    return comp_dict, bindings


def parse_structural_verilog(
    verilog: str,
    *,
    title: str = "",
    description: str = "",
    input_kinds: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Parse restricted structural Verilog into a canonical digital-logic-agent netlist dict."""
    if not isinstance(verilog, str) or not verilog.strip():
        raise StructuralVerilogError("EMPTY_VERILOG", "verilog 参数必须是非空字符串")

    cleaned, annotations = _strip_comments_and_extract_annotations(verilog)
    _precheck_forbidden_constructs(cleaned)

    explicit_kinds = {
        str(k).strip().upper(): str(v).strip().lower()
        for k, v in (input_kinds or {}).items()
        if str(k).strip()
    }

    body = cleaned.strip()
    mod_name = ""
    bus_ranges: dict[str, tuple[int, int]] = {}
    scalar_decls: set[str] = set()
    ansi_inputs: list[str] = []
    ansi_outputs: list[str] = []

    mod_matches = list(re.finditer(r"(?<![A-Za-z0-9_])module(?![A-Za-z0-9_])", body, re.IGNORECASE))
    if len(mod_matches) > 1:
        raise StructuralVerilogError("MULTIPLE_MODULES", "单次仅支持导入一个顶层 structural module，暂不支持多模块层级")
    if mod_matches:
        m_mod = re.match(
            r"^\s*module\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:\(([^;]*)\))?\s*;(.*?)(?<![A-Za-z0-9_])endmodule(?![A-Za-z0-9_])\s*$",
            body,
            re.DOTALL | re.IGNORECASE,
        )
        if not m_mod:
            raise StructuralVerilogError(
                "SYNTAX_ERROR",
                "检测到 module 关键字但格式不完整（需为 `module <name> (...); ... endmodule`）",
            )
        mod_name = m_mod.group(1).strip()
        port_hdr = m_mod.group(2) or ""
        body = m_mod.group(3)
        ansi_inputs, ansi_outputs, _ = _parse_ansi_module_ports(port_hdr, bus_ranges=bus_ranges, scalar_decls=scalar_decls)
    elif re.search(r"(?<![A-Za-z0-9_])endmodule(?![A-Za-z0-9_])", body, re.IGNORECASE):
        raise StructuralVerilogError("SYNTAX_ERROR", "出现孤立的 endmodule，缺少对应的 module 头")

    stmts = _split_top_level_statements(body)
    if not stmts:
        raise StructuralVerilogError("EMPTY_VERILOG", "结构化 Verilog 中未包含任何有效声明或芯片例化语句")

    decl_inputs: list[str] = list(ansi_inputs)
    decl_outputs: list[str] = list(ansi_outputs)
    raw_assigns: list[tuple[str, str]] = []
    components: list[dict[str, Any]] = []
    seen_comp_ids: set[str] = set()
    net_nodes: dict[str, list[str]] = {}
    net_ic_drivers: dict[str, list[str]] = {}

    def _add_node(net_nm: str, node: str) -> None:
        arr = net_nodes.setdefault(net_nm, [])
        if node not in arr:
            arr.append(node)

    # Pass 1: declarations first so bus_ranges & scalar_decls are complete before resolving bit-selects
    non_decl_stmts: list[str] = []
    for stmt in stmts:
        m_decl = re.match(r"^(input|output|inout|wire)\b(.*)$", stmt, re.IGNORECASE | re.DOTALL)
        if m_decl:
            dk = m_decl.group(1).lower()
            if dk == "inout":
                raise StructuralVerilogError("UNSUPPORTED_PORT_DIR", "暂不支持 inout 声明，请使用 input / output / wire")
            names = _expand_decl_items(m_decl.group(2), bus_ranges=bus_ranges, scalar_decls=scalar_decls)
            if dk == "input":
                for nm in names:
                    if nm not in decl_inputs:
                        decl_inputs.append(nm)
            elif dk == "output":
                for nm in names:
                    if nm not in decl_outputs:
                        decl_outputs.append(nm)
        else:
            non_decl_stmts.append(stmt)

    decl_inputs_set = set(decl_inputs)
    aliases: dict[str, str] = {}

    # Pass 2: assigns & instances
    for stmt in non_decl_stmts:
        m_ass = re.match(r"^assign\s+([^=]+?)\s*=\s*(.+)$", stmt, re.IGNORECASE | re.DOTALL)
        if m_ass:
            lhs = _normalize_signal_token(m_ass.group(1), bus_ranges=bus_ranges, scalar_decls=scalar_decls)
            if lhs in ("VCC", "GND"):
                raise StructuralVerilogError("NON_STRUCTURAL_ASSIGN", f"不能对电源常量 '{lhs}' 执行 assign")
            if lhs in decl_inputs_set:
                raise StructuralVerilogError("ASSIGN_TO_INPUT", f"不能把外部输入端口 '{lhs}' 作为 assign 左值")
            try:
                rhs = _normalize_signal_token(m_ass.group(2), bus_ranges=bus_ranges, scalar_decls=scalar_decls)
            except StructuralVerilogError as exc:
                raise StructuralVerilogError(
                    "NON_STRUCTURAL_ASSIGN",
                    f"受限结构化 Verilog 的 assign 仅允许纯信号/输出别名绑定（如 `assign Y = Q0;`），禁止逻辑表达式：{exc.message}",
                ) from exc
            if lhs == rhs:
                raise StructuralVerilogError("CYCLIC_ALIAS", f"检测到自环 assign 别名：`assign {lhs} = {rhs};`")
            if lhs in aliases:
                raise StructuralVerilogError(
                    "DUPLICATE_ASSIGN_TARGET",
                    f"信号 '{lhs}' 存在重复 assign 驱动（先 '{aliases[lhs]}'，又 '{rhs}'），禁止静默覆盖多驱动",
                )
            aliases[lhs] = rhs
            raw_assigns.append((lhs, rhs))
            continue

        comp, bindings = _parse_instance_statement(stmt, bus_ranges=bus_ranges, scalar_decls=scalar_decls)
        cid_u = comp["id"].upper()
        if cid_u in seen_comp_ids:
            raise StructuralVerilogError("DUPLICATE_COMPONENT_ID", f"重复的器件实例名 '{comp['id']}'")
        seen_comp_ids.add(cid_u)
        components.append(comp)
        for pin_nm, pdir, sig_nm in bindings:
            node_str = f"{comp['id']}.{pin_nm}"
            _add_node(sig_nm, node_str)
            if pdir in ("out", "inout"):
                net_ic_drivers.setdefault(sig_nm, []).append(node_str)

    if not components:
        raise StructuralVerilogError("NO_COMPONENTS", "结构化 Verilog 中未实例化任何物理芯片器件")

    if len(aliases) > 2048:
        raise StructuralVerilogError("TOO_MANY_ALIASES", f"assign 别名数量超过上限 ({len(aliases)} > 2048)")

    # Validate EVERY alias entry for cycles (even unreferenced aliases!) and direct/indirect multi-drivers!
    # P2-03: Memoized path-compressed alias resolution guarantees strict O(N) time on long chains!
    alias_cache: dict[str, str] = {}

    def _resolve_alias(name: str) -> str:
        if name in alias_cache:
            return alias_cache[name]
        path: list[str] = []
        seen: set[str] = set()
        cur = name
        while cur in aliases:
            if cur in alias_cache:
                cur = alias_cache[cur]
                break
            if cur in seen:
                raise StructuralVerilogError("CYCLIC_ALIAS", f"检测到循环 assign 别名链：{name}")
            seen.add(cur)
            path.append(cur)
            cur = aliases[cur]
        for node_p in path:
            alias_cache[node_p] = cur
        return cur

    for lhs_k in list(aliases.keys()):
        target_k = _resolve_alias(lhs_k)
        # If lhs_k is ALSO driven by an IC output pin, assigning another source to lhs_k creates a multi-driver conflict!
        if lhs_k in net_ic_drivers:
            raise StructuralVerilogError(
                "ALIAS_MULTI_DRIVER",
                f"信号 '{lhs_k}' 既被芯片输出 {net_ic_drivers[lhs_k]} 驱动，又作为 `assign {lhs_k} = {aliases[lhs_k]}` 左值，构成多驱动冲突",
            )
        # If an alias chain merges a non-output wire that has indirect driver conflicts with target_k,
        # keep all nodes on target_k so downstream ERC also catches any cross-driver short!
        if target_k == lhs_k:
            raise StructuralVerilogError("CYCLIC_ALIAS", f"检测到循环 assign 别名：{lhs_k}")

    # Remap any aliased net references on instance pins
    resolved_net_nodes: dict[str, list[str]] = {}
    for net_nm, nodes in net_nodes.items():
        target_net = _resolve_alias(net_nm)
        dst = resolved_net_nodes.setdefault(target_net, [])
        for nd in nodes:
            if nd not in dst:
                dst.append(nd)

    inputs_list: list[dict[str, Any]] = []
    for in_nm in decl_inputs:
        kind = _infer_input_kind(in_nm, explicit_kinds, annotations)
        default_v = 1 if kind == "reset_n" else 0
        inputs_list.append({"name": in_nm, "kind": kind, "default": default_v})
        target_in_net = _resolve_alias(in_nm)
        dst = resolved_net_nodes.setdefault(target_in_net, [])
        if in_nm not in dst:
            dst.insert(0, in_nm)

    for rail in ("VCC", "GND"):
        if rail in resolved_net_nodes and rail not in resolved_net_nodes[rail]:
            resolved_net_nodes[rail].insert(0, rail)

    outputs_list: list[dict[str, Any]] = []
    for out_nm in decl_outputs:
        target_net = _resolve_alias(out_nm)
        outputs_list.append({"name": out_nm, "net": target_net})

    nets_list = [{"name": nm, "nodes": nds} for nm, nds in resolved_net_nodes.items() if nds]

    raw_netlist = {
        "title": title.strip() or mod_name or "结构化Verilog网表",
        "description": description.strip() or f"由受限结构化 Verilog ({mod_name or 'unnamed'}) 归一生成",
        "components": components,
        "inputs": inputs_list,
        "outputs": outputs_list,
        "nets": nets_list,
    }
    return chips_mod.normalize_netlist(raw_netlist)


__all__ = [
    "StructuralVerilogError",
    "parse_structural_verilog",
]
